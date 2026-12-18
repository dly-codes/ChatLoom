# 来源：本地已验证项目 wechat_ai/verify_briefing.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""今日简报离线验证：聚合、已读、快照时间及账号隔离。"""
import tempfile
import time
import unittest

from .models import AnalysisScope,AskRequest
from .repository import Repository
from .service import AIService
from .task_models import TaskDefinition


class BriefingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.events=[]
        self.service=AIService(self.events.append,Repository(self.folder.name),db_factory=self.no_database)
        self.now=int(time.time())
        self.params={'account':'fixture','start_time':self.now-100,'end_time':self.now+1}

    def no_database(self,*args):
        raise AssertionError('首页不应读取微信数据库')

    async def asyncTearDown(self):
        await self.service.close()
        self.folder.cleanup()

    def report(self,answer='测试任务报告',status='completed'):
        task=self.service.tasks.create('fixture',TaskDefinition(name='日报',prompt='总结群聊',usernames=['g@chatroom']))['task']
        eid=self.service.tasks.run_once('fixture',task['id'])['execution_id']
        snapshot=self.service.tasks.store.execution('fixture',eid)['snapshot']
        scope=AnalysisScope(account='fixture',session_usernames=['g@chatroom'],start_time=snapshot['start_time'],end_time=snapshot['end_time'])
        cid,rid=self.service.repository.start_run(AskRequest(question='总结',scope=scope),'fixture',kind='task')
        self.service.repository.progress(rid,status=status,answer=answer)
        self.service.tasks.store.update(eid,status=status,finished=self.now,conversation_id=cid,ai_run_id=rid)
        return eid,rid

    def dashboard(self,title='讨论重点',updated=None,processed=3):
        result={'groups':[{'username':'g@chatroom','name':'测试群','processed':processed}],
                'highlights':[{'id':'card','title':title,'summary':'已存在的分析','group_username':'g@chatroom','citations':[]}],
                'knowledge':[],'coverage_until':self.now-5}
        config={'groups':['g@chatroom'],'start_time':self.now-86400,'end_time':self.now}
        jid=self.service.dashboard.store.start('fixture',config,result)
        self.service.dashboard.store.progress(jid,'completed',result)
        with self.service.repository.connection() as conn:conn.execute('UPDATE dashboard_jobs SET updated=? WHERE id=?',(updated if updated is not None else self.now,jid))
        return jid

    async def feed(self):
        return await self.service.dispatch('briefing_state',self.params)

    async def test_aggregate_preserves_source_scope_without_model(self):
        eid,_=self.report(status='incomplete');self.dashboard()
        data=await self.feed()
        self.assertEqual(data['counts']['reports'],1)
        self.assertEqual(data['counts']['highlights'],1)
        task=next(item for item in data['items'] if item['kind']=='task')
        self.assertEqual(task['status'],'incomplete')
        self.assertEqual(task['scope']['start_time'],self.service.tasks.store.execution('fixture',eid)['snapshot']['start_time'])
        self.assertIsNone(self.service.active)
        self.assertFalse(self.service.repository.conversations('fixture'))

    async def test_read_persists_across_restart(self):
        self.report();self.dashboard()
        for item in (await self.feed())['items']:
            await self.service.dispatch('briefing_read',{'account':'fixture','item_id':item['id'],'revision':item['revision']})
        await self.service.close()
        self.service=AIService(self.events.append,Repository(self.folder.name),db_factory=self.no_database)
        self.assertEqual((await self.feed())['counts']['unread'],0)

    async def test_account_isolation_and_range_validation(self):
        self.report();self.dashboard()
        item=(await self.feed())['items'][0]
        other=await self.service.dispatch('briefing_state',{**self.params,'account':'other'})
        self.assertFalse(other['items'])
        with self.assertRaises(ValueError):
            await self.service.dispatch('briefing_read',{'account':'other','item_id':item['id'],'revision':item['revision']})
        with self.assertRaises(ValueError):
            await self.service.dispatch('briefing_state',{'account':'fixture','start_time':0,'end_time':40*86400})

    async def test_latest_group_snapshot_avoids_duplicate_old_cards(self):
        self.dashboard('旧重点',self.now-4)
        self.dashboard('新重点',self.now-2)
        data=await self.feed()
        self.assertEqual([i['title'] for i in data['items']],['新重点'])

    async def test_unprocessed_new_group_does_not_hide_previous_result(self):
        self.dashboard('已有重点',self.now-4)
        self.dashboard('尚未生成',self.now-1,processed=0)
        self.assertEqual([i['title'] for i in (await self.feed())['items']],['已有重点'])

    async def test_stale_revision_cannot_acknowledge_new_report(self):
        eid,_=self.report()
        item=(await self.feed())['items'][0]
        self.service.tasks.store.update(eid,status='incomplete')
        with self.assertRaises(ValueError):
            await self.service.dispatch('briefing_read',{'account':'fixture','item_id':item['id'],'revision':item['revision']})

    async def test_timestamp_fraction_in_same_second_is_included(self):
        self.params['end_time']=self.now
        self.dashboard(updated=self.now+0.25)
        self.assertEqual((await self.feed())['counts']['highlights'],1)

    async def test_reading_report_elsewhere_clears_home_unread(self):
        eid,_=self.report()
        await self.service.tasks.dispatch('tasks_report',{'account':'fixture','execution_id':eid})
        self.assertEqual((await self.feed())['counts']['unread'],0)


if __name__=='__main__':
    unittest.main()
