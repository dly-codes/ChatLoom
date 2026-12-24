// 使用安装版资源、隔离业务目录及仅系统PATH验证；不读个人微信，不调用付费模型。
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net');
const {spawn,spawnSync}=require('node:child_process');
const WebSocket=require('../apps/desktop/node_modules/ws');
const executable=path.resolve(process.argv[2]||'release/windows/win-unpacked/ChatLoom.exe');
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));

async function main(){
 if(!fs.existsSync(executable))throw Error('请先构建安装版目录');
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'chatloom-packaged-check-'));
 const server=net.createServer();await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const port=server.address().port;await new Promise(resolve=>server.close(resolve));
 const env={...process.env,CHATLOOM_SMOKE:'1',CHATLOOM_SMOKE_USER_DATA:path.join(root,'ui'),CHATLOOM_DATA_DIR:path.join(root,'data'),CHATLOOM_PYTHON:'missing-python.exe',PYTHONHOME:'missing-home',PYTHONPATH:'missing-path',PATH:[path.join(process.env.SystemRoot,'System32'),process.env.SystemRoot].join(';')};
 delete env.ELECTRON_RUN_AS_NODE;
 const child=spawn(executable,['--demo',`--remote-debugging-port=${port}`,'--remote-debugging-address=127.0.0.1'],{cwd:root,env,windowsHide:true,stdio:['ignore','pipe','pipe']});
 let socket;let spawnError;let log='';child.on('error',error=>{spawnError=error;});
 child.stdout.on('data',data=>{log+=data;});child.stderr.on('data',data=>{log+=data;});
 try{
  let target;const deadline=Date.now()+90000;
  while(Date.now()<deadline){
   if(spawnError)throw spawnError;
   if(child.exitCode!==null)throw Error('安装版提前退出：'+log.slice(-2000));
   try{const rows=await fetch(`http://127.0.0.1:${port}/json/list`,{signal:AbortSignal.timeout(2000)}).then(r=>r.json());target=rows.find(row=>row.type==='page'&&row.url.includes('index.html'));if(target)break;}catch{}
   await wait(300);
  }
  if(!target)throw Error('未发现安装版工作台：'+log.slice(-2000));
  socket=new WebSocket(target.webSocketDebuggerUrl);await new Promise((resolve,reject)=>{socket.once('open',resolve);socket.once('error',reject);});
  let id=0;const pending=new Map(),contexts=new Map();
  socket.on('message',raw=>{const message=JSON.parse(raw);if(message.id){const item=pending.get(message.id);if(item){pending.delete(message.id);message.error?item.reject(Error(message.error.message)):item.resolve(message.result);}}else if(message.method==='Runtime.executionContextCreated'){const context=message.params.context;if(context.auxData?.isDefault)contexts.set(context.auxData.frameId,context.id);}});
  const send=(method,params={})=>new Promise((resolve,reject)=>{const next=++id;pending.set(next,{resolve,reject});socket.send(JSON.stringify({id:next,method,params}));});
  await send('Runtime.enable');await send('Page.enable');
  let contextId;
  while(Date.now()<deadline){
   const tree=await send('Page.getFrameTree');const children=tree.frameTree.childFrames||[];
   const frame=children.find(item=>item.frame.url.includes('/workspace/index.html'))?.frame;
   contextId=frame&&contexts.get(frame.id);if(contextId)break;await wait(200);
  }
  if(!contextId)throw Error('安装版工作台子页面未就绪');
  async function evaluate(expression){const response=await send('Runtime.evaluate',{expression,contextId,awaitPromise:true,returnByValue:true});if(response.exceptionDetails)throw Error(response.exceptionDetails.text);return response.result.value;}
  let connected=false;
  while(Date.now()<deadline){connected=await evaluate("typeof connected!=='undefined'&&connected&&sessions.length===3&&document.querySelectorAll('.session').length===3");if(connected)break;await wait(200);}
  if(!connected)throw Error('安装版未完成演示账号连接：'+log.slice(-2000));
  const result=await evaluate(`(async()=>{
   const settings=await window.wechat.ai.settings();if(settings.skills['conversation-summary']!=='会话总结')throw Error('Skills missing');
   const page=await window.wechat.messages(sessions[0].username,0);if(page.messages.length!==36)throw Error('Demo messages missing');
   for(const id of ['nav-dashboard','nav-tasks','nav-knowledge','ai-composer'])if(!document.getElementById(id))throw Error('Feature missing '+id);
   return {demo_messages:page.messages.length,skills:Object.keys(settings.skills).length};
  })()`);
  if(!fs.existsSync(path.join(root,'data','assistant','ai.sqlite3')))throw Error('业务数据库未写入隔离用户目录');
  if(fs.existsSync(path.join(path.dirname(executable),'assistant')))throw Error('业务数据写入安装目录');
  console.log('PASS: packaged Electron + bundled backend with system-only PATH, demo reading, skills and isolated user data; no model request');
  console.log(JSON.stringify(result));
 }finally{
  socket?.close();
  // PID来自本脚本创建的测试进程，只清理该进程树。
  if(child.pid&&child.exitCode===null)spawnSync(path.join(process.env.SystemRoot,'System32','taskkill.exe'),['/PID',String(child.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'});
 }
}
const timeout=setTimeout(()=>{console.error('Packaged smoke timeout');process.exit(1);},120000);
main().then(()=>{clearTimeout(timeout);}).catch(error=>{clearTimeout(timeout);console.error(error.message);process.exitCode=1;});
