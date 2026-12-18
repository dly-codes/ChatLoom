"""已停用的首阶段导入实验；当前运行入口直接读取，不启动此导入器。"""
import asyncio,json,os,sys,time,uuid
from pathlib import Path
from pydantic import ValidationError

class Ingestion:
    def __init__(self,store,demo=False):self.store=store;self.demo=demo;self.tasks={};self.jobs={}
    async def worker(self,request,callback):
        env={**os.environ,'PYTHONIOENCODING':'utf-8','CHATLOOM_WORKER_CACHE':str(self.store.root/'cache'/'wechat')}
        process=await asyncio.create_subprocess_exec(sys.executable,'-m','chatloom.ingestion.worker',stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,env=env,limit=16*1024*1024)
        try:
            process.stdin.write((json.dumps(request)+'\n').encode());await process.stdin.drain();process.stdin.close()
            done=False
            while line:=await process.stdout.readline():
                data=json.loads(line)
                if data['type']=='error':raise RuntimeError(data['message'])
                if data['type']=='done':done=True
                else:await callback(data)
            await process.wait()
            if process.returncode or not done:raise RuntimeError('采集进程异常退出，已提交的消息保留')
        finally:
            if process.returncode is None:process.kill();await process.wait()
    async def discover(self):
        items=[]
        async def collect(data):items.extend(data.get('items',[]))
        await asyncio.wait_for(self.worker({'method':'accounts','provider':'demo' if self.demo else 'wechat'},collect),timeout=60)
        self.store.save_accounts(items)
        known={item['account']['id'] for item in items}
        return [{**a,'online':a.get('online') if a['id'] in known else False} for a in self.store.accounts()]
    def start(self,account_id,history_days):
        account=self.store.account(account_id);descriptor=self.store.account(account_id,private=True)
        if not account['supported']:raise ValueError('此版本尚未适配，可继续阅读已导入数据')
        if account_id in self.tasks and not self.tasks[account_id].done():raise ValueError('这个账号已有同步任务运行')
        job_id=str(uuid.uuid4());now=time.time()
        with self.store.app() as c:c.execute('INSERT INTO sync_jobs VALUES(?,?,?,?,?,?,?)',(job_id,account_id,'queued','{}',None,now,now))
        self.tasks[account_id]=asyncio.create_task(self.run(job_id,account_id,descriptor,history_days));self.jobs[job_id]=self.tasks[account_id];return self.store.job(job_id)
    async def run(self,job_id,account_id,descriptor,history_days):
        count=0;state='running';error=None;progress={}
        def publish():
            with self.store.app() as c:c.execute('UPDATE sync_jobs SET status=?,progress=?,error=?,updated=? WHERE id=?',(state,json.dumps(progress,ensure_ascii=False),error,time.time(),job_id))
            self.store.event('sync.progress',{'job_id':job_id,'status':state,'progress':progress,'error':error},account_id)
        try:
            publish()
            async def receive(data):
                nonlocal count,progress
                batch=data['batch'];await asyncio.to_thread(self.store.ingest,account_id,batch)
                count+=len(batch.get('messages',[]));progress={'messages_scanned':count,'conversation':batch.get('conversation_name','正在更新聊天列表'),'history_days':history_days};publish()
            await self.worker({'method':'sync','provider':descriptor['provider'],'descriptor':descriptor,'history_days':history_days,'checkpoints':self.store.checkpoints(account_id)},receive)
            state='completed'
        except asyncio.CancelledError:state='cancelled';error='已停止同步，已提交的消息保留'
        except ValidationError as exc:
            state='failed'
            fields=', '.join(sorted({'.'.join(str(part) for part in item['loc']) for item in exc.errors(include_input=False)}))
            error=f'数据源返回的消息格式不符合标准（字段：{fields}），同步已停止；已保存的消息保留，可重新同步。'
        except Exception as exc:state='failed';error=str(exc)
        finally:publish()
    async def close(self):
        pending=[t for t in self.tasks.values() if not t.done()]
        for task in pending:task.cancel()
        await asyncio.gather(*pending,return_exceptions=True)

    async def cancel(self,job_id):
        job=self.store.job(job_id);task=self.jobs.get(job_id)
        if task and not task.done():
            task.cancel()
            try:await task
            except asyncio.CancelledError:
                with self.store.app() as c:c.execute("UPDATE sync_jobs SET status='cancelled',error='用户停止同步',updated=? WHERE id=?",(time.time(),job_id))
        return self.store.job(job_id)
