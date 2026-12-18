"""演示数据驻留内存，不落盘为消息库。"""
from pathlib import Path
import tempfile
from .demo import DemoSource
class DemoReader:
 account='demo-account';wxid='demo-person-2';workdir=str(Path(tempfile.gettempdir())/'ChatLoom_demo_cache')
 def __init__(self):
  s=DemoSource();batch=next(s.batches(s.accounts()[0]['descriptor'],{},30));self.chats=[];self.rows={};self.names={}
  for i,c in enumerate(batch['conversations']):
   u=f'demo-chat-{i}@chatroom' if i<2 else 'filehelper';self.names[u]=c['name'];self.chats.append({'username':u,'is_pinned':c['pinned'],'last_time':c['activity_time'],'sort_timestamp':c['order_value'],'unread':0,'summary':c['summary']})
   self.rows[u]=[{'local_id':m['locator']['local_id'],'shard':'demo','sort_seq':m['sequence'],'type':m['kind'],'content':m['text'],'create_time':m['sent_at'],'sender_username':m['sender_id']} for m in batch['messages'] if m['conversation_id']==c['id']]
   self.names.update({m['sender_id']:m['sender_name'] for m in batch['messages']})
 def get_self_info(self):return {'username':self.wxid,'nick_name':'演示账号'}
 def get_sessions(self,limit=100):return self.chats if limit<0 else self.chats[:limit]
 def get_nickname(self,u):return self.names.get(u,u)
 def get_messages(self,u,limit=20,offset=0,start_time=None,end_time=None):return sorted([r for r in self.rows.get(u,[]) if (start_time is None or r['create_time']>=start_time) and (end_time is None or r['create_time']<=end_time)],key=lambda r:r['sort_seq'],reverse=True)[offset:offset+limit]
 def get_message_window(self,u,local_id,shard,direction='around',limit=50):
  rows=self.get_messages(u,10000);i=next((i for i,r in enumerate(rows) if r['local_id']==local_id and r['shard']==shard),None)
  if i is None:return None
  a=max(0,i-limit//2) if direction=='around' else i+1 if direction=='older' else max(0,i-limit)
  b=min(len(rows),i+limit//2+1) if direction=='around' else min(len(rows),a+limit) if direction=='older' else i
  return {'messages':rows[a:b],'has_older':b<len(rows),'has_newer':a>0}
 def get_message_stats(self,u,start_time=None,end_time=None):
  rows=self.get_messages(u,10000,start_time=start_time,end_time=end_time);return {'count':len(rows),'sort_seq':max([r['sort_seq'] for r in rows]+[0]),'last_time':max([r['create_time'] for r in rows]+[0])}
 def search_contact(self,q):return [{'username':k,'nick_name':v,'remark':''} for k,v in self.names.items() if q in v]
 def get_group_members(self,u):return [{'username':f'demo-person-{i}','nick_name':self.names[f'demo-person-{i}']} for i in range(3)]
 def get_message_row(self,u,local_id,shard=None):return next(({**r,'local_type':1} for r in self.rows.get(u,[]) if r['local_id']==local_id and (shard is None or r['shard']==shard)),None)
