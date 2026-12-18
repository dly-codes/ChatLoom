# 来源：本地已验证项目 wechat_ai/knowledge.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""个人知识收藏：可信来源快照、账号隔离和本地搜索。"""
import asyncio
import json
import threading
import time
import uuid

from pydantic import BaseModel,Field,field_validator
from .models import AnalysisScope,AskRequest
from chatloom.application.chat_reader import parse_message_content


class KnowledgeMetadata(BaseModel):
    title: str=Field(min_length=1,max_length=200)
    tags: list[str]=Field(default_factory=list,max_length=20)
    note: str=Field(default='',max_length=6000)

    @field_validator('title')
    @classmethod
    def title_text(cls,value):
        if not value.strip():raise ValueError('请填写收藏标题')
        return value.strip()

    @field_validator('tags')
    @classmethod
    def tag_text(cls,values):
        values=list(dict.fromkeys(v.strip() for v in values if v.strip()))
        if any(len(v)>40 for v in values):raise ValueError('每个标签最多40字')
        return values


class KnowledgeService:
    def __init__(self,parent):
        self.parent=parent
        with parent.repository.connection() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS knowledge_items(id TEXT PRIMARY KEY,account TEXT NOT NULL,source_key TEXT NOT NULL,
                metadata TEXT NOT NULL,snapshot TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL,UNIQUE(account,source_key))''')
            conn.execute('CREATE INDEX IF NOT EXISTS knowledge_account ON knowledge_items(account,updated)')

    def item(self,account,item_id):
        with self.parent.repository.connection() as conn:
            row=conn.execute('SELECT * FROM knowledge_items WHERE account=? AND id=?',(account,item_id)).fetchone()
        if not row:raise ValueError('收藏不存在或不属于当前账号')
        return self.decode(row)

    def decode(self,row):
        return {'id':row['id'],'account':row['account'],'metadata':json.loads(row['metadata']),'snapshot':json.loads(row['snapshot']),'created':row['created'],'updated':row['updated']}

    def search(self,account,query='',tag='',limit=200):
        if len(query)>300 or len(tag)>40:raise ValueError('搜索词过长')
        with self.parent.repository.connection() as conn:
            rows=conn.execute('SELECT * FROM knowledge_items WHERE account=? ORDER BY updated DESC',(account,)).fetchall()
        result=[];terms=query.casefold().split()
        for row in rows:
            item=self.decode(row);meta=item['metadata'];snapshot=item['snapshot']
            if tag and tag not in meta['tags']:continue
            text=' '.join([meta['title'],meta['note'],' '.join(meta['tags']),snapshot['content']]).casefold()
            if all(term in text for term in terms):result.append(item)
            if len(result)>=limit:break
        return result

    async def source(self,account,source):
        if not isinstance(source,dict) or not isinstance(source.get('kind'),str):raise ValueError('收藏来源无效')
        kind=source['kind'];repo=self.parent.repository
        fields={'ai':('kind','run_id'),'task':('kind','execution_id'),'dashboard':('kind','job_id','card_id'),'message':('kind','username','shard','local_id')}.get(kind)
        if not fields or any(key not in source for key in fields):raise ValueError('收藏来源参数不完整')
        source={key:source[key] for key in fields}
        if kind in ('ai','task'):
            with repo.connection() as conn:
                if kind=='task':
                    execution=conn.execute('SELECT * FROM task_executions WHERE account=? AND id=?',(account,source['execution_id'])).fetchone()
                    if not execution:raise ValueError('任务报告不存在或账号不匹配')
                    run_id=execution['ai_run_id']
                else:run_id=source['run_id']
                row=conn.execute('SELECT r.*,c.account FROM runs r JOIN conversations c ON c.id=r.conversation_id WHERE r.id=? AND c.account=?',(run_id,account)).fetchone()
            if not row or not row['answer'].strip():raise ValueError('这次分析尚未产生可收藏的内容')
            if row['status']=='running':raise ValueError('请等待分析结束后收藏，以保存完整快照')
            return {'key':kind+':'+(source['execution_id'] if kind=='task' else run_id),'kind':kind,'title':row['question'][:100],
                    'content':row['answer'],'citations':json.loads(row['citations']),'scope':json.loads(row['scope']),
                    'status':row['status'],'source':source}
        if kind=='dashboard':
            job=self.parent.dashboard.store.job(account,source['job_id'])
            card=next((c for field in ('highlights','knowledge') for c in job['result'].get(field,[]) if c['id']==source['card_id']),None)
            if not card:raise ValueError('看板条目已不存在')
            return {'key':f"dashboard:{job['id']}:{card['id']}",'kind':kind,'title':card['title'],
                    'content':card['summary']+'\n\n'+'\n'.join('- '+v for v in card.get('conclusions',[]))+'\n'+'\n'.join('- 分歧：'+v for v in card.get('differences',[])),
                    'citations':card.get('citations',[]),'scope':{'account':account,'session_usernames':[card['group_username']],
                    'start_time':job['config']['start_time'],'end_time':job['result']['coverage_until']},'status':job['status'],'source':source}
        if kind=='message':
            user=source['username'];local_id=int(source['local_id']);shard=source['shard']
            scope=AnalysisScope(account=account,session_usernames=[user])
            request=AskRequest(question='收藏原始消息',scope=scope)
            def read():
                with self.parent.db_lock:
                    context=self.parent._context(request,'knowledge',lambda *args:None,threading.Event(),True)
                    window=context.db.get_message_window(user,local_id,shard,limit=1)
                    row=next((m for m in (window or {}).get('messages',[]) if m['local_id']==local_id and m.get('shard')==shard),None)
                    if row is None:raise ValueError('本地原消息已无法读取，不能创建原文收藏')
                    item=context.present(user,row);ref=context.citations[item['citation_id']]
                    text=item['content'] if row.get('type') in ('图片','视频','语音','动画表情') else parse_message_content(row.get('content'),row.get('type',''))['summary']
                    return {'key':f'message:{user}:{shard}:{local_id}','kind':kind,'title':ref['session_name']+'的消息',
                            'content':text,'citations':[ref],'scope':scope.model_dump(),'status':'original','source':source}
            return await asyncio.to_thread(read)
        raise ValueError('不支持的收藏来源')

    async def dispatch(self,method,params):
        account=params.get('account','');AnalysisScope(account=account,all_sessions=True)
        if method=='knowledge_source':
            snapshot=await self.source(account,params['source'])
            with self.parent.repository.connection() as conn:
                row=conn.execute('SELECT id FROM knowledge_items WHERE account=? AND source_key=?',(account,snapshot['key'])).fetchone()
            return {**snapshot,'existing_id':row['id'] if row else None}
        if method=='knowledge_list':
            items=self.search(account,str(params.get('query','')),str(params.get('tag','')))
            with self.parent.repository.connection() as conn:
                tags=sorted({tag for row in conn.execute('SELECT metadata FROM knowledge_items WHERE account=?',(account,)) for tag in json.loads(row[0])['tags']})
                total=conn.execute('SELECT COUNT(*) FROM knowledge_items WHERE account=?',(account,)).fetchone()[0]
            return {'items':[{**item,'snapshot':{**item['snapshot'],'content':item['snapshot']['content'][:300],'citations':[]}} for item in items],'tags':tags,'total':total,'limited':len(items)>=200}
        if method=='knowledge_get':return self.item(account,params['item_id'])
        if method=='knowledge_save':
            meta=KnowledgeMetadata.model_validate(params['metadata'])
            if params.get('item_id'):
                item=self.item(account,params['item_id'])
                with self.parent.repository.connection() as conn:
                    conn.execute('UPDATE knowledge_items SET metadata=?,updated=? WHERE account=? AND id=?',(meta.model_dump_json(),time.time(),account,item['id']))
                return self.item(account,item['id'])
            snapshot=await self.source(account,params['source']);key=snapshot.pop('key');now=time.time()
            with self.parent.repository.connection() as conn:
                existing=conn.execute('SELECT id FROM knowledge_items WHERE account=? AND source_key=?',(account,key)).fetchone()
                if existing:return self.item(account,existing['id'])
                item_id=uuid.uuid4().hex
                conn.execute('INSERT INTO knowledge_items VALUES(?,?,?,?,?,?,?)',(item_id,account,key,meta.model_dump_json(),json.dumps(snapshot,ensure_ascii=False),now,now))
            return self.item(account,item_id)
        if method=='knowledge_delete':
            self.item(account,params['item_id'])
            with self.parent.repository.connection() as conn:conn.execute('DELETE FROM knowledge_items WHERE account=? AND id=?',(account,params['item_id']))
            return {'deleted':True}
        raise ValueError('未知收藏操作')
