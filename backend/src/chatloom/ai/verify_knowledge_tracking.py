# 来源：本地已验证项目 wechat_ai/verify_knowledge_tracking.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""话题追踪与收藏的离线回归，不读取实际微信或调用外部模型。"""
import json
import tempfile
import time
import unittest

from pydantic_ai.messages import ModelResponse,TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage
from .models import AnalysisScope,AskRequest
from .repository import Repository
from .service import AIService
from .task_models import TaskDefinition


class FixtureDB:
    account='fixture'
    count=3
    def get_sessions(self,limit=-1):return [{'username':'g@chatroom'}]
    def get_nickname(self,user):return '测试群'
    def get_messages(self,user,limit=20,offset=0,**kwargs):
        return [{'local_id':i,'shard':'message_0.db','content':'本地部署的经验','create_time':1700000000+i,'type':'文本','sender_username':'person'} for i in range(offset,min(self.count,offset+limit))]
    def get_message_window(self,user,local_id,shard,limit=1):
        return {'messages':[{'local_id':local_id,'shard':shard,'content':'原始知识内容','create_time':1700000000,'type':'文本','sender_username':'person'}]}


class KnowledgeTrackingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncio
        asyncio.get_running_loop().slow_callback_duration=2
        self.folder=tempfile.TemporaryDirectory();self.db=FixtureDB();self.payloads=[]
        async def model(messages,info):
            payload=json.loads(messages[-1].parts[0].content);self.payloads.append(payload)
            content='首期基线' if not payload.get('baseline') else '本期新增与观点变化'
            if payload.get('messages'):content+=' [W:'+payload['messages'][0]['id']+']'
            return ModelResponse(parts=[TextPart(content)],usage=RequestUsage(input_tokens=100,output_tokens=20))
        self.service=AIService(lambda event:None,Repository(self.folder.name),FunctionModel(model),lambda account:self.db)

    async def asyncTearDown(self):
        await self.service.close();self.folder.cleanup()

    def ai_source(self,answer='部署经验分析'):
        request=AskRequest(question='总结部署经验',scope=AnalysisScope(account='fixture',session_usernames=['g@chatroom']))
        cid,rid=self.service.repository.start_run(request,'fixture')
        self.service.repository.progress(rid,status='completed',answer=answer)
        return {'kind':'ai','run_id':rid}

    async def save(self,source):
        return await self.service.dispatch('knowledge_save',{'account':'fixture','source':source,'metadata':{'title':'部署经验','tags':['经验','部署','经验'],'note':'下次实践时验证'}})

    async def test_snapshot_deduplication_and_edit(self):
        source=self.ai_source();item=await self.save(source)
        self.service.repository.progress(source['run_id'],answer='后续已改变的回答')
        self.assertEqual((await self.save(source))['id'],item['id'])
        saved=self.service.knowledge.item('fixture',item['id'])
        self.assertEqual(saved['snapshot']['content'],'部署经验分析')
        self.assertEqual(saved['metadata']['tags'],['经验','部署'])
        updated=await self.service.dispatch('knowledge_save',{'account':'fixture','item_id':item['id'],'metadata':{'title':'更新标题','tags':['已验证'],'note':'完成验证'}})
        self.assertEqual(updated['metadata']['note'],'完成验证')
        self.assertEqual(updated['snapshot'],saved['snapshot'])

    async def test_search_tags_notes_and_isolation(self):
        item=await self.save(self.ai_source())
        found=await self.service.dispatch('knowledge_list',{'account':'fixture','query':'实践 验证','tag':'部署'})
        self.assertEqual(len(found['items']),1)
        self.assertFalse((await self.service.dispatch('knowledge_list',{'account':'other'}))['items'])
        for method in ['knowledge_get','knowledge_delete']:
            with self.assertRaises(ValueError):await self.service.dispatch(method,{'account':'other','item_id':item['id']})
        with self.assertRaises(ValueError):await self.service.dispatch('knowledge_source',{'account':'other','source':self.ai_source()})

    async def test_message_source_is_read_from_database(self):
        item=await self.save({'kind':'message','username':'g@chatroom','shard':'message_0.db','local_id':7,'content':'客户端伪造文本'})
        self.assertEqual(item['snapshot']['content'],'原始知识内容')
        self.assertEqual(item['snapshot']['citations'][0]['local_id'],7)
        self.assertEqual(item['snapshot']['citations'][0]['account'],'fixture')

    async def test_delete_collection_keeps_original_analysis(self):
        source=self.ai_source();item=await self.save(source)
        await self.service.dispatch('knowledge_delete',{'account':'fixture','item_id':item['id']})
        with self.assertRaises(ValueError):self.service.knowledge.item('fixture',item['id'])
        self.assertEqual((await self.service.knowledge.source('fixture',source))['content'],'部署经验分析')

    async def execute_topic(self,task,due,key):
        eid=self.service.tasks.store.enqueue(task,due,key,'测试追踪')
        await self.service.tasks.tick();await self.service.active
        execution=self.service.tasks.store.execution('fixture',eid)
        self.assertEqual(execution['status'],'completed',execution['error'])
        return eid

    async def test_topic_initial_baseline_and_previous_comparison(self):
        task=self.service.tasks.create('fixture',TaskDefinition(mode='topic',topic='本地部署',name='追踪部署',prompt='关注新增知识与分歧',window='last_24h',usernames=['g@chatroom']))['task']
        first=await self.execute_topic(task,int(time.time())-20,'topic:first')
        self.assertNotIn('baseline',self.service.tasks.store.plan(first))
        second=await self.execute_topic(task,int(time.time())-10,'topic:second')
        plan=self.service.tasks.store.plan(second)
        self.assertEqual(plan['baseline']['execution_id'],first)
        comparisons=[p for p in self.payloads if p.get('baseline')]
        self.assertTrue(comparisons)
        self.assertEqual(comparisons[-1]['baseline']['execution_id'],first)
        self.assertIn('观点变化',comparisons[-1]['mode'])
        self.assertEqual(plan['progress']['baseline_execution_id'],first)

    async def test_topic_change_does_not_reuse_incompatible_baseline(self):
        task=self.service.tasks.create('fixture',TaskDefinition(mode='topic',topic='本地部署',name='追踪',prompt='总结变化',usernames=['g@chatroom']))['task']
        await self.execute_topic(task,int(time.time())-20,'topic:old')
        changed=self.service.tasks.update('fixture',task['id'],{**task['definition'],'topic':'项目交付'})['task']
        eid=await self.execute_topic(changed,int(time.time())-10,'topic:changed')
        self.assertNotIn('baseline',self.service.tasks.store.plan(eid))

    async def test_empty_period_does_not_become_knowledge_baseline(self):
        task=self.service.tasks.create('fixture',TaskDefinition(mode='topic',topic='部署',name='追踪',prompt='总结变化',usernames=['g@chatroom']))['task']
        self.db.count=0
        await self.execute_topic(task,int(time.time())-20,'topic:empty')
        self.db.count=3
        eid=await self.execute_topic(task,int(time.time())-10,'topic:data')
        self.assertNotIn('baseline',self.service.tasks.store.plan(eid))

    async def test_topic_requires_name(self):
        with self.assertRaises(ValueError):TaskDefinition(mode='topic',name='追踪',prompt='总结',usernames=['g@chatroom'])

    async def test_ai_collection_tools_respect_chat_scope(self):
        import threading
        from pydantic_ai.messages import ToolCallPart,ToolReturnPart
        from .agent import create_agent
        await self.save(self.ai_source())
        other_request=AskRequest(question='别的群的经验',scope=AnalysisScope(account='fixture',session_usernames=['other@chatroom']))
        _,other_rid=self.service.repository.start_run(other_request,'fixture')
        self.service.repository.progress(other_rid,status='completed',answer='另一群的经验')
        await self.save({'kind':'ai','run_id':other_rid})
        found=[]
        async def model(messages,info):
            returns=[part for message in messages for part in message.parts if isinstance(part,ToolReturnPart)]
            if not returns:return ModelResponse(parts=[ToolCallPart('search_saved_knowledge',{'query':'经验'})])
            found.extend(returns[-1].content['items'])
            return ModelResponse(parts=[TextPart('找到以前收藏的部署经验，属于历史分析。')])
        request=AskRequest(question='我收藏过哪些经验',scope=AnalysisScope(account='fixture',session_usernames=['g@chatroom']),skill='knowledge-recall')
        _,rid=self.service.repository.start_run(request,'fixture')
        context=self.service._context(request,rid,lambda *args:None,threading.Event())
        agent=create_agent({},'knowledge-recall',FunctionModel(model))
        result=await agent.run(request.question,deps=context)
        self.assertIn('历史分析',result.output)
        self.assertEqual(len(found),1)
        self.assertEqual(found[0]['source_scope']['session_usernames'],['g@chatroom'])


if __name__=='__main__':unittest.main()
