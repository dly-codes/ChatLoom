// 来源：已验证工作区 desktop/dashboard_renderer.js；ChatLoom迁移修改：通信与数据端口，功能契约保留。
const dashboardState = { account:null, epoch:0, page:'chats', groups:[], follows:[], draft:new Set(), stats:{}, job:null, busy:false, jobId:null, calls:[], tab:'highlights', collapsedGroups:new Set(), expandedGroups:new Set(), savedAIHidden:false };
const dashboardMessage = text => { $('dashboard-status').textContent = text; };
const dashboardDate = value => value ? new Date(value * 1000).toLocaleString('zh-CN', {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}) : '—';

function showWorkspace(page) {
  const state = dashboardState;
  if (state.page !== page) {
    if (page !== 'chats' && state.page === 'chats') { state.savedAIHidden = $('ai-panel').hidden; $('ai-panel').hidden = true; }
    else if (page === 'chats') $('ai-panel').hidden = state.savedAIHidden;
  }
  state.page = page;
  if($('knowledge-page'))$('knowledge-page').hidden=page!=='knowledge';
  if($('nav-knowledge'))$('nav-knowledge').classList.toggle('active',page==='knowledge');
  if($('home-page')) $('home-page').hidden=page!=='home';
  if($('nav-home')) $('nav-home').classList.toggle('active',page==='home');
  if ($('tasks-page')) $('tasks-page').hidden = page !== 'tasks';
  if ($('nav-tasks')) $('nav-tasks').classList.toggle('active', page === 'tasks');
  $('session-sidebar').hidden = page !== 'chats'; $('chat-main').hidden = page !== 'chats'; $('dashboard-page').hidden = page !== 'dashboard';
  $('nav-chats').classList.toggle('active', page === 'chats'); $('nav-dashboard').classList.toggle('active', page === 'dashboard');
}
function dashboardRange() {
  const mode = $('dashboard-time').value;
  let start = new Date(), end = new Date();
  start.setHours(0,0,0,0); end.setHours(23,59,59,0);
  if (mode === 'yesterday') { start.setDate(start.getDate()-1); end.setDate(end.getDate()-1); }
  else if (mode === '7') start.setDate(start.getDate()-6);
  else if (mode === 'custom') {
    if (!$('dashboard-start').value || !$('dashboard-end').value) throw new Error('请选择看板开始和结束日期');
    start = new Date(`${$('dashboard-start').value}T00:00:00`); end = new Date(`${$('dashboard-end').value}T23:59:59`);
  }
  if (!Number.isFinite(+start) || !Number.isFinite(+end) || start > end || start > new Date()) throw new Error('请选择有效的历史时间范围');
  return { account:dashboardState.account, start_time:Math.floor(+start/1000), end_time:Math.floor(+end/1000) };
}
function dashboardControls() {
  const state = dashboardState;
  $('dashboard-generate').disabled = !state.account || !state.follows.length || state.busy || aiState.busy || !!window.backgroundTaskBusy;
  $('ai-send').disabled = state.busy || aiState.busy || !!window.backgroundTaskBusy || aiState.loadingHistory || !aiState.account;
  $('dashboard-cancel').hidden = !state.busy;
  const pending = state.job && ((state.job.result.groups || []).some(group => group.remaining_chunks > 0 || group.status === 'pending' || group.status === 'failed') || ['failed','cancelled','interrupted'].includes(state.job.status));
  $('dashboard-resume').hidden = !pending || state.busy;
  $('dashboard-resume').disabled = !state.account || state.busy || aiState.busy || !!window.backgroundTaskBusy;
  for (const id of ['dashboard-manage','dashboard-time','dashboard-start','dashboard-end','dashboard-follow-save','follow-current']) $(id).disabled = state.busy;
  $('dashboard-manage').textContent = `管理关注群${state.follows.length ? `（${state.follows.length}）` : ''}`;
  const isGroup = !!selected?.username.endsWith('@chatroom');
  $('follow-current').hidden = !isGroup || !state.account;
  $('follow-current').textContent = state.follows.includes(selected?.username) ? '已关注 · 管理' : '关注到看板';
}
function drawFollowList() {
  const state = dashboardState, query = $('dashboard-follow-search').value.trim().toLowerCase();
  const list = $('dashboard-follow-list'); list.replaceChildren();
  const groups = [...state.groups];
  for (const user of state.follows) if (!groups.some(group => group.username === user)) groups.push({username:user,name:getSessionName(user)});
  for (const group of groups.filter(group => `${group.name} ${group.username}`.toLowerCase().includes(query))) {
    const label = el('label', 'dashboard-follow-item'), checkbox = el('input'); checkbox.type = 'checkbox'; checkbox.checked = state.draft.has(group.username);
    checkbox.onchange = () => { checkbox.checked ? state.draft.add(group.username) : state.draft.delete(group.username); $('dashboard-follow-count').textContent = `已选 ${state.draft.size} / 50 个群`; };
    const info = el('div'); info.append(el('strong','',group.name || group.username),el('span','',group.is_pinned ? '置顶群 · 建议关注' : group.last_time ? `最近活跃 ${dashboardDate(group.last_time)}` : '本地群聊'));
    label.append(checkbox,info); list.append(label);
  }
  if (!list.childNodes.length) list.append(el('p','dashboard-note','没有匹配的群聊'));
  $('dashboard-follow-count').textContent = `已选 ${state.draft.size} / 50 个群`;
}
async function openFollowDialog() {
  if (!dashboardState.account) { dashboardMessage('请先通过左下角「连接」连接微信'); return; }
  if (dashboardState.busy) return;
  dashboardState.draft = new Set(dashboardState.follows); $('dashboard-follow-search').value = '';
  drawFollowList(); $('dashboard-follow-dialog').showModal();
}
async function reloadDashboard() {
  const state = dashboardState;
  if (!state.account) return;
  const epoch = state.epoch, params = dashboardRange(), key = JSON.stringify(params);
  const result = await window.wechat.dashboard.state(params);
  if (epoch !== state.epoch || JSON.stringify(dashboardRange()) !== key) return;
  state.follows = result.follows; state.job = result.job; state.jobId = result.job?.id || null;
  state.busy = result.job?.status === 'running'; state.calls = result.job?.model_calls || [];
  renderDashboard(); await refreshDashboardStats();
}
async function refreshDashboardStats() {
  const state = dashboardState;
  if (!state.account || !state.follows.length) return;
  const epoch = state.epoch, params = dashboardRange(), key = JSON.stringify(params);
  if (!state.busy && state.job && (state.job.config.start_time !== params.start_time || state.job.config.end_time !== params.end_time)) {
    await reloadDashboard(); return;
  }
  const stats = await window.wechat.dashboard.stats({...params,usernames:state.follows});
  if (epoch !== state.epoch || JSON.stringify(dashboardRange()) !== key) return;
  state.stats = stats; renderDashboard();
}
function dashboardFollowup(card) {
  if (aiState.busy || dashboardState.busy) { dashboardMessage('请先等待当前 AI 任务完成'); return; }
  showWorkspace('chats'); $('ai-panel').hidden = false;
  newConversation(); setAISelection([...new Set(card.citations.map(ref => ref.username))]); $('ai-all').checked = false; drawSelection();
  const config = dashboardState.job.config;
  const isoDate = stamp => { const d = new Date(stamp*1000); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; };
  $('ai-time').value = 'custom'; $('ai-custom-time').hidden = false; $('ai-start').value = isoDate(config.start_time); $('ai-end').value = isoDate(config.end_time);
  $('ai-question').value = `请进一步分析「${card.title}」：\n${card.summary}\n请核实原文，解释主要观点、分歧与适用场景。`;
  $('ai-question').focus(); feedback('已带入卡片对应的群与时间，可编辑问题后发送');
}
function dashboardCard(card) {
  const node = el('article','dashboard-card'); node.append(el('span','dashboard-card-category',card.category),el('h3','',card.topic || card.title),el('p','dashboard-card-summary',card.summary));
  for (const [field,label] of [['conclusions','讨论中的结论'],['differences','仍有分歧']]) {
    if (!card[field]?.length) continue;
    const section = el('div',`dashboard-topic-${field}`); section.append(el('strong','',label));
    const list=el('ul'); for(const text of card[field])list.append(el('li','',text)); section.append(list);node.append(section);
  }
  const refs = card.citations || [], sources = [...new Set(refs.map(ref=>ref.session_name))];
  node.append(el('div','dashboard-card-source',`${sources.join('、')} · ${dashboardDate(refs[0]?.create_time)}`));
  const actions = el('div','dashboard-card-actions');
  for (const [index, ref] of refs.entries()) {
    const button = el('button','',refs.length === 1 ? '查看原文' : `原文 ${index+1}`); button.title = `${ref.session_name}：${ref.excerpt}`;
    button.onclick = () => openCitation(ref).catch(error=>dashboardMessage(error.message)); actions.append(button);
  }
  const save=el('button','','收藏');const sourceJob=dashboardState.jobId;save.onclick=()=>openKnowledgeEditor({kind:'dashboard',job_id:sourceJob,card_id:card.id}).catch(error=>dashboardMessage(error.message));actions.append(save);
  const ask = el('button','','继续分析'); ask.onclick = () => dashboardFollowup(card); actions.append(ask);
  if (card.url) { const resource = el('button','','打开资源'); resource.onclick = () => window.wechat.openExternal(card.url).catch(error=>dashboardMessage(error.message)); actions.append(resource); }
  node.append(actions); return node;
}
function drawGroupedDashboard(result) {
  const state=dashboardState, tab=state.tab, category=$('dashboard-category').value;
  $('dashboard-category').hidden=tab!=='knowledge';
  $('dashboard-tab-highlights').setAttribute('aria-selected',String(tab==='highlights'));
  $('dashboard-tab-knowledge').setAttribute('aria-selected',String(tab==='knowledge'));
  const area=$('dashboard-grouped-content');area.replaceChildren();
  const groups=[...(result.groups||[])].sort((a,b)=>Number(state.groups.find(g=>g.username===b.username)?.is_pinned||false)-Number(state.groups.find(g=>g.username===a.username)?.is_pinned||false));
  for(const group of groups){
    // 旧版跨群合并的卡片按各自引用拆回群内展示，不要求付费重新生成。
    const cards=(result[tab]||[]).filter(card=>card.citations?.some(ref=>ref.username===group.username)).map(card=>({...card,citations:card.citations.filter(ref=>ref.username===group.username)})).filter(card=>tab!=='knowledge'||category==='全部'||card.category===category);
    const box=el('section','dashboard-group-section'), heading=el('button','dashboard-group-heading');
    const name=group.name||state.groups.find(g=>g.username===group.username)?.name||group.username;
    const label={pending:'待分析',running:'分析中',completed:'已覆盖',partial:'部分覆盖',failed:'未完成'}[group.status]||group.status;
    heading.append(el('strong','',`${state.collapsedGroups.has(group.username)?'▸':'▾'} ${name}`),el('span','',`${cards.length} ${tab==='highlights'?'个主题':'条线索'} · ${label}`));
    heading.setAttribute('aria-expanded',String(!state.collapsedGroups.has(group.username)));
    heading.onclick=()=>{state.collapsedGroups.has(group.username)?state.collapsedGroups.delete(group.username):state.collapsedGroups.add(group.username);renderDashboard();};
    box.append(heading);
    if(group.pause_reason)box.append(el('div','dashboard-group-pause',group.pause_reason));
    if(!state.collapsedGroups.has(group.username)){
      const content=el('div','dashboard-card-grid');
      const expanded=state.expandedGroups.has(`${tab}:${group.username}`);
      const sorted=[...cards].sort((a,b)=>Math.max(...b.citations.map(ref=>ref.create_time||0))-Math.max(...a.citations.map(ref=>ref.create_time||0)));
      for(const card of expanded?sorted:sorted.slice(0,3))content.append(dashboardCard(card));
      if(!cards.length)content.append(el('div','dashboard-note',group.status==='pending'||group.status==='running'?'该群分析结果待生成…':tab==='knowledge'&&category!=='全部'?'该群暂无此分类线索':'已处理内容中暂无条目，请结合该群覆盖状态查看。'));
      box.append(content);
      if(cards.length>3){const more=el('button','dashboard-more',expanded?'收起部分内容':`展开该群全部 ${cards.length} 项`);more.onclick=()=>{expanded?state.expandedGroups.delete(`${tab}:${group.username}`):state.expandedGroups.add(`${tab}:${group.username}`);renderDashboard();};box.append(more);}
    }
    area.append(box);
  }
}
function renderDashboard() {
  const state = dashboardState; dashboardControls();
  const job = state.job;
  $('dashboard-empty').hidden = !!job; $('dashboard-results').hidden = !job;
  if (!job) {
    $('dashboard-empty').querySelector('h2').textContent = state.follows.length ? `已关注 ${state.follows.length} 个群` : '把值得看的内容留下来';
    $('dashboard-empty').querySelector('p').textContent = state.follows.length ? '这个范围还没有分析结果，点击「更新分析」生成重点简报与知识线索。已有结果会保存在本机，打开页面不会自动调用模型。' : '先选择几个关注群，再生成重点简报与知识线索。关注清单会长期保存，不会默认分析全部群聊。';
    dashboardMessage(state.account ? '本地数据自动刷新 · AI 分析仅由你手动触发' : '连接微信后，选择要关注的群聊'); return;
  }
  const result = job.result, groups = result.groups || [], done = groups.filter(group=>group.status==='completed').length;
  const changed = groups.some(group => { const now=state.stats[group.username],old=group.snapshot_stats; return now && (!old || now.count!==old.count || now.sort_seq!==old.sort_seq); });
  const labels = {running:'正在分析',completed:'分析完成',partial:'部分完成',failed:'分析失败',cancelled:'已停止',interrupted:'上次分析中断'};
  dashboardMessage(`${labels[job.status] || job.status}${result.stage ? ` · ${result.stage}` : ''} · ${done}/${groups.length} 个群完成${changed ? ' · 有新增或变化消息待分析' : ''}${result.error ? ` · ${result.error}` : ''}`);
  $('dashboard-coverage').replaceChildren();
  for (const text of [`关注 ${groups.length} 个群`, `数据快照截至 ${dashboardDate(result.coverage_until)}`, `已处理 ${groups.reduce((sum,g)=>sum+(g.processed||0),0)}/${groups.reduce((sum,g)=>sum+(g.message_count||0),0)} 条`, `分段 ${groups.reduce((sum,g)=>sum+(g.processed_chunks||0),0)}/${groups.reduce((sum,g)=>sum+(g.chunks||0),0)}`, `复用 ${result.cached_chunks||0} 个分段`, `更新于 ${dashboardDate(job.updated)}`, result.limits ? `本轮上限 ${result.limits.requests} 次 / ${result.limits.tokens.toLocaleString()} Token` : '历史任务 · 使用旧预算', result.limits ? `本轮已用 ${result.usage?.requests||0} 次 / ${(result.usage?.input_tokens||0)+(result.usage?.output_tokens||0)} Token` : '用量见监控']) $('dashboard-coverage').append(el('span','',text));
  drawGroupedDashboard(result);
  $('dashboard-groups').replaceChildren();
  for (const group of groups) {
    const row = el('div','dashboard-group-row'), info = el('div');
    const label = {pending:'待分析',running:'分析中',completed:'已覆盖',partial:'部分覆盖',failed:'未完成'}[group.status] || group.status;
    info.append(el('strong','',group.name || state.groups.find(g=>g.username===group.username)?.name || group.username),
      el('p','',`${label} · ${group.processed || 0}/${group.message_count || 0} 条 · ${group.processed_chunks||0}/${group.chunks||0} 段${group.covered_start ? ` · 已处理消息 ${dashboardDate(group.covered_start)} 至 ${dashboardDate(group.covered_end)}` : ''}${group.truncated_messages ? ` · ${group.truncated_messages} 条长文本截取` : ''}${group.capped ? ' · 超出单群处理上限' : ''} · 当前本地 ${state.stats[group.username]?.count ?? '—'} 条`));
    const button=el('button','','查看聊天'); button.onclick=()=>selectSession({username:group.username,display_name:group.name || getSessionName(group.username)}).catch(error=>dashboardMessage(error.message));row.append(info,button);$('dashboard-groups').append(row);
  }
  $('dashboard-monitor').replaceChildren();
  const monitorTitle=el('div'),monitorBody=el('div');$('dashboard-monitor').append(monitorTitle,monitorBody);
  renderMonitoring({monitorTitle,monitorBody,calls:state.calls,usage:result.usage},state.calls,result.usage);
  if (!state.calls.length && !state.busy) monitorBody.replaceChildren(el('div','monitor-note',result.cached_chunks ? '本次复用了已有分段结果，没有新增模型调用。' : '本次未发起模型请求。'));
}
async function initializeDashboard(account) {
  const state=dashboardState;state.account=account;const epoch=++state.epoch;
  try {
    const [catalog, follows] = await Promise.all([window.wechat.dashboard.groups(),window.wechat.dashboard.follows(account)]);
    if(epoch!==state.epoch||catalog.account!==account)return;
    state.groups=catalog.groups;state.follows=follows;await reloadDashboard();dashboardControls();
  } catch(error){if(epoch===state.epoch)dashboardMessage(error.message);}
}
$('nav-chats').onclick=()=>showWorkspace('chats');
$('nav-dashboard').onclick=()=>{showWorkspace('dashboard');if(dashboardState.account)reloadDashboard().catch(error=>dashboardMessage(error.message));};
window.addEventListener('wechat-open-chat',()=>showWorkspace('chats'));
window.addEventListener('wechat-chat-selected',dashboardControls);
window.addEventListener('ai-busy-changed',dashboardControls);
window.addEventListener('wechat-connecting',()=>{
  if(dashboardState.busy&&dashboardState.jobId)window.wechat.ai.cancel(dashboardState.jobId).catch(()=>{});
  Object.assign(dashboardState,{account:null,epoch:dashboardState.epoch+1,groups:[],follows:[],stats:{},job:null,busy:false,jobId:null,calls:[]});
  if($('dashboard-follow-dialog').open)$('dashboard-follow-dialog').close();renderDashboard();
});
window.addEventListener('wechat-connected',event=>initializeDashboard(event.detail.account));
let dashboardStatsTimer;
window.addEventListener('wechat-sessions-updated',()=>{clearTimeout(dashboardStatsTimer);if(dashboardState.account)dashboardStatsTimer=setTimeout(()=>refreshDashboardStats().catch(error=>dashboardMessage(error.message)),700);});
$('dashboard-manage').onclick=openFollowDialog;$('dashboard-choose').onclick=openFollowDialog;
$('dashboard-follow-close').onclick=()=>$('dashboard-follow-dialog').close();
$('dashboard-follow-search').oninput=drawFollowList;
$('dashboard-import-selected').onclick=()=>{for(const user of getAISelection())if(user.endsWith('@chatroom'))dashboardState.draft.add(user);drawFollowList();};
$('dashboard-follow-save').onclick=async()=>{
  const epoch=dashboardState.epoch;$('dashboard-follow-save').disabled=true;
  try{const follows=await window.wechat.dashboard.saveFollows(dashboardState.account,[...dashboardState.draft]);if(epoch!==dashboardState.epoch)return;dashboardState.follows=follows;$('dashboard-follow-dialog').close();await reloadDashboard();}
  catch(error){dashboardMessage(error.message);}finally{dashboardControls();}
};
$('follow-current').onclick=async()=>{
  if(!selected?.username.endsWith('@chatroom'))return;
  if(dashboardState.follows.includes(selected.username)){openFollowDialog();return;}
  const account=dashboardState.account;
  try{const follows=await window.wechat.dashboard.saveFollows(account,[...dashboardState.follows,selected.username]);if(account!==dashboardState.account)return;dashboardState.follows=follows;dashboardControls();status('已加入关注群，可从左侧「看板」查看');}
  catch(error){showError(error);}
};
$('dashboard-time').onchange=()=>{$('dashboard-dates').hidden=$('dashboard-time').value!=='custom';dashboardState.stats={};reloadDashboard().catch(error=>dashboardMessage(error.message));};
for(const id of ['dashboard-start','dashboard-end'])$(id).onchange=()=>{dashboardState.stats={};reloadDashboard().catch(error=>dashboardMessage(error.message));};
$('dashboard-category').onchange=renderDashboard;
$('dashboard-tab-highlights').onclick=()=>{dashboardState.tab='highlights';renderDashboard();};
$('dashboard-tab-knowledge').onclick=()=>{dashboardState.tab='knowledge';renderDashboard();};
$('dashboard-monitor-toggle').onclick=()=>{$('dashboard-monitor').hidden=!$('dashboard-monitor').hidden;$('dashboard-monitor-toggle').textContent=$('dashboard-monitor').hidden?'查看分析监控':'收起分析监控';};
// 模型与余额统一由左下角设置入口管理。
async function generateDashboard(resume=false){
  if(resume&&!confirm('继续分析原时间快照？已完成分段将复用，本轮会重新获得请求和 Token 预算，可能产生新的模型费用。'))return;
  const epoch=dashboardState.epoch;dashboardState.busy=true;dashboardControls();dashboardMessage('正在创建分析任务…');
  try{const result=await window.wechat.dashboard.generate({...dashboardRange(),...(resume?{resume_job_id:dashboardState.jobId}:{})});if(epoch!==dashboardState.epoch){window.wechat.ai.cancel(result.job_id).catch(()=>{});return;}dashboardState.jobId=result.job_id;await reloadDashboard();}
  catch(error){if(epoch===dashboardState.epoch){dashboardState.busy=false;dashboardControls();dashboardMessage(error.message);}}
}
$('dashboard-generate').onclick=()=>generateDashboard(false);
$('dashboard-resume').onclick=()=>generateDashboard(true);
$('dashboard-cancel').onclick=()=>{if(dashboardState.jobId)window.wechat.ai.cancel(dashboardState.jobId).catch(error=>dashboardMessage(error.message));};
window.wechat.ai.onEvent(event=>{
  const state=dashboardState;
  if(event.event==='service_failed'){state.busy=false;dashboardControls();if(state.page==='dashboard')dashboardMessage(event.error);return;}
  if(!event.event.startsWith('dashboard_')||event.account!==state.account)return;
  if(state.jobId&&event.job_id!==state.jobId&&state.busy)return;
  state.jobId=event.job_id;
  if(event.event==='dashboard_model_call'){state.calls=state.calls.filter(call=>call.sequence!==event.call.sequence).concat(event.call).sort((a,b)=>a.sequence-b.sequence);if(state.job)state.job.result.usage=event.usage;renderDashboard();}
  if(event.event==='dashboard_progress'){
    state.busy=event.status==='running';
    state.job={...(state.job||{}),id:event.job_id,status:event.status,result:event.result,updated:Date.now()/1000,config:state.job?.config || dashboardRange()};
    renderDashboard();if(!state.busy)window.wechat.dashboard.job(state.account,event.job_id).then(job=>{if(job.account!==state.account||job.id!==state.jobId)return;state.job=job;state.calls=job.model_calls;renderDashboard();}).catch(error=>dashboardMessage(error.message));
  }
});
if(connected&&connectedAccount)initializeDashboard(connectedAccount);else renderDashboard();
