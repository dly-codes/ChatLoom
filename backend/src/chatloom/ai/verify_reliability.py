# 来源：本地已验证项目 wechat_ai/verify_reliability.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""离线回归验证：不读取微信、不联网、不使用用户模型密钥。"""
import json
import re
import tempfile
import unittest

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from .repository import Repository
from .service import AIService
from .task_models import TaskDefinition


class FixtureDB:
    """固定消息与时间，用于验证快照而不是本地微信状态。"""
    account='fixture'

    def __init__(self, count=100):
        self.count=count
        self.reads=0

    def get_sessions(self, limit=-1):
        return [{'username':'group@chatroom'}]

    def get_nickname(self, user):
        return '测试群'

    def get_messages(self, user, limit=20, offset=0, **kwargs):
        self.reads+=1
        return [{'local_id':i,'shard':'message_0.db','content':'项目讨论与进展。'*70+str(i),
                 'type':'文本','create_time':1700000000+i,'sender_username':'wxid_test'}
                for i in range(offset,min(offset+limit,self.count))]

    def get_message_stats(self, user, start_time=None, end_time=None):
        return {'count':self.count,'sort_seq':self.count}


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncio
        asyncio.get_running_loop().slow_callback_duration=2
        self.folder=tempfile.TemporaryDirectory()
        self.db=FixtureDB()
        self.calls=[]
        self.fail_at=None
        self.service=AIService(lambda event:None,Repository(self.folder.name),FunctionModel(self.model),lambda account:self.db)

    async def asyncTearDown(self):
        await self.service.close()
        self.folder.cleanup()

    async def model(self, messages, info):
        payload=json.loads(messages[-1].parts[0].content)
        self.calls.append(payload)
        if len(self.calls)==self.fail_at:
            raise RuntimeError('模拟网络中断')
        refs=[m['id'] for m in payload.get('messages',[])] or re.findall(r'\[W:([a-f0-9]+)\]',json.dumps(payload))
        text='已经分析本段内容。'+(' [W:'+refs[0]+']' if refs else '')
        return ModelResponse(parts=[TextPart(text)],usage=RequestUsage(input_tokens=100,output_tokens=20))

    def create(self, **values):
        return self.service.tasks.create('fixture',TaskDefinition(name='测试任务',prompt='按群整理重点',usernames=['group@chatroom'],**values))['task']

    async def execute(self, task):
        eid=self.service.tasks.run_once('fixture',task['id'])['execution_id']
        await self.service.tasks.tick()
        if self.service.active:await self.service.active
        return eid

    async def resume(self, eid):
        await self.service.tasks.dispatch('tasks_resume',{'account':'fixture','execution_id':eid})
        await self.service.tasks.tick()
        await self.service.active

    async def test_failure_resume_snapshot_and_sources(self):
        self.fail_at=2
        task=self.create()
        eid=await self.execute(task)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'failed')
        plan=self.service.tasks.store.plan(eid)
        self.assertEqual(sum(n.get('answer') is not None for n in plan['nodes']),1)
        reads=self.db.reads
        self.db.count=500
        await self.resume(eid)
        self.assertEqual(self.db.reads,reads)
        self.assertEqual(self.calls.count(self.calls[0]),1)
        execution=self.service.tasks.store.execution('fixture',eid)
        self.assertEqual(execution['status'],'completed')
        progress=self.service.tasks.store.progress(eid)
        self.assertEqual(progress['groups'][0]['processed'],100)
        report=await self.service.tasks.dispatch('tasks_report',{'account':'fixture','execution_id':eid})
        self.assertTrue(report['report']['citations'])
        self.assertEqual(len(report['report']['model_calls']),len(self.calls))
        self.assertFalse(self.service.repository.conversations('fixture'))

    async def test_request_budget_and_multiple_resumes(self):
        task=self.create(request_limit=3)
        eid=await self.execute(task)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'incomplete')
        self.assertEqual(len(self.calls),3)
        self.assertIsNone(self.service.tasks.store.get('fixture',task['id'])['watermark'])
        for _ in range(5):
            if self.service.tasks.store.execution('fixture',eid)['status']=='completed':break
            before=len(self.calls)
            await self.resume(eid)
            self.assertLessEqual(len(self.calls)-before,3)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'completed')
        self.assertIsNotNone(self.service.tasks.store.get('fixture',task['id'])['watermark'])

    async def test_token_preflight_no_paid_request(self):
        task=self.create(token_limit=5000)
        eid=await self.execute(task)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'incomplete')
        self.assertEqual(len(self.calls),0)
        self.assertEqual(self.service.tasks.store.progress(eid)['done'],0)

    async def test_completed_segments_cached_for_same_source(self):
        task=self.create()
        await self.execute(task)
        count=len(self.calls)
        eid=await self.execute(task)
        self.assertEqual(len(self.calls),count)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'completed')
        self.assertGreater(self.service.tasks.store.progress(eid)['cached_chunks'],0)

    async def test_rule_change_invalidates_new_execution_cache(self):
        from unittest.mock import patch
        from .summary_rules import stage_rules
        task=self.create()
        await self.execute(task)
        count=len(self.calls)
        with patch('chatloom.ai.task_runner.stage_rules',side_effect=lambda kind:stage_rules(kind)+'\n额外要求：保留部署风险。'):
            eid=await self.execute(task)
        self.assertGreater(len(self.calls),count)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'completed')
        self.assertEqual(self.service.tasks.store.progress(eid)['cached_chunks'],0)

    async def test_resume_freezes_rules_and_preserves_legacy_plan(self):
        from unittest.mock import patch
        from .task_runner import LEGACY_RULES
        self.fail_at=2
        task=self.create()
        eid=await self.execute(task)
        rules=self.service.tasks.store.plan(eid)['analysis_rules']
        with patch('chatloom.ai.task_runner.stage_rules',side_effect=AssertionError('续跑不能重新加载规则')):
            await self.resume(eid)
        self.assertEqual(self.service.tasks.store.plan(eid)['analysis_rules'],rules)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'completed')
        # 模拟升级前已保存、没有规则快照的旧执行。
        self.fail_at=len(self.calls)+2
        old_task=self.service.tasks.create('fixture',TaskDefinition(name='旧任务',prompt='另一个旧任务',usernames=['group@chatroom']))['task']
        eid=await self.execute(old_task)
        plan=self.service.tasks.store.plan(eid)
        plan['version']=1
        plan.pop('analysis_rules')
        self.service.tasks.store.save_plan(eid,plan)
        with patch('chatloom.ai.task_runner.stage_rules',side_effect=AssertionError('旧快照不能升级规则')):
            await self.resume(eid)
        self.assertEqual(set(self.service.tasks.store.plan(eid)['analysis_rules'].values()),{LEGACY_RULES})
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'completed')

    async def test_empty_source_without_model_request(self):
        self.db.count=0
        task=self.create()
        eid=await self.execute(task)
        self.assertEqual(len(self.calls),0)
        result=await self.service.tasks.dispatch('tasks_report',{'account':'fixture','execution_id':eid})
        self.assertEqual(result['execution']['status'],'completed')
        self.assertIn('没有聊天消息',result['report']['answer'])

    async def test_account_scope_and_deleted_task_resume(self):
        self.fail_at=2
        task=self.create()
        eid=await self.execute(task)
        with self.assertRaises(ValueError):self.service.tasks.store.resume('other',eid)
        self.service.tasks.store.delete('fixture',task['id'])
        with self.assertRaises(ValueError):self.service.tasks.store.resume('fixture',eid)
        self.assertIsNotNone(self.service.tasks.store.execution('fixture',eid))

    async def test_monthly_ledger_not_double_counted_after_resume(self):
        self.fail_at=2
        task=self.create()
        eid=await self.execute(task)
        await self.resume(eid)
        execution=self.service.tasks.store.execution('fixture',eid)
        expected=execution['usage']['input_tokens']+execution['usage']['output_tokens']
        self.assertEqual(self.service.tasks.store.month_used(task),expected)

    async def test_restart_retains_checkpoints(self):
        self.fail_at=2
        task=self.create()
        eid=await self.execute(task)
        self.service.tasks.store.update(eid,status='running')
        await self.service.close()
        self.service=AIService(lambda event:None,Repository(self.folder.name),FunctionModel(self.model),lambda account:self.db)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'interrupted')
        await self.resume(eid)
        self.assertEqual(self.service.tasks.store.execution('fixture',eid)['status'],'completed')
        self.assertEqual(self.calls.count(self.calls[0]),1)

    async def test_normal_question_reports_actual_reads(self):
        import threading
        from .models import AnalysisScope,AskRequest
        from .tools import ToolContext
        request=AskRequest(question='总结讨论',scope=AnalysisScope(account='fixture',session_usernames=['group@chatroom']))
        cid,rid=self.service.repository.start_run(request,'fixture')
        context=ToolContext(self.db,request.scope,self.service.repository,rid,lambda *args:None,cancelled=threading.Event())
        context.select_time('reference')
        batch=context.call('get_conversation_batch',{},lambda:context.read_batch())
        report=self.service.repository.conversation(cid,'fixture')['runs'][0]
        self.assertEqual(report['coverage']['read_messages'],batch['returned'])
        self.assertEqual(report['coverage']['groups'][0]['total'],100)
        self.assertLess(report['coverage']['read_messages'],100)

    async def test_specialized_summary_modes_query_real_tools(self):
        from pydantic_ai.messages import ToolCallPart,ToolReturnPart
        from .agent import create_agent
        from .models import AnalysisScope,AskRequest
        from .tools import ToolContext
        self.db.count=1
        for skill in ('meeting-summary','knowledge-extraction'):
            request=AskRequest(question='总结讨论',skill=skill,scope=AnalysisScope(account='fixture',session_usernames=['group@chatroom']))
            _,rid=self.service.repository.start_run(request,'fixture')
            context=ToolContext(self.db,request.scope,self.service.repository,rid,lambda *args:None)
            async def model(messages,info):
                self.assertIn('适配 PM Skills',info.instructions)
                self.assertIn('适配 Fabric',info.instructions)
                returned={p.tool_name:p.content for m in messages for p in m.parts if isinstance(p,ToolReturnPart)}
                for name,args in [('get_analysis_scope',{}),('select_time_range',{'source':'reference'}),('get_conversation_batch',{})]:
                    if name not in returned:return ModelResponse(parts=[ToolCallPart(name,args)])
                return ModelResponse(parts=[TextPart('已读取原文 [W:'+next(iter(context.citations))+']')])
            result=await create_agent({},skill,FunctionModel(model)).run(request.question,deps=context)
            self.assertTrue(context.time_resolved)
            self.assertTrue(context.citations)
            self.assertIn('[W:',result.output)

    async def test_dashboard_rule_change_invalidates_cache(self):
        from unittest.mock import patch
        from pydantic_ai.models.function import DeltaToolCall
        from .summary_rules import dashboard_rules
        self.db.count=1
        calls=[]
        async def stream(messages,info):
            calls.append(info.instructions)
            self.assertIn('适配 PM Skills',info.instructions)
            self.assertIn('适配 Fabric',info.instructions)
            yield {0:DeltaToolCall(name=info.output_tools[0].name,json_args=json.dumps({'highlights':[],'knowledge':[]}))}
        self.service.model=FunctionModel(stream_function=stream)
        self.service.dashboard.store.save_follows('fixture',['group@chatroom'])
        params={'account':'fixture','start_time':0,'end_time':1800000000}
        async def generate():
            result=await self.service.dispatch('dashboard_generate',params)
            await self.service.active
            self.assertEqual(self.service.dashboard.store.job('fixture',result['job_id'])['status'],'completed')
        await generate()
        await generate()
        self.assertEqual(len(calls),1)
        with patch('chatloom.ai.dashboard.dashboard_rules',return_value=dashboard_rules()+'\n新增提取要求'):
            await generate()
        self.assertEqual(len(calls),2)

    async def test_dashboard_large_snapshot_and_resume(self):
        from pydantic_ai.models.function import DeltaToolCall
        original=self.db.get_messages
        self.db.count=3101
        def short_messages(*args,**kwargs):
            rows=original(*args,**kwargs)
            for row in rows:row['content']='测试消息'
            return rows
        self.db.get_messages=short_messages
        count=0
        fail=True
        async def stream(messages,info):
            nonlocal count
            count+=1
            if fail and count==2:raise RuntimeError('模拟看板网络中断')
            yield {0:DeltaToolCall(name=info.output_tools[0].name,json_args=json.dumps({'highlights':[],'knowledge':[]}))}
        self.service.model=FunctionModel(stream_function=stream)
        self.service.dashboard.store.save_follows('fixture',['group@chatroom'])
        params={'account':'fixture','start_time':0,'end_time':1800000000}
        first=await self.service.dispatch('dashboard_generate',params)
        await self.service.active
        frozen=self.service.dashboard.store.snapshot(first['job_id'],'group@chatroom')
        self.assertEqual(len(frozen['rows']),3101)
        before=self.db.reads
        fail=False
        second=await self.service.dispatch('dashboard_generate',{**params,'resume_job_id':first['job_id']})
        await self.service.active
        job=self.service.dashboard.store.job('fixture',second['job_id'])
        self.assertEqual(job['status'],'completed')
        self.assertEqual(job['result']['groups'][0]['processed'],3101)
        self.assertGreater(job['result']['cached_chunks'],0)
        self.assertEqual(self.db.reads,before)


if __name__=='__main__':
    unittest.main()
