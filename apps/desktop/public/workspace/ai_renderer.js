// 来源：已验证工作区 desktop/ai_renderer.js；ChatLoom迁移修改：通信与数据端口，功能契约保留。
const aiState = { account: null, cid: null, rid: null, busy: false, epoch: 0, output: null, pendingEvents: [], history: [], loadingHistory:false, loadingCid:null, historyVersion:0 };
const feedback = text => { $('ai-feedback').textContent = text; };
const aiError = error => feedback(error.message || String(error));

function setBusy(busy) {
  aiState.busy = busy;
  $('ai-send').disabled = busy || aiState.loadingHistory || !aiState.account;
  $('ai-stop').hidden = !busy;
  $('ai-history').disabled = busy;
  $('ai-new').disabled = busy;
  $('ai-rename').disabled = busy || aiState.loadingHistory || !aiState.cid;
  $('ai-save-settings').disabled = busy;
  for (const button of document.querySelectorAll('.ai-resume')) button.disabled = busy || aiState.loadingHistory || !aiState.account;
  drawAIHistoryList();
  window.dispatchEvent(new Event('ai-busy-changed'));
}
function drawSelection() {
  updateScopeSummary();
  const area = $('ai-selection'); area.replaceChildren();
  if ($('ai-all').checked) { area.append(el('span', 'scope-note', '当前账号的全部聊天')); return; }
  const users = getAISelection();
  if (!users.length) { area.textContent = '在左侧或「选择聊天」中勾选要分析的聊天'; return; }
  for (const user of users) {
    const chip = el('button', 'scope-chip', `${getSessionName(user)} ×`);
    chip.onclick = () => setAISelection(getAISelection().filter(id => id !== user));
    area.append(chip);
  }
}
function scopeSnapshot() {
  if (!aiState.account) throw new Error('请先连接微信账号');
  const all = $('ai-all').checked, users = getAISelection();
  if (!all && !users.length) throw new Error('请在左侧或「选择聊天」中勾选聊天，或选择全部聊天');
  let start = null, end = null;
  const range = $('ai-time').value;
  if (range === 'custom') {
    if (!$('ai-start').value || !$('ai-end').value) throw new Error('请选择开始和结束日期');
    start = Math.floor(new Date(`${$('ai-start').value}T00:00:00`).getTime() / 1000);
    end = Math.floor(new Date(`${$('ai-end').value}T23:59:59`).getTime() / 1000);
  } else if (range !== 'all') {
    const first = new Date(); first.setHours(0, 0, 0, 0); first.setDate(first.getDate() - Number(range) + 1);
    const last = new Date(); last.setHours(23, 59, 59, 0);
    start = Math.floor(first.getTime() / 1000); end = Math.floor(last.getTime() / 1000);
  }
  if (start !== null && (!Number.isFinite(start) || !Number.isFinite(end) || start > end)) throw new Error('日期范围无效');
  return { account: aiState.account, session_usernames: all ? [] : users, all_sessions: all, start_time: start, end_time: end };
}
function appendTurn(question, answer = '', statusText = '') {
  const area = $('ai-messages'); area.querySelector('.ai-welcome')?.remove();
  const turn = el('article', 'ai-turn');
  turn.append(el('div', 'ai-question', question));
  const body = el('div', 'ai-answer', answer), state = el('div', 'ai-turn-status', statusText);
  const actions = el('div', 'ai-answer-actions'), copy = el('button', 'ai-copy', '复制回答');
  const monitor = el('section', 'ai-monitor'), monitorTitle = el('div', 'ai-monitor-title', '模型调用：等待开始'), monitorBody = el('div', 'ai-monitor-body');
  monitor.hidden = true; monitor.id = `ai-monitor-${crypto.randomUUID()}`; monitor.append(monitorTitle, monitorBody);
  const monitorToggle = el('button', 'ai-monitor-toggle', '查看监控');
  monitorToggle.setAttribute('aria-expanded', 'false'); monitorToggle.setAttribute('aria-controls', monitor.id);
  monitorToggle.onclick = () => {
    monitor.hidden = !monitor.hidden;
    monitorToggle.textContent = monitor.hidden ? '查看监控' : '收起监控';
    monitorToggle.setAttribute('aria-expanded', String(!monitor.hidden));
  };
  const timeRange = el('div', 'ai-effective-time'), coverage=el('div','ai-read-coverage');
  const resume = el('button', 'ai-resume', '继续分析'); resume.hidden = true;
  resume.title = '复用已读消息和进度，增加一次当前配置的预算后继续；会调用模型并可能产生费用';
  const output = { body, state, answer, citations: [], monitorTitle, monitorBody, calls: [], usage: null, timeRange, coverage, resume };
  resume.onclick = () => resumeAnalysis(output).catch(aiError);
  copy.onclick = async () => {
    const text = output.answer || body.textContent;
    if (!text.trim()) { feedback('当前还没有可复制的回答'); return; }
    try {
      let result = text;
      const references = output.citations || [];
      const numbers = new Map(references.map((ref, i) => [ref.citation_id, i + 1]));
      result = result.replace(/\[W:([a-f0-9]+)\]/g, (match, id) => numbers.has(id) ? `[${numbers.get(id)}]` : match);
      if (references.length) result += '\n\n消息引用：\n' + references.map((ref, i) => `[${i + 1}] ${ref.session_name} · ${date(ref.create_time)}\n${ref.excerpt}`).join('\n\n');
      await window.wechat.ai.copy(result); copy.textContent = '已复制'; setTimeout(() => { copy.textContent = '复制回答'; }, 1500);
    } catch (e) { aiError(e); }
  };
  const save=el('button','','收藏');save.onclick=()=>{if(output.readCoverage?.mode==='segmented'&&!output.reportCompleted){feedback('最终报告尚未完成，生成后可以收藏');return;}if(!output.runId){feedback('请等待这次回答保存后再收藏');return;}openKnowledgeEditor({kind:'ai',run_id:output.runId}).catch(aiError);};
  const buttons = el('div', 'ai-turn-tools'); buttons.append(resume, monitorToggle, copy, save);
  actions.append(state, buttons); turn.append(timeRange, coverage, body, actions, monitor); area.append(turn);
  return output;
}
async function resumeAnalysis(output) {
  if (aiState.busy || aiState.loadingHistory || !output.runId) return;
  const scope = scopeSnapshot(), epoch = aiState.epoch;
  aiState.output = output; aiState.rid = null; aiState.pendingEvents = [];
  setBusy(true); feedback('正在恢复已读进度并增加预算…');
  try {
    const result = await window.wechat.ai.resume({account: aiState.account, run_id: output.runId, scope});
    if (epoch !== aiState.epoch) { window.wechat.ai.cancel(result.run_id).catch(() => {}); return; }
    aiState.cid = result.conversation_id; aiState.rid = result.run_id;
    output.resume.hidden = true;
    output.state.textContent = `已增加 ${Number(result.added_tokens).toLocaleString('zh-CN')} Token 预算，累计上限 ${Number(result.limits.tokens).toLocaleString('zh-CN')}；继续分析中`;
    const buffered = aiState.pendingEvents; aiState.pendingEvents = [];
    for (const item of buffered) receiveEvent(item);
  } catch (error) {
    if (epoch !== aiState.epoch) return;
    aiState.pendingEvents = []; setBusy(false); throw error;
  }
}
function renderTimeRange(output, range) {
  if (!range) return;
  const stamp = value => value === null ? null : new Date(value * 1000).toLocaleString('zh-CN', { year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false });
  const start = stamp(range.start_time), end = stamp(range.end_time);
  const interval = !start && !end ? '全部时间' : `${start || '不限开始'} 至 ${end || '不限结束'}`;
  output.timeRange.textContent = `${range.source === 'user' ? `按问题中的「${range.user_expression}」` : range.source === 'previous' ? '沿用此前分析时间' : range.source === 'incremental' ? '读取上次分析后的新增进展' : '按页面默认参考时间'}：${interval}`;
}
function renderMonitoring(output, calls = output.calls, usage = output.usage) {
  output.calls = calls; output.usage = usage;
  const format = value => value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN');
  const tokens = usage ? (usage.input_tokens || 0) + (usage.output_tokens || 0) : calls.reduce((sum, call) => sum + (call.total_tokens || 0), 0);
  const count = Math.max(usage?.requests || 0, calls.filter(call => call.status !== 'blocked').length);
  const unknown = usage?.unmeasured_requests || calls.some(call => call.usage_reported === false);
  output.monitorTitle.textContent = `模型调用 ${count} 次 · 累计 ${format(tokens)} Token${unknown ? '（统计不完整）' : ''}`;
  output.monitorBody.replaceChildren();
  if (!calls.length) { output.monitorBody.append(el('div', 'monitor-note', usage ? '旧记录仅保存了累计用量，无法还原逐次消耗。' : '等待模型请求…')); return; }
  const table = el('table', 'model-call-table'), head = el('tr');
  for (const title of ['次数', '输入', '输出', '合计', '耗时', '状态 / 工具']) head.append(el('th', '', title));
  const thead = el('thead'); thead.append(head); table.append(thead); const tbody = el('tbody');
  for (const call of calls) {
    const row = el('tr');
    const status = {running:'请求中',completed:'已返回',interrupted:'中断 / 未获完整响应',timed_out:'超时 / 未获完整响应',blocked:'预算阻止，未发送'}[call.status] || call.status;
    const failure = {invalid_citations:'引用校验失败',empty_output:'回答为空',output_length:'输出长度不足',output_validation:'输出校验失败',empty_response:'响应无正文',invalid_response:'响应格式异常',timeout:'请求超时',content_filter:'服务商内容过滤',model_error:'结果处理异常'}[call.error_code];
    for (const value of [call.sequence, format(call.input_tokens), format(call.output_tokens), format(call.total_tokens), call.elapsed_ms === null ? '—' : `${(call.elapsed_ms / 1000).toFixed(1)}s`, [status, call.stage, failure, ...(call.tools || [])].filter(Boolean).join(' · ')]) row.append(el('td', '', value));
    const details = [];
    if(call.started_at)details.push(`开始：${new Date(call.started_at*1000).toLocaleString('zh-CN',{hour12:false})}`);
    if(call.finished_at)details.push(`结束：${new Date(call.finished_at*1000).toLocaleString('zh-CN',{hour12:false})}`);
    if(call.reasoning_tokens||call.cache_read_tokens)details.push(`推理 Token：${call.reasoning_tokens||0}（已含在输出中）；缓存读取 Token：${call.cache_read_tokens||0}（已含在输入中）`);
    row.title=details.join('\n');
    tbody.append(row);
  }
  table.append(tbody); output.monitorBody.append(table, el('div', 'monitor-note', '输入包含历史和工具结果，会随轮次重复计入。— 表示等待统计或服务未返回用量。'));
}
function renderMarkdown(output, answer, citations = []) {
  output.body.innerHTML = DOMPurify.sanitize(marked.parse(answer, { gfm: true, breaks: true }), {
    ALLOWED_TAGS: ['p','br','h1','h2','h3','h4','h5','h6','strong','em','del','ul','ol','li','blockquote','pre','code','hr','table','thead','tbody','tr','th','td','a'],
    ALLOWED_ATTR: ['href','title','start','align']
  });
  for (const link of output.body.querySelectorAll('a')) {
    const url = link.getAttribute('href') || '';
    if (!/^https?:\/\//i.test(url)) { link.removeAttribute('href'); continue; }
    link.onclick = event => { event.preventDefault(); window.wechat.openExternal(url).catch(aiError); };
  }
  const byId = new Map(citations.map(ref => [ref.citation_id, ref]));
  const walker = document.createTreeWalker(output.body, NodeFilter.SHOW_TEXT), nodes = [];
  while (walker.nextNode()) if (!walker.currentNode.parentElement.closest('pre,code,a') && /\[W:[a-f0-9]+\]/.test(walker.currentNode.textContent)) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const text = node.textContent, fragment = document.createDocumentFragment(); let last = 0;
    for (const match of text.matchAll(/\[W:([a-f0-9]+)\]/g)) {
      fragment.append(document.createTextNode(text.slice(last, match.index)));
      const ref = byId.get(match[1]);
      if (ref) {
        const button = el('button', 'inline-citation', '查看原文');
        button.onclick = () => openCitation(ref).catch(aiError); fragment.append(button);
      } else fragment.append(document.createTextNode(match[0]));
      last = match.index + match[0].length;
    }
    fragment.append(document.createTextNode(text.slice(last))); node.replaceWith(fragment);
  }
}
function renderAnswer(output, answer, citations = []) {
  clearTimeout(output.markdownTimer); output.markdownTimer = null;
  output.answer = answer; output.citations = citations;
  renderMarkdown(output, answer, citations);
}
function scrollAI() { const area = $('ai-messages'); area.scrollTop = area.scrollHeight; }
async function refreshHistory(restore = false) {
  if (!aiState.account) return;
  const account = aiState.account, epoch = aiState.epoch, version = aiState.historyVersion;
  const rows = await window.wechat.ai.conversations(account);
  if (epoch !== aiState.epoch) return;
  aiState.history = rows; drawAIHistoryList();
  $('ai-rename').disabled = aiState.busy || aiState.loadingHistory || !aiState.cid;
  if (restore && version === aiState.historyVersion && !aiState.cid && !aiState.loadingHistory && !aiState.busy) {
    const last = rows.find(row => row.is_last_opened) || rows[0];
    if (last) await openAIConversation(last.id);
    else newConversation();
  }
}
function newConversation() {
  if (aiState.busy) return;
  aiState.historyVersion++; aiState.loadingHistory = false; aiState.loadingCid = null;
  aiState.cid = null; aiState.rid = null; aiState.output = null; drawAIHistoryList();
  $('ai-messages').replaceChildren(el('div', 'ai-welcome', '选择会话后提问，回答与引用会自动保存。'));
  feedback(aiState.account ? '新对话 · 请选择分析范围' : '连接微信账号后开始分析');
  setBusy(false);
}
function receiveEvent(event) {
  if (event.task_execution_id) return;
  if (event.event === 'service_failed') {
    if (aiState.output && aiState.busy) aiState.output.state.textContent = '服务中断，已保存的内容可从历史恢复';
    setBusy(false); aiError(event.error); return;
  }
  if (aiState.busy && !aiState.rid) { aiState.pendingEvents.push(event); return; }
  if (event.run_id !== aiState.rid || !aiState.output) return;
  const output = aiState.output;
  output.runId=event.run_id;
  if(event.event==='read_coverage'){output.readCoverage=event.coverage;renderReadCoverage(output);}
  if(event.event==='analysis_progress'){
    output.readCoverage=event.coverage;output.limits=event.limits;output.reportCompleted=false;
    renderAnswer(output,'',[]);
    renderMonitoring(output,output.calls,event.usage);renderReadCoverage(output);
    output.state.textContent=event.coverage.stage;feedback(event.coverage.stage);
  }
  if (event.event === 'task_action' && event.task && event.action !== 'list_analysis_tasks') {
    const link = el('button', '', `查看任务：${event.task.definition.name}`);
    link.onclick = () => { showWorkspace('tasks'); reloadTasks().catch(error => feedback(error.message)); };
    output.state.after(link);
  }
  if (event.event === 'run_started') { output.limits = event.limits; renderReadCoverage(output); feedback('正在准备本次分析范围…'); }
  else if (event.event === 'run_resumed') feedback(`已复用原进度，累计 Token 上限增加至 ${Number(event.limits.tokens).toLocaleString('zh-CN')}`);
  else if (event.event === 'memory_reused') { output.memoryUsage=(output.memoryUsage||[]).filter(item=>item.source_run_id!==event.memory.source_run_id).concat(event.memory); renderReadCoverage(output); }
  else if (event.event === 'time_range_selected') renderTimeRange(output, event.time_range);
  else if (event.event === 'model_call') {
    const calls = output.calls.filter(call => call.sequence !== event.call.sequence).concat(event.call).sort((a, b) => a.sequence - b.sequence);
    renderMonitoring(output, calls, event.usage);
    renderReadCoverage(output);
    if (event.call.status === 'running') feedback(`正在进行第 ${event.call.sequence} 次模型调用…`);
  }
  else if (event.event === 'answer_reset') { clearTimeout(output.markdownTimer); output.markdownTimer = null; output.answer = ''; output.citations = []; output.body.replaceChildren(); output.state.textContent = '分析中'; feedback('正在继续分析…'); }
  else if (event.event === 'tool_started') feedback(`正在查询：${event.tool}`);
  else if (event.event === 'text_delta') {
    output.answer += event.delta;
    if (!output.markdownTimer) output.markdownTimer = setTimeout(() => { output.markdownTimer = null; renderMarkdown(output, output.answer, output.citations); scrollAI(); }, 80);
    feedback('正在生成回答…');
  }
  else if (['run_completed', 'run_cancelled', 'run_failed', 'run_incomplete'].includes(event.event)) {
    output.reportCompleted = event.event === 'run_completed';
    const pendingReport = output.readCoverage?.mode === 'segmented' && event.event !== 'run_completed';
    renderAnswer(output, pendingReport ? '' : (event.answer ?? output.answer ?? output.body.textContent), pendingReport ? [] : (event.citations || []));
    output.state.textContent = event.event === 'run_completed' ? '已完成 · 已保存' : event.event === 'run_cancelled' ? '已停止 · 部分回答已保存' : event.event === 'run_incomplete' ? `未完成：${event.error}` : `失败：${event.error}`;
    output.resume.hidden = !event.can_resume;
    if (pendingReport && event.event === 'run_cancelled') output.state.textContent = '已停止 · 分段进度已保存，最终报告尚未完成';
    feedback(event.event === 'run_completed' ? '回答完成 · 点击引用可查看原文' : output.state.textContent);
    aiState.rid = null; setBusy(false); refreshHistory().catch(aiError); scrollAI();
  }
}
window.wechat.ai.onEvent(receiveEvent);
window.addEventListener('wechat-selection', drawSelection);
window.addEventListener('wechat-connecting', () => {
  const rid = aiState.rid;
  if (rid) window.wechat.ai.cancel(rid).catch(() => {});
  aiState.epoch++; aiState.account = null; aiState.cid = null; aiState.rid = null; aiState.output = null; aiState.pendingEvents = [];
  if ($('ai-rename-dialog').open) $('ai-rename-dialog').close();
  setBusy(false); aiState.history = []; drawAIHistoryList();
  $('ai-all').checked = false; drawSelection(); newConversation();
});
window.addEventListener('wechat-connected', async event => {
  aiState.account = event.detail.account; setBusy(false); drawSelection();
  feedback('勾选会话或选择全部聊天，然后提问');
  try { await refreshHistory(true); } catch (e) { aiError(e); }
});
// 自动连接可能先于 Markdown 依赖和 AI 脚本加载完成，补同步已连接账号。
if (connected && connectedAccount) {
  aiState.account = connectedAccount; setBusy(false); drawSelection();
  feedback('正在恢复上次 AI 对话…'); refreshHistory(true).catch(aiError);
}
$('toggle-ai').onclick = () => { $('ai-panel').hidden = !$('ai-panel').hidden; $('toggle-ai').setAttribute('aria-expanded', String(!$('ai-panel').hidden)); };
$('ai-all').onchange = drawSelection;
$('ai-time').onchange = () => { $('ai-custom-time').hidden = $('ai-time').value !== 'custom'; updateScopeSummary(); };
window.addEventListener('settings-section-changed', event => { if(event.detail.section === 'balance')refreshBalance(); });
let balanceLoading = false, balanceConfigVersion = 0;
async function refreshBalance() {
  if (balanceLoading) return;
  balanceLoading = true; $('ai-balance-refresh').disabled = true;
  const configVersion = balanceConfigVersion;
  const area = $('ai-balance-result'); area.replaceChildren(el('p', '', '正在查询账户余额…'));
  try {
    const result = await window.wechat.ai.balance();
    if (configVersion !== balanceConfigVersion) { area.replaceChildren(el('p','balance-note','模型配置已变更，请刷新余额。')); return; }
    area.replaceChildren();
    if (!result.supported) { area.append(el('p', 'balance-note', result.message)); return; }
    area.append(el('div', 'balance-provider', `${result.provider} · ${result.is_available ? '账户可用' : '账户当前不可用'}`));
    for (const balance of result.balances) {
      const card = el('section', 'balance-card'); card.append(el('div', 'balance-total', `${balance.currency} ${balance.total_balance}`));
      const details = el('div', 'balance-breakdown');
      details.append(el('span', '', `赠送余额：${balance.granted_balance}`), el('span', '', `充值余额：${balance.topped_up_balance}`));
      card.append(details); area.append(card);
    }
    if (!result.balances.length) area.append(el('p', '', '服务商未返回余额明细，请到官方控制台核对。'));
    area.append(el('p', 'balance-note', result.message), el('p', 'balance-note', `查询时间：${new Date(result.queried_at * 1000).toLocaleString('zh-CN')}`));
  } catch (error) { area.replaceChildren(el('p', 'balance-error', error.message || '余额查询失败，请重试')); }
  finally { balanceLoading = false; $('ai-balance-refresh').disabled = false; }
}
function openBalanceDialog() {
  openSettings('balance');
}
$('ai-balance-refresh').onclick = refreshBalance;
$('ai-expand').onclick = async () => {
  if ($('ai-panel').classList.contains('ai-expanded')) { $('ai-panel').classList.remove('ai-expanded'); updateExpanded(); return; }
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await $('ai-panel').requestFullscreen();
  } catch {
    $('ai-panel').classList.toggle('ai-expanded');
    updateExpanded();
  }
};
function updateExpanded() {
  const expanded = document.fullscreenElement === $('ai-panel') || $('ai-panel').classList.contains('ai-expanded');
  $('ai-expand').innerHTML = expanded ? "<svg viewBox=\"0 0 24 24\" width=\"19\" height=\"19\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M3 8h5V3M16 3v5h5M21 16h-5v5M8 21v-5H3\"/></svg>" : "<svg viewBox=\"0 0 24 24\" width=\"19\" height=\"19\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M8 3H3v5M16 3h5v5M21 16v5h-5M8 21H3v-5\"/></svg>";
  $('ai-expand').setAttribute('aria-label', expanded ? '退出全屏' : '全屏');
  $('ai-expand').title = expanded ? '退出全屏（Esc 返回）' : '全屏（Esc 返回）';
  $('ai-expand').setAttribute('aria-pressed', String(expanded));
}
document.addEventListener('fullscreenchange', updateExpanded);
document.addEventListener('keydown', event => { if (event.key === 'Escape') { $('ai-panel').classList.remove('ai-expanded'); updateExpanded(); } });
$('ai-new').onclick = newConversation;
$('ai-stop').onclick = async () => {
  if (!aiState.rid) { feedback('正在创建任务，请稍候再停止'); return; }
  $('ai-stop').disabled = true;
  try { await window.wechat.ai.cancel(aiState.rid); } catch (e) { aiError(e); }
  finally { $('ai-stop').disabled = false; }
};
async function openAIConversation(cid) {
  if (!cid) { newConversation(); return; }
  if (aiState.busy) return;
  const epoch = aiState.epoch, version = ++aiState.historyVersion;
  aiState.loadingHistory = true; aiState.loadingCid = cid; drawAIHistoryList();
  setBusy(false); feedback('正在加载历史对话…');
  try {
    const conversation = await window.wechat.ai.conversation(aiState.account, cid);
    if (epoch !== aiState.epoch || version !== aiState.historyVersion) return;
    aiState.cid = cid; $('ai-messages').replaceChildren();
    for (const run of conversation.runs) {
      const output = appendTurn(run.question, '', run.status === 'incomplete' ? `未完成：${run.error || '分析已中断'}` : run.error ? `失败：${run.error}` : ({completed:'已完成 · 已保存',cancelled:'已停止',interrupted:'上次运行已中断',failed:'失败'}[run.status] || '运行中'));
      output.runId=run.id;output.reportCompleted=run.status==='completed';
      output.resume.hidden = !run.can_resume;
      output.limits = run.limits;
      renderAnswer(output, run.answer, run.citations);
      renderMonitoring(output, run.model_calls || [], run.usage);
      renderTimeRange(output, run.time_range);
      output.memoryUsage=run.memory_usage||[];output.readCoverage=run.coverage;renderReadCoverage(output);
    }
    const scope = conversation.runs.at(-1)?.scope;
    if (scope) {
      $('ai-all').checked = scope.all_sessions; setAISelection(scope.session_usernames);
      $('ai-time').value = scope.start_time === null ? 'all' : 'custom'; $('ai-time').onchange();
      const localDate = stamp => { const d = new Date(stamp * 1000); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; };
      if (scope.start_time !== null) $('ai-start').value = localDate(scope.start_time);
      if (scope.end_time !== null) $('ai-end').value = localDate(scope.end_time);
      $('ai-skill').value = conversation.runs.at(-1).skill;
    }
    updateScopeSummary();
    feedback('历史对话已恢复 · 可继续追问'); scrollAI();
  } catch (e) { if (epoch === aiState.epoch && version === aiState.historyVersion) aiError(e); }
  finally { if (epoch === aiState.epoch && version === aiState.historyVersion) { aiState.loadingHistory = false; aiState.loadingCid = null; setBusy(aiState.busy); } }
}
$('ai-history').onclick = () => { const panel=$('ai-history-list-panel'); panel.hidden=!panel.hidden; $('ai-history').setAttribute('aria-expanded',String(!panel.hidden)); if(!panel.hidden) $('ai-history-search').focus(); };
$('ai-history-search').oninput=drawAIHistoryList;
$('ai-rename').onclick = () => {
  const row = aiState.history.find(item => item.id === aiState.cid);
  if (!row || aiState.busy || aiState.loadingHistory) return;
  $('ai-rename-input').value = row.title; $('ai-rename-error').textContent = '';
  $('ai-rename-dialog').showModal(); $('ai-rename-input').focus(); $('ai-rename-input').select();
};
$('ai-rename-cancel').onclick = () => $('ai-rename-dialog').close();
$('ai-rename-form').onsubmit = async event => {
  event.preventDefault();
  const account = aiState.account, cid = aiState.cid, epoch = aiState.epoch;
  const title = $('ai-rename-input').value.trim();
  if (!title) { $('ai-rename-error').textContent = '名称不能为空'; return; }
  $('ai-rename-save').disabled = true;
  try {
    await window.wechat.ai.renameConversation(account, cid, title);
    if (epoch !== aiState.epoch) return;
    $('ai-rename-dialog').close(); await refreshHistory(); feedback('对话名称已保存');
  } catch (e) { if (epoch === aiState.epoch) $('ai-rename-error').textContent = e.message; }
  finally { $('ai-rename-save').disabled = false; }
};
const budgetFields = {request_limit:'ai-request-limit',token_limit:'ai-token-limit',tool_limit:'ai-tool-limit',dashboard_request_limit:'ai-dashboard-request-limit',dashboard_token_limit:'ai-dashboard-token-limit'};
function modelForm(){return {model:$('ai-model').value.trim(),base_url:$('ai-base-url').value.trim(),api_key:$('ai-api-key').value.trim(),clear_key:$('ai-clear-key').checked};}
$('ai-test-connection').onclick=async()=>{
  const button=$('ai-test-connection'),status=$('ai-test-result');button.disabled=true;status.textContent='正在测试…';
  try{const result=await window.wechat.ai.testConnection(modelForm());status.textContent=(result.ok?'✓ ':'✗ ')+result.message+(result.elapsed_ms?` · ${result.elapsed_ms} ms`:'');}
  catch(error){status.textContent='测试失败：'+error.message;}finally{button.disabled=false;}
};
$('ai-settings').onsubmit = async event => {
  event.preventDefault(); $('ai-save-settings').disabled = true;
  try {
    const result = await window.wechat.ai.saveSettings({...modelForm(),...Object.fromEntries(Object.entries(budgetFields).map(([key,id])=>[key,Number($(id).value)]))});
    balanceConfigVersion++; $('ai-balance-result').replaceChildren(el('p','balance-note','模型配置已更新，请重新查询余额。'));
    $('ai-api-key').value = ''; $('ai-clear-key').checked = false;
    $('ai-key-status').textContent = result.has_api_key ? '密钥已配置' : '尚未配置密钥';
    $('ai-key-status').textContent += ' · 已保存'; feedback('模型配置已保存');
  } catch (e) { aiError(e); }
  finally { $('ai-save-settings').disabled = aiState.busy; }
};
$('ai-composer').onsubmit = async event => {
  event.preventDefault(); if (aiState.busy || aiState.loadingHistory) return;
  const question = $('ai-question').value.trim(); if (!question) return;
  let scope; try { scope = scopeSnapshot(); } catch (e) { aiError(e); return; }
  const epoch = aiState.epoch;
  aiState.rid = null; aiState.pendingEvents = []; aiState.output = appendTurn(question, '', '正在创建任务…');
  setBusy(true); feedback('正在提交问题…'); scrollAI();
  try {
    const result = await window.wechat.ai.ask({ conversation_id:aiState.cid, question, scope, skill:$('ai-skill').value });
    if (epoch !== aiState.epoch) { window.wechat.ai.cancel(result.run_id).catch(() => {}); return; }
    aiState.cid = result.conversation_id; aiState.rid = result.run_id; aiState.output.runId=result.run_id; aiState.output.state.textContent = '分析中'; $('ai-question').value = '';
    const buffered = aiState.pendingEvents; aiState.pendingEvents = []; for (const item of buffered) receiveEvent(item);
    refreshHistory().catch(aiError);
  } catch (e) {
    if (epoch !== aiState.epoch) return;
    aiState.output.state.textContent = `未发送：${e.message}`; setBusy(false); aiError(e);
  }
};
(async () => {
  try {
    const settings = await window.wechat.ai.settings();
    for(const [key,id] of Object.entries(budgetFields))$(id).value=settings[key];
    $('ai-model').value = settings.model; $('ai-base-url').value = settings.base_url;
    $('ai-key-status').textContent = settings.has_api_key ? '密钥已配置' : '尚未配置密钥';
    if (!settings.has_api_key) { $('ai-settings').hidden = false; feedback('先配置模型，再连接账号并选择会话'); }
  } catch (e) { aiError(e); }
})();

// 对话列表独立渲染，切换后收起，避免长期占用聊天区域。
function drawAIHistoryList() {
  const active=aiState.loadingCid||aiState.cid;
  $('ai-current-title').textContent=aiState.history.find(row=>row.id===active)?.title || '新对话';
  const list=$('ai-history-list'),query=$('ai-history-search').value.trim().toLowerCase();list.replaceChildren();
  const rows=aiState.history.filter(row=>row.title.toLowerCase().includes(query));
  for(const row of rows){
    const button=el('button','ai-history-item');button.classList.toggle('active',row.id===active);button.setAttribute('aria-current',row.id===active?'true':'false');button.disabled=aiState.busy||aiState.loadingHistory;
    const title=el('strong','',row.title),meta=el('span','',row.id===active?'当前对话':row.updated?new Date(row.updated*1000).toLocaleDateString('zh-CN'):'历史对话');
    button.title=row.title;button.append(title,meta);button.onclick=()=>{$('ai-history-list-panel').hidden=true;$('ai-history').setAttribute('aria-expanded','false');openAIConversation(row.id).catch(aiError);};list.append(button);
  }
  if(!rows.length)list.append(el('p','ai-history-empty',query?'没有匹配的对话':'暂无历史对话，点击「新对话」开始'));
}
function updateScopeSummary(){
  const users=getAISelection();const selection=$('ai-all').checked?'全部聊天':users.length===1?getSessionName(users[0]):users.length?`${users.length} 个会话`:'未选择聊天';
  const range=$('ai-time').value==='custom'?`${$('ai-start').value||'开始日期'} 至 ${$('ai-end').value||'结束日期'}`:$('ai-time').selectedOptions[0]?.textContent;
  $('ai-scope-summary').textContent=`${selection} · ${range}`;$('ai-scope-summary').title=`${selection} · ${range}（问题指定时间时优先）`;
}
for(const id of ['ai-start','ai-end','ai-skill'])$(id).addEventListener('change',updateScopeSummary);
$('ai-new').addEventListener('click',()=>{$('ai-history-list-panel').hidden=true;$('ai-history').setAttribute('aria-expanded','false');});
window.addEventListener('wechat-connecting',()=>{$('ai-history-list-panel').hidden=true;$('ai-history-search').value='';$('ai-scope-details').open=false;});
updateScopeSummary();drawAIHistoryList();

// 两处选择器共用 aiSelectedSessions，勾选立即同步。
function drawAIChatPicker(){
  const query=$('ai-chat-search').value.trim().toLowerCase(),list=$('ai-chat-options');list.replaceChildren();
  const users=new Set(getAISelection()),choices=[...sessions];
  for(const user of users)if(!choices.some(row=>row.username===user))choices.push({username:user,display_name:user});
  for(const chat of choices.filter(row=>`${getSessionName(row.username)} ${row.username}`.toLowerCase().includes(query))){
    const label=el('label','ai-chat-option'),input=el('input');input.type='checkbox';input.checked=users.has(chat.username);
    input.onchange=()=>{const next=new Set(getAISelection());input.checked?next.add(chat.username):next.delete(chat.username);$('ai-all').checked=false;setAISelection([...next]);};
    const name=el('span','',getSessionName(chat.username));name.title=getSessionName(chat.username);label.append(input,name);list.append(label);
  }
  if(!list.childNodes.length)list.append(el('p','',sessions.length?'没有匹配的聊天':'连接微信后加载聊天列表'));
  $('ai-chat-count').textContent=$('ai-all').checked?'已选择全部聊天':`已选 ${users.size} 个聊天`;
}
function closeAIChatPicker(){$('ai-chat-picker').hidden=true;$('ai-choose-chats').setAttribute('aria-expanded','false');}
$('ai-choose-chats').onclick=()=>{const picker=$('ai-chat-picker');picker.hidden=!picker.hidden;$('ai-choose-chats').setAttribute('aria-expanded',String(!picker.hidden));if(!picker.hidden){drawAIChatPicker();$('ai-chat-search').focus();}};
$('ai-chat-search').oninput=drawAIChatPicker;
$('ai-chat-clear').onclick=()=>{$('ai-all').checked=false;setAISelection([]);};
$('ai-chat-done').onclick=closeAIChatPicker;
$('ai-all').addEventListener('change',drawAIChatPicker);
window.addEventListener('wechat-selection',drawAIChatPicker);
window.addEventListener('wechat-sessions-updated',drawAIChatPicker);
window.addEventListener('wechat-connected',drawAIChatPicker);
window.addEventListener('wechat-connecting',()=>{closeAIChatPicker();$('ai-chat-search').value='';$('ai-chat-options').replaceChildren();});

function renderReadCoverage(output){
  if(!output.coverage)return;
  const data=output.readCoverage,usage=output.usage;
  const parts=[];
  if(output.memoryUsage?.length)parts.push('基于此前分析 · '+output.memoryUsage.length+' 个来源（未重新核验原文）');
  if(data?.mode==='segmented')parts.push(`分段分析 ${data.done}/${data.total} 步 · 快照 ${data.snapshot_messages} 条消息`);
  if(data?.mode==='segmented'&&data.dispatch_mode==='budget_and_dependencies')parts.push(`并行 ${data.active_requests||0} · 按预算调度`);
  else if(data?.mode==='segmented'&&data.concurrency_limit)parts.push(`并行 ${data.active_requests||0}/${data.concurrency_limit}`);
  if(data?.mode==='segmented'&&data.coverage_until)parts.push(`消息快照截至 ${new Date(data.coverage_until*1000).toLocaleString('zh-CN',{hour12:false})}`);
  if(data){parts.push(`本轮查询 ${data.queried_chats}/${data.selected_chats} 个聊天 · 读取 ${data.read_messages} 条原文`);if(data.truncated_messages)parts.push(`${data.truncated_messages} 条长文本截取`);if(data.media_messages)parts.push(`${data.media_messages} 条媒体未识别`);}
  if(usage)parts.push(`模型 ${Math.max(usage.requests||0,(output.calls||[]).filter(call=>call.status!=='blocked').length)} 次 · ${(usage.input_tokens||0)+(usage.output_tokens||0)} Token`);
  if(output.limits?.tokens)parts.push(`累计上限 ${Number(output.limits.tokens).toLocaleString('zh-CN')} Token`);
  output.coverage.textContent=parts.join(' · ');output.coverage.title=data?.note||'本轮累计用量；逐次明细可打开监控。';
}
