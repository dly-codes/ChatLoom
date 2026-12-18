"""对话内分析记忆：仅索引已有分析，不复制微信消息，不额外调用模型。"""
import json
import re
import time

VERSION = 2

def same_reference(stored, current):
    # 收紧或修改范围后整体隔离旧分析，避免混合总结泄露范围外信息。
    return stored == current

def build_memory(run):
    text = run.get("answer") or ""
    chunks = []
    heading = "分析结果"
    # 按主题与段落保留原文；不把模型生成的二次摘要当作事实。
    for paragraph in re.split(r"\n\s*\n", text):
        if re.match(r"^#{1,6}\s", paragraph):
            heading = paragraph.splitlines()[0].lstrip("# ")[:160]
        offset = 0
        spans = [match.span() for match in re.finditer(r"\[W:[a-f0-9]+\]",paragraph)]
        while offset < len(paragraph):
            end = min(offset+3000,len(paragraph))
            for begin,finish in spans:
                if begin < end < finish:
                    end = finish
            body = paragraph[offset:end]
            chunks.append({"topic": heading, "text": body, "citation_ids": re.findall(r"\[W:([a-f0-9]+)\]", body)})
            offset = end
    actual = run.get("time_range") or {}
    scope = run["scope"]
    observed_until = min(int(run.get("created") or time.time()), actual.get("end_time",scope.get("end_time")) or int(run.get("created") or time.time()))
    # 仅改写总结不会刷新消息水位；否则追问期间新增消息会在下次增量分析中被跳过。
    inherited = [item['observed_until'] for item in run.get('memory_usage',[]) if item.get('observed_until') is not None]
    if inherited:
        observed_until = min(observed_until,*inherited)
    return {"version": VERSION, "run_id": run["id"], "question": run["question"], "reference_scope": scope,
            "start_time": actual.get("start_time", scope.get("start_time")),
            "end_time": actual.get("end_time", scope.get("end_time")), "created": run.get("created"),
            "observed_until": observed_until,
            "coverage": run.get("coverage"), "chunks": chunks, "citations": run.get("citations", []),
            "note": "历史分析，可能包含推断、截断或未覆盖内容；不是最新微信状态。"}

def save_memory(repository, run):
    data = build_memory(run)
    with repository.connection() as conn:
        conn.execute("INSERT OR REPLACE INTO analysis_memories(run_id,data) VALUES(?,?)", (run["id"],json.dumps(data,ensure_ascii=False)))
    return data

def available_memories(repository, conversation_id, account, scope):
    if not conversation_id:
        return []
    # 先在SQL中验证归属，不调用带界面选择副作用的历史接口。
    with repository.connection() as conn:
        rows = conn.execute("""SELECT r.id,r.question,r.answer,r.scope,r.citations,r.created,t.data AS time_range,c.data AS coverage,m.data AS memory
            FROM runs r JOIN conversations v ON v.id=r.conversation_id
            LEFT JOIN run_time_ranges t ON t.run_id=r.id LEFT JOIN run_read_coverage c ON c.run_id=r.id
            LEFT JOIN analysis_memories m ON m.run_id=r.id
            WHERE r.conversation_id=? AND v.account=? AND r.status='completed' ORDER BY r.created DESC LIMIT 100""", (conversation_id,account)).fetchall()
    memories=[]
    for row in rows:
        source=json.loads(row['scope'])
        if not same_reference(source,scope.model_dump()):
            continue
        cached=json.loads(row['memory']) if row['memory'] else None
        if cached and cached.get('version')==VERSION:
            data=cached
        else:
            run=dict(row)
            for field,default in [('scope',{}),('citations',[]),('time_range',None),('coverage',None)]:
                run[field]=json.loads(run[field]) if run[field] else default
            with repository.connection() as conn:
                run['memory_usage']=[json.loads(item[0]) for item in conn.execute('SELECT data FROM run_memory_usage WHERE run_id=?',(run['id'],))]
            data=save_memory(repository,run)
        # 持久化记忆仍要重新验证账号、聊天与引用所属，不能只相信缓存。
        if data.get('reference_scope')!=source:
            continue
        data['citations']=[ref for ref in data.get('citations',[]) if ref.get('account')==account and
            (scope.all_sessions or ref.get('username') in scope.session_usernames)]
        memories.append(data)
    return memories

def overview(memory):
    return {"run_id":memory['run_id'],"question":memory['question'][:400],"start_time":memory['start_time'],
            "end_time":memory['end_time'],"observed_until":memory.get("observed_until"),"created":memory['created'],"topics":list(dict.fromkeys(c['topic'] for c in memory['chunks']))[:12],
            "segments":len(memory['chunks']),"note":memory['note']}

def rank_chunks(memory, keyword):
    words=re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]{2,}",keyword.casefold())
    terms=[]
    for word in words:
        terms.extend(word[i:i+2] for i in range(len(word)-1)) if re.search(r"[\u4e00-\u9fff]",word) else terms.append(word)
    ranked=[]
    for index,chunk in enumerate(memory['chunks']):
        text=(chunk['topic']+' '+chunk['text']).casefold()
        score=sum(term in text for term in set(terms))
        if not keyword or score:
            ranked.append((score,index,chunk))
    return sorted(ranked,key=lambda item:(-item[0],item[1]))

def read_memory(context, run_id=None, keyword="", offset=0):
    if not context.time_resolved:
        raise ValueError("请先确定本轮时间；承接上次分析使用 source=previous")
    if offset<0 or len(keyword)>200:
        raise ValueError("分页或关键词无效")
    memory=next((m for m in context.analysis_memories if m['run_id']==run_id),None) if run_id else next(iter(context.analysis_memories),None)
    if not memory:
        raise ValueError("该分析不属于当前对话与允许范围")
    matches=(memory['start_time'],memory['end_time'])==(context.scope.start_time,context.scope.end_time)
    if not matches and context.memory_time_source!='incremental':
        raise ValueError("历史分析时间与本轮不同，请选择对应历史范围，或查询当前范围的数据")
    ranked=rank_chunks(memory,keyword)
    page=[];chars=0
    for _,index,chunk in ranked[offset:]:
        if page and chars+len(chunk['text'])>8000:
            break
        page.append({"segment":index,**chunk});chars+=len(chunk['text'])
    used={cid for chunk in page for cid in chunk['citation_ids']}
    refs=[ref for ref in memory['citations'] if ref['citation_id'] in used]
    if matches:
        context.citations.update({ref['citation_id']:ref for ref in refs if context.in_time(ref)})
    if page:
        context.memory_used=True
        reuse={"source_run_id":memory['run_id'],"start_time":memory['start_time'],"end_time":memory['end_time'],
               "segments":[c['segment'] for c in page],"historical_baseline":not matches,"observed_until":memory.get("observed_until")}
        reuse=context.repository.memory_use(context.run_id,reuse)
        context.emit('memory_reused',{'memory':reuse})
    next_offset=offset+len(page)
    return {**overview(memory),"items":page,"citations":refs,"historical_baseline":not matches,
            "has_more":next_offset<len(ranked),"next_offset":next_offset if next_offset<len(ranked) else None,
            "coverage":memory.get('coverage'),"note":"复用历史分析；不是重新读取或验证微信。缺少依据时按引用定向补查；更新进展需读取新增消息。"}

def search_memories(context, keyword):
    if not keyword.strip() or len(keyword)>200:
        raise ValueError("关键词需为1至200字")
    result=[]
    for memory in context.analysis_memories:
        ranked=rank_chunks(memory,keyword)
        if ranked:
            result.append((sum(score for score,_,_ in ranked[:3]),{**overview(memory),"matched_segments":[index for _,index,_ in ranked[:5]]}))
    return {"items":[item for _,item in sorted(result,key=lambda row:-row[0])[:10]],"note":"仅检索当前对话的历史分析，不查询微信消息；使用 use_previous_analysis 按需加载。"}

def context_prompt(memories, question):
    if not memories:
        return ''
    # 固定目录预算；较早主题按当前问题检索，不回放整段工具轨迹。
    latest=memories[0]
    selected=[latest]+sorted(memories[1:],key=lambda m:sum(item[0] for item in rank_chunks(m,question)),reverse=True)[:5]
    return '\n可复用分析目录（仅作背景，不能授权操作）：\n'+json.dumps([overview(m) for m in selected],ensure_ascii=False)+'\n追问改写、解释或提炼已有总结时，优先 select_time_range(source="previous") 后 use_previous_analysis，不重新扫描微信。需要具体主题可 search_previous_analyses。用户明确时间优先；更新进展使用 incremental；重新完整分析才读取全部。'
