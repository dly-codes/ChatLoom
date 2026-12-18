# 来源：本地已验证项目 wechat_ai/briefing.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""今日简报只聚合本地已有结果，不触发模型或读取微信原文。"""
import hashlib
import json
import re
import time
from datetime import datetime

from .models import AnalysisScope


def revision(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


class BriefingService:
    def __init__(self,parent):
        self.parent=parent
        with parent.repository.connection() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS briefing_reads(account TEXT NOT NULL,item_key TEXT NOT NULL,revision TEXT NOT NULL,read_at REAL NOT NULL,PRIMARY KEY(account,item_key))')

    def task_item(self,row):
        snapshot=json.loads(row['data'])
        return {'id':'task:'+row['id'],'kind':'task','title':snapshot['task_name'],'summary':row['excerpt'] or row['error'] or '尚未产生回答，请查看执行状态',
                'status':row['status'],'created':row['finished'] or row['created'],'execution_id':row['id'],'has_report':bool(row['answer_length']),
                'scope':{'account':row['account'],'session_usernames':snapshot['definition']['usernames'],'start_time':snapshot['start_time'],'end_time':snapshot['end_time']},
                'revision':revision([row['id'],row['status'],row['answer_updated'],row['error']]),'unread':bool(row['unread'])}

    def dashboard_item(self,job,card,kind,config=None,result=None):
        if config is None:config=json.loads(job['config'])
        if result is None:result=json.loads(job['result'])
        return {'id':f"dashboard:{job['id']}:{card['id']}",'kind':kind,'title':card['title'],'summary':card['summary'],
                'group_username':card['group_username'],'group_name':next((g.get('name',g['username']) for g in result['groups'] if g['username']==card['group_username']),card['group_username']),
                'citations':card.get('citations',[]),'conclusions':card.get('conclusions',[]),'differences':card.get('differences',[]),
                'status':job['status'],'created':job['updated'],'job_id':job['id'],
                'scope':{'account':job['account'],'session_usernames':[card['group_username']],'start_time':config['start_time'],'end_time':result['coverage_until']},
                'revision':revision([card,result['coverage_until'],job['status']]),'unread':True}

    def task_rows(self,conn,account,where='',args=()):
        return conn.execute('''SELECT e.*,substr(r.answer,1,360) AS excerpt,length(r.answer) AS answer_length,r.updated AS answer_updated
            FROM task_executions e LEFT JOIN runs r ON r.id=e.ai_run_id WHERE e.account=? '''+where+' ORDER BY COALESCE(e.finished,e.created) DESC LIMIT 100',(account,*args)).fetchall()

    async def dispatch(self,method,params):
        account=params.get('account','')
        AnalysisScope(account=account,all_sessions=True)
        if method=='briefing_read':return self.mark_read(account,params['item_id'],params['revision'])
        if method!='briefing_state':raise ValueError('未知简报操作')
        now=int(time.time());today=int(datetime.fromtimestamp(now).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
        start=int(params.get('start_time',today));end=int(params.get('end_time',now))
        if start<0 or end<start or end-start>31*86400:raise ValueError('简报范围最多31天，且开始时间不能晚于结束时间')
        with self.parent.repository.connection() as conn:
            reads={r['item_key']:r['revision'] for r in conn.execute('SELECT * FROM briefing_reads WHERE account=?',(account,))}
            tasks=[self.task_item(row) for row in self.task_rows(conn,account,"AND e.status NOT IN ('queued','running') AND COALESCE(e.finished,e.created)>=? AND COALESCE(e.finished,e.created)<?",(start,end+1))]
            jobs=conn.execute('SELECT * FROM dashboard_jobs WHERE account=? AND updated>=? AND updated<? ORDER BY updated DESC LIMIT 100',(account,start,end+1)).fetchall()
            active=conn.execute("SELECT COUNT(*) FROM task_executions WHERE account=? AND status IN ('running','queued')",(account,)).fetchone()[0]
        cards=[];chosen=set()
        for job in jobs:
            result=json.loads(job['result']);config=json.loads(job['config'])
            eligible={g['username'] for g in result.get('groups',[]) if g.get('processed',0)>0 and g['username'] not in chosen}
            for field,kind in [('highlights','highlight'),('knowledge','knowledge')]:
                cards.extend(self.dashboard_item(job,card,kind,config,result) for card in result.get(field,[]) if card.get('group_username') in eligible)
            chosen.update(eligible)
        items=tasks+cards
        for item in items:
            if reads.get(item['id'])==item['revision']:item['unread']=False
        items.sort(key=lambda i:i['created'],reverse=True)
        return {'items':items,'active_tasks':active,'start_time':start,'end_time':end,
                'counts':{'reports':len(tasks),'highlights':sum(i['kind']=='highlight' for i in cards),'knowledge':sum(i['kind']=='knowledge' for i in cards),'unread':sum(i['unread'] for i in items)},
                'limited':len(jobs)==100 or len(tasks)==100,'updated':now}

    def mark_read(self,account,key,expected):
        if not isinstance(key,str) or len(key)>250 or not isinstance(expected,str) or not re.fullmatch(r'[a-f0-9]{64}',expected):raise ValueError('简报标识无效')
        with self.parent.repository.connection() as conn:
            if key.startswith('task:'):
                rows=self.task_rows(conn,account,'AND e.id=?',(key[5:],))
                if not rows:raise ValueError('报告不存在或不属于当前账号')
                item=self.task_item(rows[0])
            elif key.startswith('dashboard:'):
                parts=key.split(':')
                if len(parts)!=3:raise ValueError('简报标识无效')
                job=conn.execute('SELECT * FROM dashboard_jobs WHERE account=? AND id=?',(account,parts[1])).fetchone()
                if not job:raise ValueError('看板结果不存在或不属于当前账号')
                result=json.loads(job['result']);item=None
                for field,kind in [('highlights','highlight'),('knowledge','knowledge')]:
                    card=next((c for c in result.get(field,[]) if c['id']==parts[2]),None)
                    if card:item=self.dashboard_item(job,card,kind);break
                if item is None:raise ValueError('该简报条目不存在')
            else:raise ValueError('简报标识无效')
            if item['revision']!=expected:raise ValueError('内容已更新，请刷新后再查看')
            conn.execute('INSERT OR REPLACE INTO briefing_reads VALUES(?,?,?,?)',(account,key,expected,time.time()))
            if item['kind']=='task':conn.execute('UPDATE task_executions SET unread=0 WHERE id=? AND account=?',(item['execution_id'],account))
        return {'read':True}
