"""本机业务接口，直接读取端口与AI业务持久化分离。"""
import argparse,asyncio,json,os,secrets,socket,threading,contextlib,sys,sqlite3
from pathlib import Path
from contextlib import asynccontextmanager
from collections import deque
from decimal import Decimal
from fastapi import FastAPI,WebSocket,WebSocketDisconnect,HTTPException
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel,Field
from chatloom.application.chat_reader import configure
from chatloom.application.conversations import ConversationService
from chatloom.ai.service import AIService
from chatloom.ai.repository import Repository
from chatloom.resources import resource_root
READ_METHODS={'accounts','startup','connect','sessions','messages','media','message_reference','dashboard_groups','dashboard_stats'}
AI_METHODS={'test_connection','settings','balance','save_settings','conversations','conversation','rename_conversation','ask','resume','cancel','dashboard_follow','dashboard_follows','dashboard_state','dashboard_job','dashboard_generate','tasks_list','tasks_create','tasks_update','tasks_enable','tasks_delete','tasks_run','tasks_stop','tasks_report','tasks_resume','briefing_state','briefing_read','knowledge_source','knowledge_list','knowledge_get','knowledge_save','knowledge_delete'}
class Command(BaseModel):
 method:str=Field(max_length=100)
 params:dict=Field(default_factory=dict)

def create_app(data_dir,token,demo=False):
 root=Path(data_dir);root.mkdir(parents=True,exist_ok=True);configure(root,demo)
 events=deque(maxlen=3000);event_lock=threading.RLock();counter=0;read_lock=threading.RLock()
 def emit(event):
  nonlocal counter
  with event_lock:
   counter+=1;events.append({'event_id':counter,'event_type':'assistant.event','payload':json.loads(json.dumps(event,default=str))})
 reader=ConversationService();assistant=AIService(emit,repository=Repository(root/'assistant'))
 @asynccontextmanager
 async def lifespan(app):
  assistant.tasks.start()
  yield
  await assistant.close()
 app=FastAPI(title='ChatLoom API',version='0.2.0',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
 app.state.reader=reader;app.state.assistant=assistant
 @app.middleware('http')
 async def authenticate(request,call_next):
  if not secrets.compare_digest(request.headers.get('authorization',''),'Bearer '+token):return JSONResponse({'detail':'未授权'},status_code=401)
  return await call_next(request)
 @app.exception_handler(ValueError)
 async def invalid(request,exc):return JSONResponse({'detail':str(exc)},status_code=400)
 @app.exception_handler(KeyError)
 async def missing(request,exc):return JSONResponse({'detail':str(exc)},status_code=404)
 @app.exception_handler(RuntimeError)
 async def source_unavailable(request,exc):return JSONResponse({'detail':str(exc)},status_code=400)
 @app.exception_handler(sqlite3.OperationalError)
 async def database_error(request,exc):
  busy='locked' in str(exc).lower() or 'busy' in str(exc).lower()
  return JSONResponse({'detail':'数据源或业务数据库正在使用，请稍后重试。' if busy else '本地数据库读取失败，请检查账号与客户端版本。'},status_code=503 if busy else 500)
 @app.get('/health')
 def health():return {'name':'ChatLoom','version':'0.2.0','demo':demo,'reading_mode':'direct','features':['chats','media','assistant','dashboard','briefing','tasks','topics','knowledge','usage','balance']}
 @app.post('/read')
 async def read(command:Command):
  if command.method not in READ_METHODS:raise HTTPException(400,'不支持的读取操作')
  def invoke():
   with read_lock,contextlib.redirect_stdout(sys.stderr):return reader.dispatch(command.method,command.params)
  result=await asyncio.to_thread(invoke)
  return JSONResponse(jsonable_encoder(result,custom_encoder={Decimal:str}))
 @app.post('/ai')
 async def ai(command:Command):
  if command.method not in AI_METHODS:raise HTTPException(400,'不支持的AI操作')
  result=await assistant.dispatch(command.method,command.params)
  return JSONResponse(jsonable_encoder(result,custom_encoder={Decimal:str}))
 @app.post('/accounts/{account_id}/sync')
 def retired(account_id:str):raise HTTPException(410,'消息导入已停用，请直接连接读取')
 @app.get('/licenses')
 def licenses():
  root=resource_root()
  return {'project':(root/'LICENSE').read_text(encoding='utf-8-sig'),'third_party':(root/'THIRD_PARTY_NOTICES.md').read_text(encoding='utf-8')}
 @app.websocket('/events')
 async def stream(ws:WebSocket):
  if not secrets.compare_digest(ws.headers.get('authorization',''),'Bearer '+token):await ws.close(code=1008);return
  await ws.accept()
  try:
   hello=await asyncio.wait_for(ws.receive_json(),5);after=max(0,int(hello.get('after',0)))
   while True:
    with event_lock:batch=[event for event in events if event['event_id']>after]
    for event in batch:await ws.send_json(event);after=event['event_id']
    if not batch:await ws.send_json({'event_type':'heartbeat','event_id':after,'payload':{}})
    await asyncio.sleep(.15 if batch else 1)
  except (WebSocketDisconnect,asyncio.CancelledError,ValueError,asyncio.TimeoutError):pass
 return app

def main():
 import uvicorn
 parser=argparse.ArgumentParser();parser.add_argument('--data-dir');parser.add_argument('--demo',action='store_true');args=parser.parse_args()
 token=os.environ.get('CHATLOOM_SESSION_TOKEN')
 if not token or len(token)<32:raise SystemExit('缺少本地会话凭据')
 data=args.data_dir or str(Path(os.environ.get('LOCALAPPDATA',Path.home()))/'ChatLoom');os.environ['CHATLOOM_DATA_DIR']=data
 app=create_app(data,token,args.demo);sock=socket.socket();sock.bind(('127.0.0.1',0));sock.listen(128)
 print(json.dumps({'event':'ready','port':sock.getsockname()[1]}),flush=True)
 uvicorn.Server(uvicorn.Config(app,log_level='warning',access_log=False)).run(sockets=[sock])
if __name__=='__main__':main()
