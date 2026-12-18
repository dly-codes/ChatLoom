// 来源：已验证工作区 desktop/tasks_renderer.js；ChatLoom迁移修改：通信与数据端口，功能契约保留。
// 自动任务的账号隔离、配置和持久化报告界面。
const taskState = {account:null,items:[],executions:[],editing:null,selected:new Set(),reportId:null,reportVersion:0,epoch:0};
const taskStatus = value => { $('task-status').textContent = value; };
const taskLabels = {queued:'排队中',running:'执行中',completed:'已完成',failed:'失败',cancelled:'已停止',interrupted:'已中断',skipped:'已跳过',partial:'未完成',incomplete:'未完成'};
async function taskCall(method,params={}) { return window.wechat.tasks.call(method,{account:taskState.account,...params}); }
function taskButton(label,action) { const b=el('button','',label);b.onclick=()=>Promise.resolve().then(action).catch(e=>taskStatus(e.message));return b; }
async function reloadTasks() {
  const account=taskState.account,epoch=taskState.epoch;if(!account)return;
  const data=await taskCall('list');if(epoch!==taskState.epoch)return;
  window.backgroundTaskBusy=data.background_busy;
  dashboardControls();
  taskState.items=data.tasks;taskState.executions=data.executions;
  $('nav-tasks').textContent=`任务${data.executions.some(r=>r.unread && !['running','queued'].includes(r.status))?' ·':''}`;
  const list=$('task-list');list.replaceChildren();
  for(const item of data.tasks){
    const card=el('article','task-card');card.append(el('h3','',`${item.definition.mode==='topic'?'话题追踪 · ':''}${item.definition.name}`),el('p','',`${item.definition.mode==='topic'?`关注：${item.definition.topic}\n`:''}${item.enabled?'运行中':'已暂停'} · ${item.schedule_label}\n下次：${item.enabled?dashboardDate(item.next_run):'—'} · ${item.definition.usernames.length} 个会话\n${item.pause_reason||item.last_execution?.error||''}`));
    const buttons=el('div','task-actions');buttons.append(taskButton('立即执行',()=>taskCall('run',{task_id:item.id}).then(reloadTasks)),taskButton(item.enabled?'暂停':'恢复',()=>taskCall('enable',{task_id:item.id,enabled:!item.enabled}).then(reloadTasks)),taskButton('编辑',()=>openTaskEditor(item)),taskButton('删除',async()=>{if(confirm('删除此任务？已生成的报告会保留。')){await taskCall('delete',{task_id:item.id});await reloadTasks();}}));card.append(buttons);list.append(card);
  }
  if(!data.tasks.length)list.append(el('p','','暂无任务，创建一个群聊简报试试。'));
  const history=$('task-history');history.replaceChildren();
  for(const run of data.executions){const card=el('article','task-card');card.append(el('strong','',run.snapshot.task_name),el('p','',`${taskLabels[run.status]||run.status} · ${dashboardDate(run.due)}\n${run.error||run.snapshot.reason}`));if(run.progress)card.append(taskProgress(run.progress,true));card.append(taskButton('查看报告',()=>openTaskReport(run.id)));if(run.progress&&['failed','cancelled','interrupted','incomplete','partial','skipped'].includes(run.status))card.append(taskButton('继续分析',()=>resumeTaskExecution(run.id)));if(['queued','running'].includes(run.status))card.append(taskButton('停止',()=>taskCall('stop',{execution_id:run.id}).then(reloadTasks)));history.append(card);}
  taskStatus(data.active_execution?'自动任务执行中；普通问答和看板会等待其完成。':'任务按计划执行，报告保存在本机。');
}
function drawTaskSessions(){
  const query=$('task-search').value.toLowerCase(),list=$('task-sessions');list.replaceChildren();
  const choices=[...sessions];for(const username of taskState.selected)if(!choices.some(s=>s.username===username))choices.push({username,name:username});
  for(const s of choices.filter(s=>`${getSessionName(s.username)} ${s.username}`.toLowerCase().includes(query))){const label=el('label'),input=el('input');input.type='checkbox';input.checked=taskState.selected.has(s.username);input.onchange=()=>input.checked?taskState.selected.add(s.username):taskState.selected.delete(s.username);label.append(input,el('span','',getSessionName(s.username)||s.username));list.append(label);}
}
function taskScheduleFields(){const kind=$('task-kind').value;$('task-clock-label').hidden=!['daily','weekly'].includes(kind);$('task-weekdays').hidden=kind!=='weekly';$('task-interval-label').hidden=kind!=='interval';$('task-once-label').hidden=kind!=='once';}
function openTaskEditor(item=null){
  if(!taskState.account)throw new Error('请先连接微信账号');
  taskState.editing=item?.id||null;$('task-form').reset();$('task-form-error').textContent='';$('task-search').value='';
  const d=item?.definition;taskState.selected=new Set(d?.usernames||aiSelectedSessions);
  $('task-dialog-title').textContent=item?'编辑自动任务':'新建自动任务';
  $('task-mode').value=d?.mode||'analysis';$('task-topic').value=d?.topic||'';taskModeFields();
  if(d){for(const [id,key] of [['name','name'],['prompt','prompt'],['window','window'],['tokens','token_limit'],['requests','request_limit'],['monthly','monthly_token_limit']])$(`task-${id}`).value=d[key];$('task-kind').value=d.schedule.kind;$('task-clock').value=d.schedule.time;$('task-interval').value=d.schedule.interval_minutes;$('task-zone').value=d.schedule.utc_offset_minutes;
    if(d.schedule.run_at)$('task-once').value=new Date((d.schedule.run_at+d.schedule.utc_offset_minutes*60)*1000).toISOString().slice(0,16);
  }else $('task-zone').value=-new Date().getTimezoneOffset();
  $('task-weekdays').replaceChildren(el('legend','','每周执行日'));for(let day=0;day<7;day++){const l=el('label'),i=el('input');i.type='checkbox';i.value=day;i.checked=(d?.schedule.weekdays||[4]).includes(day);l.append(i,el('span','','一二三四五六日'[day]));$('task-weekdays').append(l);}
  drawTaskSessions();taskScheduleFields();$('task-dialog').showModal();
}
async function openTaskReport(id){
  const epoch=taskState.epoch,version=++taskState.reportVersion,data=await taskCall('report',{execution_id:id});if(epoch!==taskState.epoch||version!==taskState.reportVersion)return;taskState.reportId=id;
  const target=$('task-report');target.replaceChildren(el('h2','',data.execution.snapshot.task_name),el('p','',`${taskLabels[data.execution.status]||data.execution.status} · ${dashboardDate(data.execution.snapshot.start_time)} 至 ${dashboardDate(data.execution.snapshot.end_time)}`));
  if(data.progress)target.append(taskProgress(data.progress));
  if(data.progress&&['failed','cancelled','interrupted','incomplete','partial','skipped'].includes(data.execution.status))target.append(taskButton('继续分析未完成部分',()=>resumeTaskExecution(id)));
  const report=data.report;if(!report){target.append(el('p','',data.execution.error||'尚未生成报告，请等待执行。'));return;}
  const body=el('div','ai-answer'),state=el('p','',report.error||''),monitorTitle=el('div','ai-monitor-title'),monitorBody=el('div','ai-monitor-body'),monitor=el('section','ai-monitor');monitor.hidden=true;monitor.append(monitorTitle,monitorBody);const output={body,state,monitorTitle,monitorBody,calls:[],usage:null};
  renderAnswer(output,report.answer||'尚无回答',report.citations||[]);renderMonitoring(output,report.model_calls||[],report.usage);
  target.append(body,state,taskButton('收藏报告',()=>openKnowledgeEditor({kind:'task',execution_id:id})),taskButton('复制报告',()=>window.wechat.ai.copy(report.answer||'')),taskButton('查看监控',()=>{monitor.hidden=!monitor.hidden;}),monitor);
}
$('nav-tasks').onclick=()=>{showWorkspace('tasks');reloadTasks().catch(e=>taskStatus(e.message));};
$('task-create').onclick=()=>{try{openTaskEditor();}catch(e){taskStatus(e.message);}};
$('task-close').onclick=()=>$('task-dialog').close();$('task-search').oninput=drawTaskSessions;$('task-kind').onchange=taskScheduleFields;
$('task-template').onchange=()=>{const templates={summary:['群聊重点简报','请按群分别整理主要话题、关键结论、分歧和待办，附原文引用。'],knowledge:['知识线索挖掘','请按群整理值得深入阅读的知识、工具、教程和经验，说明适用场景并附原文引用。'],followup:['待办与风险追踪','请按群提取承诺、待办、时间节点和风险；区分明确事实与推测，附原文引用。']};if($('task-template').value&&$('task-template').value!=='topic'){$('task-mode').value='analysis';$('task-topic').value='';taskModeFields();}if($('task-template').value==='topic'){templates.topic=['持续话题追踪','整理本期与该话题相关的新增信息、观点变化、未解决问题，保留必要背景并引用原文。'];$('task-mode').value='topic';$('task-window').value='since_success';taskModeFields();}const t=templates[$('task-template').value];if(t){$('task-name').value=t[0];$('task-prompt').value=t[1];}};
$('task-form').onsubmit=async event=>{event.preventDefault();const account=taskState.account;try{
  const offset=+$('task-zone').value,kind=$('task-kind').value;
  const schedule={kind,time:$('task-clock').value,weekdays:[...$('task-weekdays').querySelectorAll('input:checked')].map(i=>+i.value),interval_minutes:+$('task-interval').value,utc_offset_minutes:offset};
  if(kind==='once'){const local=$('task-once').value;if(!local)throw new Error('请选择执行日期和时间');schedule.run_at=Math.floor(Date.parse(`${local}Z`)/1000)-offset*60;}
  const definition={mode:$('task-mode').value,topic:$('task-topic').value,name:$('task-name').value,prompt:$('task-prompt').value,usernames:[...taskState.selected],schedule,window:$('task-window').value,token_limit:+$('task-tokens').value,request_limit:+$('task-requests').value,monthly_token_limit:+$('task-monthly').value};
  await taskCall(taskState.editing?'update':'create',{task_id:taskState.editing,definition});if(account!==taskState.account)return;$('task-dialog').close();await reloadTasks();
}catch(e){$('task-form-error').textContent=e.message;}};
window.addEventListener('wechat-connecting',()=>{taskState.epoch++;taskState.account=null;taskState.reportId=null;$('task-dialog').close();$('task-list').replaceChildren();$('task-history').replaceChildren();$('task-report').replaceChildren();});
window.addEventListener('wechat-connected',event=>{taskState.account=event.detail.account;reloadTasks().catch(e=>taskStatus(e.message));});
window.wechat.ai.onEvent(event=>{if(event.event==='task_action'&&event.task){taskStatus(`AI 已更新任务：${event.task.definition.name}`);}if(event.event==='task_changed'&&event.account===taskState.account){reloadTasks().then(()=>{if(taskState.reportId===event.execution_id)return openTaskReport(event.execution_id);}).catch(e=>taskStatus(e.message));}});
setInterval(()=>{if(taskState.account&&dashboardState.page==='tasks')reloadTasks().catch(e=>taskStatus(e.message));},30000);
if(connectedAccount){taskState.account=connectedAccount.account||connectedAccount;reloadTasks().catch(e=>taskStatus(e.message));}

// 进度与预算分开展示，覆盖率只统计已完成的消息分析段。
function taskProgress(progress,compact=false){
  const box=el('section','task-progress'),done=progress.done||0,total=progress.total||0;
  const label=progress.snapshot_ready?`${progress.stage} · ${done}/${total} 段（含汇总）`:`${progress.stage} · 正在固定消息快照`;
  box.append(el('strong','',label));
  const bar=el('progress');bar.max=Math.max(1,total);bar.value=done;bar.setAttribute('aria-label','分析分段完成进度');box.append(bar);
  const usage=progress.attempt_usage||{},limits=progress.limits||{};
  box.append(el('p','',`第 ${progress.attempt||1} 轮 · 本轮模型请求 ${usage.requests||0}/${limits.requests||0} · Token ${(usage.input_tokens||0)+(usage.output_tokens||0)}/${limits.tokens||0}`));
  if(!compact){
    if(progress.topic){box.append(el('p','',`追踪话题：${progress.topic} · ${progress.baseline_until?`对比基线截至 ${dashboardDate(progress.baseline_until)}`:'首期基线，尚无上一期成功结果'}`));if(progress.baseline_execution_id)box.append(taskButton('查看上一期',()=>openTaskReport(progress.baseline_execution_id)));}
    box.append(el('p','',`全部轮次累计 ${progress.usage?.requests||0} 次请求 / ${(progress.usage?.input_tokens||0)+(progress.usage?.output_tokens||0)} Token · 复用 ${progress.cached_chunks||0} 段${progress.usage_incomplete?'（用量统计不完整）':''}`));
    const groups=el('div','task-coverage');for(const group of progress.groups||[]){groups.append(el('p','',`${group.name}：已分析 ${group.processed}/${group.message_count} 条 · ${group.processed_chunks}/${group.chunks} 段${group.media_count?` · ${group.media_count} 条媒体仅分析占位信息`:''}`));}box.append(groups);
    box.append(el('p','task-budget-note','每轮预算独立，续跑会产生新费用；已完成分段不会再次请求模型。下一段会预留输入与输出预算，服务端用量可能有差异。'));
  }
  if(progress.reason)box.append(el('p','task-progress-reason',progress.reason));
  return box;
}
async function resumeTaskExecution(id){
  if(!confirm('继续分析原时间快照？已完成分段会保留，本轮使用当前任务配置的请求和 Token 预算，可能产生新的模型费用。'))return;
  await taskCall('resume',{execution_id:id});await reloadTasks();if(taskState.reportId===id)await openTaskReport(id);
}

function taskModeFields(){const tracking=$('task-mode').value==='topic';$('task-topic-label').hidden=!tracking;$('task-topic').required=tracking;}
$('task-mode').onchange=taskModeFields;
$('topic-create').onclick=()=>{try{openTaskEditor();$('task-template').value='topic';$('task-template').onchange();$('task-topic').focus();}catch(e){taskStatus(e.message);}};
