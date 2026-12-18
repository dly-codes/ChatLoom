# 来源：本地已验证项目 wechat_ai/task_store.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""任务、执行周期和报告的持久化与幂等排队。"""

import json
import time
import uuid
from datetime import datetime, timezone, timedelta

from .task_models import TaskDefinition, next_due, latest_due, message_window, schedule_label


class TaskStore:
    def __init__(self, repo):
        self.repo=repo
        with repo.connection() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS analysis_tasks(id TEXT PRIMARY KEY,account TEXT NOT NULL,data TEXT NOT NULL,enabled INTEGER NOT NULL,
                    next_run REAL,created REAL NOT NULL,updated REAL NOT NULL,watermark REAL,pause_reason TEXT,version INTEGER NOT NULL DEFAULT 1);
                CREATE INDEX IF NOT EXISTS analysis_tasks_due ON analysis_tasks(enabled,next_run);
                CREATE TABLE IF NOT EXISTS task_executions(id TEXT PRIMARY KEY,task_id TEXT NOT NULL,account TEXT NOT NULL,occurrence TEXT NOT NULL,
                    data TEXT NOT NULL,status TEXT NOT NULL,due REAL NOT NULL,created REAL NOT NULL,started REAL,finished REAL,
                    ai_run_id TEXT,conversation_id TEXT,error TEXT,usage TEXT,retry_at REAL NOT NULL DEFAULT 0,unread INTEGER NOT NULL DEFAULT 1,
                    UNIQUE(task_id,occurrence));
                CREATE TABLE IF NOT EXISTS task_attempt_usage(execution_id TEXT NOT NULL,attempt INTEGER NOT NULL,task_id TEXT NOT NULL,started REAL NOT NULL,usage TEXT NOT NULL,PRIMARY KEY(execution_id,attempt));
                CREATE TABLE IF NOT EXISTS task_node_cache(cache_key TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS task_execution_progress(execution_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS task_execution_plans(execution_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS task_report_cache(cache_key TEXT PRIMARY KEY,data TEXT NOT NULL);
            ''')
            for row in conn.execute("SELECT p.execution_id,p.data FROM task_execution_progress p JOIN task_executions e ON e.id=p.execution_id WHERE e.status='running'").fetchall():
                progress=json.loads(row['data']);progress['stage']='上次执行中断，可续跑';progress['reason']='客户端或服务已退出，已完成分段保留'
                conn.execute('UPDATE task_execution_progress SET data=? WHERE execution_id=?',(json.dumps(progress,ensure_ascii=False),row['execution_id']))
            conn.execute("UPDATE task_executions SET status='interrupted',error='上次客户端或服务退出，任务中断；已保存的报告可查看' WHERE status='running'")

    def plan(self, execution_id):
        with self.repo.connection() as conn:
            row=conn.execute('SELECT data FROM task_execution_plans WHERE execution_id=?',(execution_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_plan(self, execution_id, plan):
        with self.repo.connection() as conn:
            conn.execute('INSERT OR REPLACE INTO task_execution_plans VALUES(?,?)',(execution_id,json.dumps(plan,ensure_ascii=False,default=str)))
            conn.execute('INSERT OR REPLACE INTO task_execution_progress VALUES(?,?)',(execution_id,json.dumps(plan.get('progress',{}),ensure_ascii=False,default=str)))

    def progress(self, execution_id):
        with self.repo.connection() as conn:
            row=conn.execute('SELECT data FROM task_execution_progress WHERE execution_id=?',(execution_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def resume(self, account, execution_id):
        execution=self.execution(account,execution_id)
        task=self.get(account,execution['task_id'])
        if execution['status'] not in ('failed','cancelled','interrupted','incomplete','partial','skipped'):
            raise ValueError('只有未完成的执行才能续跑')
        if not self.plan(execution_id):raise ValueError('旧版执行没有分段快照，请使用立即执行创建新分析')
        snapshot=execution['snapshot']
        # 只采用最新预算，原问题、聊天和时间快照保持不变。
        for key in ('token_limit','request_limit','monthly_token_limit'):
            snapshot['definition'][key]=task['definition'][key]
        with self.repo.connection() as conn:
            if conn.execute("SELECT 1 FROM task_executions WHERE task_id=? AND status IN ('running','queued')",(task['id'],)).fetchone():
                raise ValueError('该任务已有排队或运行中的执行，请先停止')
            conn.execute("UPDATE task_executions SET status='queued',data=?,finished=NULL,error=NULL,retry_at=0,unread=1 WHERE id=?",(json.dumps(snapshot,ensure_ascii=False),execution_id))
        return {'execution_id':execution_id,'message':'已排队续跑；保留原时间快照与已完成分段，本轮使用当前任务预算'}

    def _task(self,row):
        task=dict(row);task['definition']=json.loads(task.pop('data'));task['enabled']=bool(task['enabled']);task['schedule_label']=schedule_label(TaskDefinition.model_validate(task['definition']).schedule)
        return task

    def get(self,account,task_id):
        with self.repo.connection() as conn:row=conn.execute('SELECT * FROM analysis_tasks WHERE account=? AND id=?',(account,task_id)).fetchone()
        if not row:raise ValueError('任务不存在或不属于当前微信账号')
        return self._task(row)

    def list(self,account):
        with self.repo.connection() as conn:
            rows=conn.execute('SELECT * FROM analysis_tasks WHERE account=? ORDER BY created DESC',(account,)).fetchall()
            latest={}
            for row in conn.execute('SELECT * FROM task_executions WHERE account=? ORDER BY created',(account,)):
                latest[row['task_id']]=self._execution(row)
        return [dict(self._task(row),last_execution=latest.get(row['id'])) for row in rows]

    def save(self,account,definition,task_id=None):
        definition=TaskDefinition.model_validate(definition);now=time.time();old=self.get(account,task_id) if task_id else None
        anchor=old['created'] if old else now;due=next_due(definition.schedule,now,anchor)
        if due is None:raise ValueError('单次执行时间已过去，请选择未来时间')
        task_id=task_id or uuid.uuid4().hex
        with self.repo.connection() as conn:
            if old:
                conn.execute('UPDATE analysis_tasks SET data=?,next_run=?,updated=?,version=version+1 WHERE account=? AND id=?',
                             (definition.model_dump_json(),due,now,account,task_id))
                conn.execute("UPDATE task_executions SET status='cancelled',error='任务配置已更新，旧的排队执行已取消',finished=? WHERE task_id=? AND status='queued'",(now,task_id))
            else:conn.execute('INSERT INTO analysis_tasks(id,account,data,enabled,next_run,created,updated) VALUES(?,?,?,1,?,?,?)',
                              (task_id,account,definition.model_dump_json(),due,now,now))
        return self.get(account,task_id)

    def enable(self,account,task_id,enabled):
        task=self.get(account,task_id);now=time.time();due=next_due(TaskDefinition.model_validate(task['definition']).schedule,now,task['created']) if enabled else task['next_run']
        if enabled and due is None:raise ValueError('单次任务已结束，请修改执行时间')
        with self.repo.connection() as conn:
            conn.execute('UPDATE analysis_tasks SET enabled=?,next_run=?,pause_reason=NULL,updated=? WHERE id=? AND account=?',(int(enabled),due,now,task_id,account))
            if not enabled:conn.execute("UPDATE task_executions SET status='cancelled',error='任务已暂停',finished=? WHERE task_id=? AND status='queued'",(now,task_id))
        return self.get(account,task_id)

    def delete(self,account,task_id):
        self.get(account,task_id)
        with self.repo.connection() as conn:
            conn.execute('DELETE FROM analysis_tasks WHERE id=? AND account=?',(task_id,account))
            conn.execute("UPDATE task_executions SET status='cancelled',error='任务已删除',finished=? WHERE task_id=? AND status='queued'",(time.time(),task_id))
        return {'deleted':True,'id':task_id}

    def enqueue(self,task,due,occurrence,reason):
        due=int(due)
        definition=TaskDefinition.model_validate(task['definition']);start,end=message_window(definition,due,task['created'],task['watermark'])
        if end<start:start=end
        snapshot={'definition':definition.model_dump(),'start_time':start,'end_time':end,'reason':reason,'task_name':definition.name,'version':task['version']}
        run_id=uuid.uuid4().hex
        with self.repo.connection() as conn:
            existing=conn.execute("SELECT id FROM task_executions WHERE task_id=? AND status IN ('queued','running')",(task['id'],)).fetchone()
            if existing:return existing[0]
            conn.execute("INSERT OR IGNORE INTO task_executions(id,task_id,account,occurrence,data,status,due,created) VALUES(?,?,?,?,?,'queued',?,?)",
                         (run_id,task['id'],task['account'],occurrence,json.dumps(snapshot,ensure_ascii=False),due,time.time()))
            row=conn.execute('SELECT id FROM task_executions WHERE task_id=? AND occurrence=?',(task['id'],occurrence)).fetchone()
        return row[0]

    def collect_due(self,now=None):
        now=time.time() if now is None else now
        with self.repo.connection() as conn:rows=conn.execute('SELECT * FROM analysis_tasks WHERE enabled=1 AND next_run<=?',(now,)).fetchall()
        for row in rows:
            task=self._task(row)
            with self.repo.connection() as conn:
                if conn.execute("SELECT 1 FROM task_executions WHERE task_id=? AND status IN ('queued','running')",(task['id'],)).fetchone():continue
            definition=TaskDefinition.model_validate(task['definition']);due=latest_due(definition.schedule,task['next_run'],now,task['created'])
            reason='恢复运行补最近一期，较早漏跑已合并' if due>task['next_run'] else '计划执行'
            self.enqueue(task,due,'scheduled:'+str(due),reason)
            following=next_due(definition.schedule,now,task['created'])
            with self.repo.connection() as conn:conn.execute('UPDATE analysis_tasks SET next_run=?,enabled=? WHERE id=?',(following,int(following is not None),task['id']))

    def queued(self,now=None):
        with self.repo.connection() as conn:
            row=conn.execute("SELECT e.* FROM task_executions e JOIN analysis_tasks t ON t.id=e.task_id WHERE e.status='queued' AND e.retry_at<=? ORDER BY e.created LIMIT 1",(now or time.time(),)).fetchone()
        return self._execution(row) if row else None

    def _execution(self,row):
        value=dict(row);value['snapshot']=json.loads(value.pop('data'));value['usage']=json.loads(value['usage']) if value['usage'] else None
        return value

    def executions(self,account,task_id=None):
        with self.repo.connection() as conn:
            rows=conn.execute('SELECT * FROM task_executions WHERE account=?'+(' AND task_id=?' if task_id else '')+' ORDER BY created DESC LIMIT 100',
                              (account,task_id) if task_id else (account,)).fetchall()
        return [self._execution(row) for row in rows]

    def execution(self,account,run_id):
        with self.repo.connection() as conn:row=conn.execute('SELECT * FROM task_executions WHERE account=? AND id=?',(account,run_id)).fetchone()
        if not row:raise ValueError('运行记录不存在或不属于当前账号')
        return self._execution(row)

    def update(self,run_id,**fields):
        if not set(fields)<={'status','started','finished','ai_run_id','conversation_id','error','usage','retry_at','unread'}:raise ValueError('非法任务运行字段')
        with self.repo.connection() as conn:conn.execute('UPDATE task_executions SET '+','.join(key+'=?' for key in fields)+' WHERE id=?',(*fields.values(),run_id))

    def claim(self,run_id):
        with self.repo.connection() as conn:return bool(conn.execute("UPDATE task_executions SET status='running',started=?,error=NULL WHERE id=? AND status='queued'",(time.time(),run_id)).rowcount)

    def month_used(self,task,now=None):
        definition=TaskDefinition.model_validate(task['definition']);zone=timezone(timedelta(minutes=definition.schedule.utc_offset_minutes));local=datetime.fromtimestamp(now or time.time(),zone);start=local.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp()
        with self.repo.connection() as conn:
            rows=conn.execute('SELECT usage FROM task_attempt_usage WHERE task_id=? AND started>=? UNION ALL SELECT usage FROM task_executions e WHERE task_id=? AND created>=? AND usage IS NOT NULL AND NOT EXISTS(SELECT 1 FROM task_attempt_usage a WHERE a.execution_id=e.id)',(task['id'],start,task['id'],start)).fetchall()
        return sum((json.loads(row[0]).get('input_tokens',0)+json.loads(row[0]).get('output_tokens',0)) for row in rows)

    def checkpoint(self,task_id,end,version=None):
        with self.repo.connection() as conn:
            conn.execute('UPDATE analysis_tasks SET watermark=MAX(COALESCE(watermark,0),?) WHERE id=?'+(' AND version=?' if version is not None else ''),(end,task_id,version) if version is not None else (end,task_id))
