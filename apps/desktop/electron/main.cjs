// 部分实现源自已验证工作区 desktop/main.js；ChatLoom修改：沿用经过验证的IPC、媒体与托盘功能，改接本地API，来源详见functional-migration清单。
// 桌面主进程持有会话凭据，渲染页不能访问密钥、任意文件或子进程。
const {app,BrowserWindow,ipcMain,dialog,Tray,Menu,protocol,shell,clipboard}=require('electron');
const {readApiResponse}=require('./api_response.cjs');
const {backendLaunch}=require('./backend_launch.cjs');
const {spawn}=require('node:child_process');const {randomBytes}=require('node:crypto');const path=require('node:path');const fs=require('node:fs');const readline=require('node:readline');const WebSocket=require('ws');
const {mediaResponse}=require('./media_protocol.cjs');const {randomUUID}=require('node:crypto');const mediaFiles=new Map();
protocol.registerSchemesAsPrivileged([{scheme:'wechat-media',privileges:{standard:true,secure:true,supportFetchAPI:true,stream:true}}]);
const ROOT=path.resolve(__dirname,'../../..');let backend,window,tray,port,stream,closing=false,lastEvent=0,reconnect;
if(process.env.CHATLOOM_SMOKE==='1'&&process.env.CHATLOOM_SMOKE_USER_DATA)app.setPath('userData',process.env.CHATLOOM_SMOKE_USER_DATA);
const token=randomBytes(32).toString('hex');const primary=app.requestSingleInstanceLock();if(!primary)app.quit();
app.setName('ChatLoom');app.on('second-instance',()=>{window?.show();window?.focus();});
function connectEvents(){
 if(closing)return;stream=new WebSocket(`ws://127.0.0.1:${port}/events`,{headers:{Authorization:`Bearer ${token}`}});
 stream.on('open',()=>stream.send(JSON.stringify({after:lastEvent})));
 stream.on('message',raw=>{try{const event=JSON.parse(raw);lastEvent=Math.max(lastEvent,event.event_id||0);if(event.event_type!=='heartbeat'&&window&&!window.isDestroyed()){window.webContents.send('api:event',event);if(event.event_type==='assistant.event')window.webContents.send('wechat:ai-event',event.payload);}}catch{}});
 stream.on('error',()=>{});stream.on('close',()=>{if(!closing)reconnect=setTimeout(connectEvents,1000);});
}
async function startBackend(){
 const launch=backendLaunch({packaged:app.isPackaged,resourcesPath:process.resourcesPath,projectRoot:ROOT,dataDir:process.env.CHATLOOM_DATA_DIR||path.join(process.env.LOCALAPPDATA||app.getPath('userData'),'ChatLoom'),demo:process.argv.includes('--demo')});
 if(!fs.existsSync(launch.command))throw Error(app.isPackaged?'安装文件缺少本地后端，请重新安装ChatLoom（个人数据会保留）':'未找到Python环境，请先运行 scripts/setup.ps1');
 backend=spawn(launch.command,launch.args,{cwd:launch.cwd,windowsHide:true,env:{...launch.env,CHATLOOM_SESSION_TOKEN:token}});
 await new Promise((resolve,reject)=>{let settled=false;const finish=error=>{if(settled)return;settled=true;clearTimeout(timer);error?reject(error):resolve();};const timer=setTimeout(()=>finish(Error('本地服务启动超时')),app.isPackaged?60000:30000);backend.once('error',finish);backend.once('exit',()=>finish(Error('本地服务启动失败')));readline.createInterface({input:backend.stdout}).on('line',line=>{try{const data=JSON.parse(line);if(data.event==='ready'){port=data.port;finish();}}catch{}});backend.stderr.on('data',data=>process.stderr.write(data));});
 backend.on('exit',()=>{if(!closing){window?.webContents.send('api:event',{event_type:'service.failed',payload:{error:'本地服务退出，请重启客户端；已保存数据保留'}});}});
 connectEvents();
}
app.whenReady().then(async()=>{if(!primary)return;try{
 await startBackend();
 function check(event){if(event.senderFrame!==event.sender.mainFrame)throw Error('不允许的请求来源');}
 async function request(url,options={}){const result=await fetch(`http://127.0.0.1:${port}${url}`,{method:options.method||'GET',body:options.body===undefined?undefined:JSON.stringify(options.body),headers:{Authorization:`Bearer ${token}`,'Content-Type':'application/json'},signal:AbortSignal.timeout(180000)});return readApiResponse(result);}
 ipcMain.handle('api:request',(event,url,options={})=>{check(event);if(!['/health','/licenses'].includes(url))throw Error('不允许的接口');return request(url,options);});
 ipcMain.handle('wechat:ai',(event,method,params)=>{check(event);return request('/ai',{method:'POST',body:{method,params}});});
 ipcMain.handle('wechat:read',async(event,method,params)=>{check(event);const result=await request('/read',{method:'POST',body:{method,params}});if(method==='connect'||method==='startup'&&result.connected)mediaFiles.clear();if(method==='media'&&result.available){const key=randomUUID();mediaFiles.set(key,result.path);return {available:true,url:`wechat-media://local/${key}`};}return result;});
 ipcMain.handle('wechat:ai-copy',(event,text)=>{check(event);if(typeof text!=='string'||text.length>2000000)throw Error('复制内容过长');clipboard.writeText(text);return true;});
 ipcMain.handle('wechat:open-external',(event,value)=>{check(event);const url=new URL(value);if(!['http:','https:'].includes(url.protocol))throw Error('仅支持HTTP链接');return shell.openExternal(url.href);});
 protocol.handle('wechat-media',req=>mediaResponse(req,mediaFiles.get(new URL(req.url).pathname.slice(1))));
 window=new BrowserWindow({show:process.env.CHATLOOM_SMOKE!=='1',width:1450,height:900,minWidth:1050,minHeight:680,title:'聊知 · ChatLoom',backgroundColor:'#f5f7f4',webPreferences:{preload:path.join(__dirname,'preload.cjs'),sandbox:true,contextIsolation:true,nodeIntegration:false}});
 window.webContents.setWindowOpenHandler(()=>({action:'deny'}));window.webContents.on('will-navigate',event=>event.preventDefault());window.on('close',event=>{if(!closing){event.preventDefault();window.hide();}});
 const icon=await app.getFileIcon(process.execPath,{size:'small'});tray=new Tray(icon);tray.setToolTip('聊知 ChatLoom');tray.setContextMenu(Menu.buildFromTemplate([{label:'打开聊知',click:()=>window.show()},{label:'彻底退出（停止自动任务）',click:()=>app.quit()}]));tray.on('double-click',()=>window.show());
 await window.loadFile(path.join(__dirname,'../dist/index.html'));
 }catch(error){dialog.showErrorBox('ChatLoom 启动失败',String(error.message));app.quit();}});
app.on('before-quit',()=>{closing=true;clearTimeout(reconnect);stream?.close();backend?.kill();});
app.on('window-all-closed',()=>{if(closing)app.quit();});
