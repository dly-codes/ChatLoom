# 部分实现源自已验证工作区 desktop/account_detection.py；ChatLoom修改：按原进程句柄与密钥校验识别在线账号，增加版本入口，来源详见functional-migration清单。
"""直接读取版本网关，不创建聊天镜像或全文索引。"""
import functools,json,os,tempfile,threading
from pathlib import Path
from .detection import discover,SUPPORTED_BUILDS
from .v4.normalization import normalize_content,message_kind
_root=None;_demo=False;_locks={};_registry_lock=threading.RLock()
def configure(root,demo=False):
 global _root,_demo
 _root=Path(root);_root.mkdir(parents=True,exist_ok=True);_demo=demo

def list_accounts(db_dir=None):
 if _demo:return [{'account':'demo-account','wxid':'demo-person-2','path':'demo','last_activity':0,'version':'demo','running':True,'supported':True}]
 with _registry_lock:
  path=_root/'read_profiles.json'
  try:previous=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
  except (OSError,ValueError):previous={}
  items=[]
  for item in discover():
   a=item['account'];d=item['descriptor'];key=a['id']
   if a['version']=='unknown' and key in previous:a['version']=previous[key]['version']
   entry={'account':key,'native_account':a['native_id'],'display_name':a['display_name'],'wxid':a['native_id'].rsplit('_',1)[0],'path':str(Path(d['data_root'])/a['native_id']),'data_root':d['data_root'],'version':a['version'],'last_activity':0,'running':bool(a.get('online')),'supported':a['version'] in SUPPORTED_BUILDS}
   previous[key]=entry;items.append(entry)
  temp=path.with_suffix('.tmp');temp.write_text(json.dumps(previous,ensure_ascii=False),encoding='utf-8');os.replace(temp,path)
  return items

def detect_running_accounts(accounts,preferred=None):
 if _demo:return [dict(a,running=True) for a in accounts]
 from .v4.vendor_db import WeChatDB as RawDB,PAGE_SZ,_verify_enc_key
 import psutil
 scanner=RawDB.__new__(RawDB);running=set();pids=scanner._find_weixin_pids()
 for pid in pids:
  try:paths=[os.path.normcase(os.path.abspath(f.path)) for f in psutil.Process(pid).open_files()]
  except (psutil.Error,OSError):continue
  for a in accounts:
   root=os.path.normcase(os.path.abspath(str(Path(a['path'])/'db_storage')))+os.sep
   if any(p.startswith(root) for p in paths):running.add(a['account'])
 if pids and (not running or preferred and preferred not in running):
  candidates=scanner._all_key_candidates()
  for a in accounts:
   if a['account'] in running:continue
   for probe in list((Path(a['path'])/'db_storage').glob('**/contact.db'))[:1]:
    try:
     with probe.open('rb') as f:page=f.read(PAGE_SZ)
    except OSError:continue
    if any(_verify_enc_key(key,page) or salt is not None and _verify_enc_key(key,page,salt=salt) for key,salt in candidates):running.add(a['account'])
 return [dict(a,running=a['account'] in running) for a in accounts]

def parse_message_content(content,kind=''):
 from .v4.message_content import parse_message_content as parse
 return parse(content,message_kind(kind) if kind!='' else '')

class WeChatDB:
 def __init__(self,account=None,workdir=None,**kwargs):
  if _demo:
   from chatloom.adapters.demo_reader import DemoReader
   self._reader=DemoReader();self.account=self._reader.account;self._lock=threading.RLock();return
  items=list_accounts();entry=next((a for a in items if a['account']==account),None)
  if entry is None and account is None:
   online=[a for a in detect_running_accounts(items) if a['running']]
   if len(online)==1:entry=online[0]
  if entry is None:raise ValueError('请明确选择一个已发现的微信账号')
  if entry['version'] not in SUPPORTED_BUILDS:raise ValueError('当前微信版本尚未注册适配')
  from .v4.vendor_db import WeChatDB as RawDB
  self.account=entry['account']
  with _registry_lock:self._lock=_locks.setdefault(self.account,threading.RLock())
  cache=workdir or str(Path(tempfile.gettempdir())/'ChatLoom_read_cache'/self.account)
  with self._lock:self._reader=RawDB(account=entry['native_account'],db_dir=entry['data_root'],workdir=cache)
  if self._reader.account!=entry['native_account']:raise ValueError('实际读取账号不匹配')
 def __getattr__(self,name):
  if name not in {'wxid','workdir','get_self_info','get_sessions','get_nickname','get_messages','get_message_window','get_message_stats','get_message_row','search_contact','get_group_members'}:raise AttributeError(name)
  value=getattr(self._reader,name)
  if not callable(value):return value
  @functools.wraps(value)
  def call(*args,**kwargs):
   with self._lock:
    result=value(*args,**kwargs)
    if name=='get_messages':return [self._normalize(r) for r in result]
    if name=='get_message_window' and result:return {**result,'messages':[self._normalize(r) for r in result['messages']]}
    return result
  return call
 def _normalize(self,row):
  kind,_=normalize_content(row.get('content'),row.get('type'))
  return {**row,'type':kind,'source_type':row.get('type')}
 def message_type(self,code):return message_kind(code) if _demo else message_kind(self._reader._msg_type_name(code))
 def list_groups(self):
  with self._lock:
   recent={s['username']:s for s in self._reader.get_sessions(limit=-1) if s['username'].endswith('@chatroom')};names={}
   if not _demo:
    c=self._reader._contact_conn()
    if c is not None:
     try:names={r[0]:r[1] or r[2] or r[0] for r in c.execute("SELECT username,remark,nick_name FROM contact WHERE username LIKE '%@chatroom' AND is_in_chat_room=1")}
     finally:c.close()
   return {'account':self.account,'groups':sorted([{'username':u,'name':names.get(u) or self._reader.get_nickname(u),'last_time':recent.get(u,{}).get('last_time',0),'unread':recent.get(u,{}).get('unread',0),'is_pinned':recent.get(u,{}).get('is_pinned',False)} for u in set(recent)|set(names)],key=lambda g:(g['is_pinned'],g['last_time'] or 0),reverse=True)}
 def media_status(self,user,local_id,shard,start_time=None,end_time=None):
  with self._lock:
   row=self._reader.get_message_row(user,local_id,shard=shard)
   if not row or start_time is not None and row['create_time']<start_time or end_time is not None and row['create_time']>end_time:raise ValueError('消息不存在或不在选定时间内')
   if row['local_type']==3:return MediaDownloader(self).image_status(user,local_id,shard=shard)
   return {'type':self.message_type(row['local_type']),'note':'仅查询本机缓存，不读取媒体内容'}

def MediaDownloader(db,**kwargs):
 if _demo:raise ValueError('演示模式不提供真实媒体')
 from .v4.media import MediaDownloader as Reader
 return Reader(db._reader,**kwargs)
