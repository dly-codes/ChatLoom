"""追问零重复读取、范围隔离及记忆分页的离线验证。"""
import asyncio
import json
import threading
import time
import pytest
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import FunctionModel,DeltaToolCall
from chatloom.ai.repository import Repository
from chatloom.ai.models import AskRequest,AnalysisScope
from chatloom.ai.memory import available_memories,read_memory,search_memories
from chatloom.ai.tools import ToolContext
from chatloom.ai.service import AIService

class Reader:
    account='fixture'
    def __init__(self):self.reads=0
    def get_sessions(self,limit=-1):return [{'username':'group@chatroom'}]
    def get_nickname(self,user):return '项目群'
    def get_messages(self,*args,**kwargs):
        self.reads+=1
        raise AssertionError('改写追问不得读取微信消息')

def seed(repo,scope=None,answer=None,status='completed'):
    scope=scope or AnalysisScope(account='fixture',session_usernames=['group@chatroom'])
    req=AskRequest(question='总结昨天的讨论',scope=scope)
    cid,rid=repo.start_run(req,'test')
    ref={'citation_id':'abcdef1234567890','account':'fixture','username':'group@chatroom','create_time':150,'shard':'message_0.db','local_id':1,'excerpt':'预算原因'}
    repo.time_range(rid,{'source':'user','start_time':100,'end_time':200})
    repo.progress(rid,status=status,answer=answer or '## 决定\n\n因成本原因暂缓方案A。[W:abcdef1234567890]',citations=json.dumps([ref]))
    return cid,rid,scope

def context(repo,cid,scope):
    reader=Reader();ctx=ToolContext(reader,scope.model_copy(deep=True),repo,'current',lambda *args:None,question='整理成待办')
    ctx.analysis_memories=available_memories(repo,cid,scope.account,scope)
    return ctx,reader

def test_reuse_preserves_time_and_citation_after_restart(tmp_path):
    repo=Repository(tmp_path);cid,rid,scope=seed(repo)
    repo=Repository(tmp_path);ctx,reader=context(repo,cid,scope)
    ctx.select_time('previous');assert (ctx.scope.start_time,ctx.scope.end_time)==(100,200)
    page=read_memory(ctx)
    assert page['items'] and ctx.memory_used and 'abcdef1234567890' in ctx.citations
    assert reader.reads==0
    assert ctx.read_coverage()['read_messages']==0
    assert repo.conversation(cid,'fixture')['runs'][0]['answer']

def test_late_topic_pagination_and_scope_isolation(tmp_path):
    repo=Repository(tmp_path)
    cid,rid,scope=seed(repo,answer='## 开头\n\n'+'背景内容。'*1600+'\n\n## 成本风险\n\n方案A成本过高，需重新议价。[W:abcdef1234567890]')
    ctx,_=context(repo,cid,scope);ctx.select_time('previous')
    found=search_memories(ctx,'成本风险');assert found['items'][0]['run_id']==rid
    assert '重新议价' in str(read_memory(ctx,keyword='成本风险'))
    ctx2,_=context(repo,cid,scope);ctx2.select_time('previous')
    offset=0;text=''
    while True:
        page=read_memory(ctx2,offset=offset);text+=''.join(c['text'] for c in page['items'])
        assert sum(len(c['text']) for c in page['items'])<=8000
        if not page['has_more']:break
        offset=page['next_offset']
    assert '重新议价' in text
    other=scope.model_copy(update={'session_usernames':['other@chatroom']})
    assert available_memories(repo,cid,'fixture',other)==[]
    assert available_memories(repo,cid,'other-account',scope)==[]
    assert available_memories(repo,cid,'fixture',scope.model_copy(update={'start_time':1}))==[]

def test_explicit_new_time_blocks_old_evidence_and_incremental_boundary(tmp_path):
    repo=Repository(tmp_path);cid,rid,scope=seed(repo)
    ctx,_=context(repo,cid,scope);ctx.question='分析2025-01-01'
    ctx.select_time('user','2025-01-01','2025-01-01','2025-01-01')
    with pytest.raises(ValueError):read_memory(ctx)
    assert not ctx.citations
    ctx,_=context(repo,cid,scope);ctx.question='更新最新进展'
    ctx.select_time('incremental','最新进展')
    assert ctx.scope.start_time==200 and ctx.scope.end_time<=int(time.time())
    result=read_memory(ctx)
    assert result['historical_baseline'] and not ctx.citations

def test_failed_analysis_not_reused(tmp_path):
    repo=Repository(tmp_path);cid,rid,scope=seed(repo,status='incomplete')
    assert not available_memories(repo,cid,'fixture',scope)

def test_streamed_followup_completes_without_message_reads(tmp_path):
    async def exercise():
        repo=Repository(tmp_path);cid,rid,scope=seed(repo)
        reader=Reader();events=[]
        async def stream(messages,info):
            returned={p.tool_name:p.content for m in messages for p in m.parts if isinstance(p,ToolReturnPart)}
            for name,args in [('get_analysis_scope','{}'),('select_time_range','{"source":"previous"}'),('use_previous_analysis','{}')]:
                if name not in returned:
                    yield {0:DeltaToolCall(name=name,json_args=args)};return
            assert '因成本原因' in str(returned['use_previous_analysis'])
            yield '基于此前分析，待办：重新评估方案A成本。[W:abcdef1234567890]'
        service=AIService(events.append,repo,FunctionModel(stream_function=stream),lambda account:reader)
        try:
            accepted=await service.dispatch('ask',{'conversation_id':cid,'question':'把刚才的总结整理成待办','scope':scope.model_dump()})
            await service.active
            last=repo.conversation(cid,'fixture')['runs'][-1]
            assert last['status']=='completed',last
            assert last['citations'][0]['citation_id']=='abcdef1234567890'
            assert last['memory_usage'][0]['source_run_id']==rid
            assert last['time_range']['source']=='previous'
            assert reader.reads==0
            assert any(e['event']=='memory_reused' for e in events)
        finally:await service.close()
    asyncio.run(exercise())


def test_rewrite_does_not_advance_original_data_watermark(tmp_path):
    from chatloom.ai.memory import build_memory
    run={'id':'r','question':'改写','answer':'改写的结论','scope':{'account':'fixture','session_usernames':['group@chatroom'],'all_sessions':False,'start_time':0,'end_time':None},'created':1000,'memory_usage':[{'observed_until':500}]}
    assert build_memory(run)['observed_until']==500

def test_chunk_boundary_keeps_reference_intact():
    from chatloom.ai.memory import build_memory
    run={'id':'r','question':'总结','answer':'甲'*2995+'[W:abcdef1234567890]'+'乙'*30,'scope':{'start_time':0,'end_time':200},'created':300}
    chunks=build_memory(run)['chunks']
    assert chunks[0]['citation_ids']==['abcdef1234567890']
    assert ''.join(chunk['text'] for chunk in chunks)==run['answer']


@pytest.mark.parametrize('read_fresh',[False,True])
def test_incremental_requires_new_data_and_filters_range(tmp_path,read_fresh):
    async def exercise():
        repo=Repository(tmp_path);cid,rid,scope=seed(repo)
        reader=Reader()
        def get_messages(user,**kwargs):
            reader.reads+=1
            assert kwargs['start_time']==200
            assert kwargs['end_time']>=int(time.time())-10
            return [{'local_id':2,'shard':'message_0.db','content':'新增：方案A进入复核','type':'文本','create_time':250,'sender_username':'wxid_test'}]
        reader.get_messages=get_messages
        async def stream(messages,info):
            returned={p.tool_name:p.content for m in messages for p in m.parts if isinstance(p,ToolReturnPart)}
            tools=[('select_time_range','{"source":"incremental","user_expression":"最新进展"}'),('use_previous_analysis','{}')]
            if read_fresh:tools.append(('get_conversation_batch','{}'))
            for name,args in tools:
                if name not in returned:
                    yield {0:DeltaToolCall(name=name,json_args=args)};return
            if read_fresh:
                citation=returned['get_conversation_batch']['rows'][0][0]
                yield '新增进展：方案A进入复核。[W:'+citation+']'
            else:yield '最新进展：方案A仍被暂缓。'
        service=AIService(lambda event:None,repo,FunctionModel(stream_function=stream),lambda account:reader)
        try:
            await service.dispatch('ask',{'conversation_id':cid,'question':'更新最新进展','scope':scope.model_dump()})
            await service.active
            last=repo.conversation(cid,'fixture')['runs'][-1]
            assert (last['status']=='completed')==read_fresh,last
            if read_fresh:
                assert reader.reads==1
                assert last['citations'][0]['local_id']==2
                assert last['coverage']['read_messages']==1
            else:assert reader.reads==0
        finally:await service.close()
    asyncio.run(exercise())
