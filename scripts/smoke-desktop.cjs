// 完整工作台真实Electron与本地后端验证，不调用模型，不读取个人账号。
const {app,dialog}=require('electron');const fs=require('node:fs');const os=require('node:os');const path=require('node:path');
process.env.CHATLOOM_SMOKE='1';const data=fs.mkdtempSync(path.join(os.tmpdir(),'chatloom-direct-data-'));process.env.CHATLOOM_DATA_DIR=data;
app.setPath('userData',fs.mkdtempSync(path.join(os.tmpdir(),'chatloom-direct-ui-')));process.argv.push('--demo');let done=false;
function finish(code){if(done)return;done=true;app.once('will-quit',()=>app.exit(code));app.quit();}
dialog.showErrorBox=(title,message)=>{console.error(title+': '+message);finish(1);};setTimeout(()=>{if(!done){console.error('Workspace smoke timeout');finish(1);}},90000).unref();
app.on('browser-window-created',(_event,win)=>{win.webContents.once('did-finish-load',async()=>{try{
 const end=Date.now()+20000;let frame;
 while(Date.now()<end){frame=win.webContents.mainFrame.frames.find(f=>f.url.includes('/workspace/index.html'));if(frame)break;await new Promise(r=>setTimeout(r,100));}
 if(!frame)throw Error('Workspace frame not created');const evaluate=code=>frame.executeJavaScript(code);
win.webContents.on('console-message',(_event,details)=>{if(details.level==='error')console.error(details.message);});
 async function wait(code){const until=Date.now()+30000;while(Date.now()<until){try{if(await evaluate(code))return;}catch{}await new Promise(r=>setTimeout(r,100));}throw Error('Timed out: '+code);}
 await wait("typeof connected!=='undefined'&&connected&&sessions.length===3&&typeof reloadTasks==='function'&&typeof reloadKnowledge==='function'");
 await evaluate("$('nav-chats').click();document.querySelector('.session').click()");await wait("document.querySelectorAll('.message').length===36");
 console.log(await evaluate(`(async()=>{for(const id of ['nav-home','nav-chats','nav-dashboard','nav-tasks','nav-knowledge','ai-history','ai-scope-details','topic-create'])if(!$(id))throw Error('Missing feature '+id);const rows=await window.wechat.messages(sessions[0].username,0);const row=rows.messages[0];await openCitation({account:connectedAccount,username:sessions[0].username,shard:row.shard,local_id:row.local_id});if(!document.querySelector('.citation-target'))throw Error('Context anchor missing');$('nav-tasks').click();await reloadTasks();$('topic-create').click();if($('task-mode').value!=='topic')throw Error('Topic mode missing');$('task-topic').value='本地模型';taskState.selected.add(sessions[0].username);await $('task-form').onsubmit({preventDefault(){}});if($('task-dialog').open)throw Error($('task-form-error').textContent);await openKnowledgeEditor({kind:'message',username:sessions[0].username,shard:row.shard,local_id:row.local_id});$('knowledge-edit-note').value='演示收藏备注';await $('knowledge-edit-form').onsubmit({preventDefault(){}});if($('knowledge-edit-dialog').open)throw Error($('knowledge-edit-error').textContent);showWorkspace('knowledge');await reloadKnowledge();if(!$('knowledge-list').textContent)throw Error('Collection missing');showWorkspace('home');await reloadHome();showWorkspace('chats');return 'PASS: direct reading, context, full feature navigation, topic creation, collection and home; no paid model request';})()`));
 console.log(await evaluate(`(async()=>{
  const original=window.wechat.ai.resume;let received=null;
  try{
   $('ai-all').checked=false;setAISelection([sessions[0].username]);
   const output=appendTurn('人工测试：继续分析','','未完成');output.runId='fixture-resume';output.resume.hidden=false;
   if(output.resume.textContent!=='继续分析'||output.resume.hidden)throw Error('Resume button missing');
   window.wechat.ai.resume=async params=>{received=params;return {conversation_id:'fixture-ui',run_id:'fixture-resume',limits:{tokens:280000},added_tokens:120000};};
   await resumeAnalysis(output);
   if(!received||received.run_id!=='fixture-resume'||received.account!==connectedAccount)throw Error('Resume routing failed');
   if(aiState.rid!=='fixture-resume'||!aiState.busy||!output.resume.hidden)throw Error('Resume state failed');
   receiveEvent({event:'analysis_progress',run_id:'fixture-resume',answer:'人工分段证据',citations:[],usage:{requests:3,input_tokens:1000,output_tokens:100},limits:{tokens:280000},coverage:{mode:'segmented',stage:'分层汇总',done:2,total:4,snapshot_messages:620,selected_chats:1,queried_chats:1,read_messages:200,active_requests:8,dispatch_mode:'budget_and_dependencies'}});
   if(!output.coverage.textContent.includes('2/4')||output.state.textContent!=='分层汇总')throw Error('Segment progress missing');
   if(!output.coverage.textContent.includes('并行 8')||!output.coverage.textContent.includes('按预算调度')||$('ai-summary-concurrency'))throw Error('Budget-only concurrency display missing');
   if(output.answer||output.body.textContent)throw Error('Intermediate segment result must remain hidden');
   receiveEvent({event:'run_incomplete',run_id:'fixture-resume',answer:'人工部分结果',citations:[],error:'人工预算触限',can_resume:true});
   if(aiState.busy||output.resume.hidden||output.resume.disabled)throw Error('Resume button not restored after budget limit');
   if(output.answer||output.body.textContent)throw Error('Incomplete report must remain hidden');
   await resumeAnalysis(output);
   receiveEvent({event:'run_completed',run_id:'fixture-resume',answer:'人工完整最终报告',citations:[]});
   if(output.answer!=='人工完整最终报告'||!output.body.textContent.includes('人工完整最终报告'))throw Error('Final report missing');
   await refreshHistory();
   return 'PASS: continuation button, scope routing, busy state and repeated continuation; no model request';
  }finally{window.wechat.ai.resume=original;}
 })()`));
 if(fs.existsSync(path.join(data,'accounts'))||fs.existsSync(path.join(data,'messages.sqlite')))throw Error('Unexpected message mirror');console.log('PASS: no message mirror created');finish(0);
 }catch(error){console.error(error);finish(1);}});});require('../apps/desktop/electron/main.cjs');
