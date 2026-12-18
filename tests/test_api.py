"""直接读取、鉴权及无镜像回归。"""
from fastapi.testclient import TestClient
from chatloom.api.server import create_app

def test_direct_read_has_no_message_mirror(tmp_path,monkeypatch):
 from chatloom.infrastructure.store import Store
 def forbidden(*args,**kwargs):raise AssertionError("运行时禁止消息镜像")
 monkeypatch.setattr(Store,"ingest",forbidden)
 app=create_app(tmp_path,'t'*64,demo=True)
 with TestClient(app) as client:
  assert client.get('/health').status_code==401
  client.headers['Authorization']='Bearer '+'t'*64
  assert client.get('/health').json()['reading_mode']=='direct'
  def read(method,params={}):return client.post('/read',json={'method':method,'params':params})
  startup=read('startup').json();assert startup['connected']
  chats=read('sessions').json();assert len(chats)==3
  page=read('messages',{'username':chats[0]['username']}).json();assert len(page['messages'])==36
  row=page['messages'][0]
  context=read('message_reference',{'account':startup['info']['account'],'username':chats[0]['username'],'shard':row['shard'],'local_id':row['local_id']}).json();assert context['messages']
  assert client.post('/accounts/demo-account/sync',json={}).status_code==410
  assert client.post('/ai',json={'method':'settings','params':{}}).status_code==200
 assert not list(tmp_path.rglob('messages.sqlite'))
 assert not (tmp_path/'accounts').exists()
 assert 'wechat' not in str([p.name for p in tmp_path.iterdir()])

def test_all_product_interfaces_present(tmp_path):
 app=create_app(tmp_path,'t'*64,demo=True)
 with TestClient(app) as client:
  client.headers['Authorization']='Bearer '+'t'*64
  for method,params in [('settings',{}),('conversations',{'account':'demo-account'}),('tasks_list',{'account':'demo-account'}),('briefing_state',{'account':'demo-account'}),('knowledge_list',{'account':'demo-account'}),('dashboard_follows',{'account':'demo-account'})]:
   response=client.post('/ai',json={'method':method,'params':params});assert response.status_code==200,response.text
  assert 'wechatauto-replica' in client.get('/licenses').json()['third_party']

def test_existing_trial_mirror_is_not_read_or_modified(tmp_path):
 old=tmp_path/'accounts'/'previous'/'messages.sqlite';old.parent.mkdir(parents=True);old.write_bytes(b'untouched-existing-data')
 before=old.stat().st_mtime_ns
 app=create_app(tmp_path,'t'*64,demo=True)
 with TestClient(app) as client:
  client.headers['Authorization']='Bearer '+'t'*64
  response=client.post('/read',json={'method':'startup','params':{}})
  assert response.json()['connected']
  assert client.post('/read',json={'method':'sessions','params':{}}).status_code==200
 assert old.read_bytes()==b'untouched-existing-data' and old.stat().st_mtime_ns==before
