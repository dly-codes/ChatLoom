# 来源：本地已验证项目 wechat_ai/tasks.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""本地自动任务服务：调度、排队、预算、报告和运行条件检查。"""

import asyncio
import threading
import time
import uuid

from .models import AnalysisScope, AskRequest
from .task_models import TaskDefinition
from .task_store import TaskStore


class TaskService:
    def __init__(self,parent):
        self.parent=parent;self.store=TaskStore(parent.repository);self.loop_task=None;self.closing=False;self.ticking=False;self.active_execution=None

    def start(self):
        if self.loop_task is None:self.loop_task=asyncio.create_task(self._loop())

    async def close(self):
        self.closing=True
        if self.loop_task:
            self.loop_task.cancel()
            try:await self.loop_task
            except asyncio.CancelledError:pass

    def changed(self,account,task_id=None,execution_id=None):
        self.parent.emit({'event':'task_changed','account':account,'task_id':task_id,'execution_id':execution_id})

    def create(self,account,definition):
        AnalysisScope(account=account,session_usernames=TaskDefinition.model_validate(definition).usernames)
        task=self.store.save(account,definition);self.changed(account,task['id']);return {'task':task}

    def update(self,account,task_id,definition):
        AnalysisScope(account=account,session_usernames=TaskDefinition.model_validate(definition).usernames)
        task=self.store.save(account,definition,task_id);self.changed(account,task_id);return {'task':task}

    def enable(self,account,task_id,enabled):
        task=self.store.enable(account,task_id,enabled);self.changed(account,task_id);return {'task':task}

    def run_once(self,account,task_id):
        task=self.store.get(account,task_id);run_id=self.store.enqueue(task,time.time(),'manual:'+uuid.uuid4().hex,'手动执行')
        self.changed(account,task_id,run_id);return {'task':task,'execution_id':run_id,'message':'已排队，按任务的消息范围分析；不会重复并发执行'}

    async def dispatch(self,method,params):
        account=params.get('account')
        if not isinstance(account,str) or not account:raise ValueError('请先连接微信账号')
        if method=='tasks_list':return {'tasks':self.store.list(account),'executions':[dict(item,progress=self.store.progress(item['id'])) for item in self.store.executions(account)],'active_execution':self.active_execution if self.active_execution and self.active_execution['account']==account else None,'background_busy':bool(self.active_execution),'scheduler_running':self.loop_task is not None}
        if method=='tasks_create':return self.create(account,params['definition'])
        if method=='tasks_update':return self.update(account,params['task_id'],params['definition'])
        if method=='tasks_enable':return self.enable(account,params['task_id'],bool(params['enabled']))
        if method=='tasks_delete':
            if self.active_execution and self.active_execution.get('task_id')==params['task_id']:raise ValueError('请先停止当前执行，再删除任务')
            value=self.store.delete(account,params['task_id']);self.changed(account,params['task_id']);return value
        if method=='tasks_resume':
            result=self.store.resume(account,params['execution_id']);self.changed(account,execution_id=params['execution_id']);return result
        if method=='tasks_run':return self.run_once(account,params['task_id'])
        if method=='tasks_stop':
            execution=self.store.execution(account,params['execution_id'])
            if execution['status']=='queued':self.store.update(execution['id'],status='cancelled',finished=time.time(),error='用户取消排队')
            elif self.active_execution and self.active_execution['id']==execution['id']:
                self.parent.cancelled.set();self.parent.active.cancel()
                try:await self.parent.active
                except asyncio.CancelledError:pass
                current=self.store.execution(account,execution['id'])
                if current['status']=='running':
                    self.store.update(execution['id'],status='cancelled',finished=time.time(),error='用户停止任务')
                    if execution['ai_run_id']:self.parent.repository.progress(execution['ai_run_id'],status='cancelled')
            if self.active_execution and self.active_execution['id']==execution['id']:self.active_execution=None
            self.changed(account,execution['task_id'],execution['id']);return {'stopped':True}
        if method=='tasks_report':
            execution=self.store.execution(account,params['execution_id']);self.store.update(execution['id'],unread=0)
            report=None
            if execution['conversation_id']:
                runs=self.parent.repository.conversation(execution['conversation_id'],account)['runs'];report=next((run for run in runs if run['id']==execution['ai_run_id']),None)
            return {'execution':execution,'report':report,'progress':self.store.progress(execution['id'])}
        raise ValueError('未知自动任务操作')

    async def _loop(self):
        while not self.closing:
            try:await self.tick()
            except asyncio.CancelledError:raise
            except Exception:
                self.parent.emit({'event':'task_scheduler_error','error':'自动任务调度暂时失败，稍后重试；可打开任务页检查状态'})
            await asyncio.sleep(5)

    def _available(self,account):
        if self.parent.db_factory:return True
        from chatloom.application.chat_reader import list_accounts
        from chatloom.application.chat_reader import detect_running_accounts
        accounts=[item for item in list_accounts() if item['account']==account]
        return any(item['running'] for item in detect_running_accounts(accounts,account)) if accounts else False

    async def tick(self):
        if self.ticking or self.closing:return
        self.ticking=True
        try:
            self.store.collect_due()
            if self.parent.active and not self.parent.active.done():return
            execution=self.store.queued()
            if not execution:return
            task=self.store.get(execution['account'],execution['task_id']);definition=TaskDefinition.model_validate(execution['snapshot']['definition'])
            limit=definition.token_limit
            monthly_used=self.store.month_used(task)
            if definition.monthly_token_limit:
                remaining=definition.monthly_token_limit-monthly_used
                if remaining<5000:
                    self.store.update(execution['id'],status='skipped',finished=time.time(),error='任务月度 Token 预算不足，已暂停；可调整预算或下月手动恢复')
                    self.store.enable(task['account'],task['id'],False)
                    with self.parent.repository.connection() as conn:conn.execute("UPDATE analysis_tasks SET pause_reason='月度预算不足' WHERE id=?",(task['id'],))
                    self.changed(task['account'],task['id'],execution['id']);return
                limit=min(limit,remaining)
            if not await asyncio.to_thread(self._available,task['account']):
                self.store.update(execution['id'],retry_at=time.time()+300,error='指定微信账号未登录或无法读取，将于 5 分钟后检查；尚未调用模型')
                self.changed(task['account'],task['id'],execution['id']);return
            if self.closing or (self.parent.active and not self.parent.active.done()):return
            current=self.store.execution(task['account'],execution['id'])
            if current['status']!='queued' or not self.store.claim(execution['id']):return
            try:
                scope=AnalysisScope(account=task['account'],session_usernames=definition.usernames,start_time=execution['snapshot']['start_time'],end_time=execution['snapshot']['end_time'])
                request=AskRequest(question=definition.prompt,scope=scope,skill='cross-chat-analysis' if len(definition.usernames)>1 else 'conversation-summary')
                settings=self.parent.repository.get_settings(reveal=True)
                from .agent import create_model
                if self.parent.model is None:create_model(settings)
            except Exception as exc:
                self.store.update(execution['id'],status='failed',finished=time.time(),error='任务启动失败，请检查范围与模型设置');self.changed(task['account'],task['id'],execution['id']);return
            if execution['ai_run_id'] and self.store.progress(execution['id']):
                cid,rid=execution['conversation_id'],execution['ai_run_id']
                self.parent.repository.progress(rid,status='running',error=None)
            else:
                cid,rid=self.parent.repository.start_run(request,settings['model'],kind='task')
            self.store.update(execution['id'],conversation_id=cid,ai_run_id=rid)
            self.active_execution={'id':execution['id'],'task_id':task['id'],'account':task['account'],'ai_run_id':rid}
            self.parent.active_id=rid;self.parent.cancelled=threading.Event()
            self.parent.active=asyncio.create_task(self._execute(execution,request,settings,cid,rid,limit,self.parent.cancelled))
            self.changed(task['account'],task['id'],execution['id'])
        finally:self.ticking=False

    async def _execute(self,execution,request,settings,cid,rid,limit,cancelled):
        from .task_runner import run_segmented
        try:
            await run_segmented(self,execution,request,settings,cid,rid,limit,cancelled)
        finally:
            self.active_execution=None
            self.changed(request.scope.account,execution['task_id'],execution['id'])
