// 来源：已验证工作区 desktop/renderer.js；ChatLoom迁移修改：通信与数据端口，功能契约保留。
const $ = id => document.getElementById(id);
let sessions = [], selected = null, messages = [], hasMore = false, generation = 0, loading = false, connected = false;
let connectedAccount = null;
let connecting = false, refreshInFlight = false, polling = false;
let sessionsPhase = "connecting", sessionsFailure = "";
let referenceMode = false, hasNewer = false, citationTarget = null;
const aiSelectedSessions = new Set();
// 全局设置独立于当前工作区，切换页签不会改变正在浏览的聊天。
function openSettings(section = 'model') {
  const tabs = [...document.querySelectorAll('[data-settings-section]')];
  if (!tabs.some(tab => tab.dataset.settingsSection === section)) section = 'model';
  for (const tab of tabs) {
    const selected = tab.dataset.settingsSection === section;
    tab.setAttribute('aria-selected', String(selected)); tab.tabIndex = selected ? 0 : -1;
    $(tab.getAttribute('aria-controls')).hidden = !selected;
  }
  $('ai-settings').hidden = false;
  if (!$('connection-dialog').open) $('connection-dialog').showModal();
  $(`settings-${section}-tab`).focus();
  window.dispatchEvent(new CustomEvent('settings-section-changed', {detail:{section}}));
}
$('connection-open').onclick = () => openSettings();
for (const tab of document.querySelectorAll('[data-settings-section]')) {
  tab.onclick = () => openSettings(tab.dataset.settingsSection);
  tab.onkeydown = event => {
    const tabs = [...document.querySelectorAll('[data-settings-section]')];
    const index = tabs.indexOf(tab);
    const next = event.key === 'ArrowRight' ? (index+1)%tabs.length : event.key === 'ArrowLeft' ? (index+tabs.length-1)%tabs.length : event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length-1 : null;
    if(next !== null){event.preventDefault();openSettings(tabs[next].dataset.settingsSection);}
  };
}
$('connection-close').onclick = () => $('connection-dialog').close();
function getAISelection() { return [...aiSelectedSessions]; }
function setAISelection(users) { aiSelectedSessions.clear(); for (const user of users) aiSelectedSessions.add(user); drawSessions(); window.dispatchEvent(new Event('wechat-selection')); }
function getSessionName(user) { return sessions.find(s => s.username === user)?.display_name || user; }
const date = value => value ? new Date(value * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }) : '';
function el(tag, cls, text) { const node = document.createElement(tag); if (cls) node.className = cls; if (text !== undefined) node.textContent = text; return node; }
function showError(error) { $('error').hidden = false; $('error').textContent = error.message || String(error); }
function clearError() { $('error').hidden = true; }
const mediaCache = new Map();
function mediaCard(message, username) {
  const card = el('div', 'media-card');
  const key = JSON.stringify([username, message.shard, message.local_id, message.type]);
  const kind = message.type;
  const hint = el('div', 'media-hint', '从本机微信缓存读取');
  const button = el('button', 'media-load', kind === '图片' ? '查看图片' : '播放视频');
  card.append(el('div', 'media-title', kind === '图片' ? '▧ 图片' : '▷ 视频'), hint, button);
  function display(url) {
    card.replaceChildren();
    const media = el(kind === '图片' ? 'img' : 'video', 'media-preview');
    if (kind === '图片') media.alt = '聊天图片';
    else { media.controls = true; media.preload = 'metadata'; }
    media.onerror = () => {
      mediaCache.delete(key); card.replaceChildren(el('div', 'media-hint', '媒体无法显示，可能格式不受支持或缓存已失效。'), button);
      button.disabled = false; button.textContent = '重新加载';
    };
    media.src = url; card.append(media);
  }
  button.onclick = async () => {
    button.disabled = true; button.textContent = '正在加载…'; hint.textContent = '正在读取本机媒体…';
    const token = generation;
    try {
      const result = await window.wechat.media(username, message.local_id, message.shard, kind);
      if (token !== generation) return;
      if (result.available) { mediaCache.set(key, result.url); display(result.url); }
      else { hint.textContent = result.message; button.textContent = '重试'; }
    } catch (e) { if (token === generation) { hint.textContent = e.message || '媒体读取失败'; button.textContent = '重试'; } }
    finally { button.disabled = false; }
  };
  if (mediaCache.has(key)) display(mediaCache.get(key));
  return card;
}
function status(text) { $('status').textContent = text; }
function showLoading(area, title, note = '首次读取可能需要一些时间，请稍候') {
  const box=el('div','loading-state');box.setAttribute('role','status');box.setAttribute('aria-live','polite');
  const spinner=el('span','loading-spinner');spinner.setAttribute('aria-hidden','true');
  box.append(spinner,el('strong','',title),el('p','',note));
  area.setAttribute('aria-busy','true');area.replaceChildren(box);
}
function drawSessions() {
  const previousScroll = $('sessions').scrollTop;
  const q = $('search').value.toLowerCase();
  const filtered = sessions.filter(s => `${s.display_name} ${s.username}`.toLowerCase().includes(q));
  $('sessions').replaceChildren(); $('count').textContent = ['connecting','loading'].includes(sessionsPhase) && !sessions.length ? '…' : sessions.length;
  $('sessions').setAttribute('aria-busy',String(['connecting','loading'].includes(sessionsPhase)));
  if(!sessions.length && ['connecting','loading'].includes(sessionsPhase)){
    showLoading($('sessions'),sessionsPhase==='connecting'?'正在连接微信，加载会话…':'正在加载会话列表…','首次连接需要读取和解密本机数据，请稍候');
    return;
  }
  for (const s of filtered) {
    const row = el('div', 'session-row');
    const checkbox = el('input', 'session-check'); checkbox.type = 'checkbox'; checkbox.checked = aiSelectedSessions.has(s.username);
    checkbox.setAttribute('aria-label', `分析 ${s.display_name || s.username}`);
    checkbox.onchange = () => { checkbox.checked ? aiSelectedSessions.add(s.username) : aiSelectedSessions.delete(s.username); window.dispatchEvent(new Event('wechat-selection')); };
    const button = el('button', `session${s.username === selected?.username ? ' active' : ''}${s.username.endsWith('@chatroom') ? ' group' : ''}`);
    button.setAttribute('aria-pressed', String(s.username === selected?.username));
    button.append(el('span', 'avatar', Array.from(s.display_name || s.username)[0]));
    const info = el('div', 'session-info'), top = el('div', 'session-top'), preview = el('div', 'preview');
    top.append(el('span', 'name', s.display_name || s.username), el('span', 'time', date(s.last_time)));
    if (s.is_pinned) { button.classList.add('pinned'); button.title = '微信置顶会话'; }
    preview.append(el('span', 'summary', s.summary || '暂无消息摘要'));
    if (s.unread) preview.append(el('span', 'unread', s.unread > 99 ? '99+' : s.unread));
    info.append(top, preview); button.append(info); button.onclick = () => selectSession(s); row.append(checkbox, button); $('sessions').append(row);
  }
  if (!filtered.length) $('sessions').append(el('div', 'list-hint', sessionsPhase === 'error' ? '会话加载失败，请点击刷新重试' : sessionsPhase === 'disconnected' ? '尚未连接微信，请在左下角设置中连接' : q ? '没有匹配的会话' : '暂无会话'));
  $('sessions').scrollTop = previousScroll;
}
function drawMessages() {
  const area = $('conversation'); area.setAttribute('aria-busy',String(loading)); area.replaceChildren();
  if (hasMore) { const box = el('div', 'history'), button = el('button', '', loading ? '正在加载…' : '加载更早的消息'); button.disabled = loading; button.onclick = () => referenceMode ? loadReferencePage('older') : loadMessages(true); box.append(button); area.append(box); }
  if (!messages.length) area.append(el('div', 'list-hint', '本机暂无该会话的消息记录'));
  for (const m of [...messages].reverse()) {
    const row = el('article', `message${m.is_self ? ' self' : ''}`);
    row.dataset.messageKey = JSON.stringify([m.shard, m.local_id]);
    if (citationTarget && m.shard === citationTarget.shard && m.local_id === citationTarget.local_id) row.classList.add('citation-target');
    const name = m.is_self ? '我' : m.sender_name;
    row.append(el('div', 'avatar', Array.from(name || '?')[0]));
    const body = el('div', 'message-body');
    body.append(el('div', 'message-meta', `${name}  ·  ${date(m.create_time)}`));
    const bubble = el('div', 'bubble');
    if (m.type === '图片' || m.type === '视频') {
      bubble.append(mediaCard(m, selected.username));
    } else {
      const view = m.presentation;
      if (view && view.kind !== 'text') {
        bubble.append(el('div', 'message-type', view.label || m.type));
        bubble.append(el('div', 'card-title', view.text));
        if (view.kind === 'quote') {
          const quote = el('blockquote', 'quoted-message');
          quote.append(el('div', 'quoted-sender', view.quote.sender), el('div', 'quoted-text', view.quote.text));
          bubble.append(quote);
        } else {
          if (view.description) bubble.append(el('div', 'card-description', view.description));
          if (view.size_bytes !== undefined) bubble.append(el('div', 'card-description', `${(view.size_bytes / 1024).toFixed(1)} KB`));
          if (view.url) bubble.append(el('div', 'card-url', view.url));
        }
      } else {
        if (m.type && m.type !== '文本' && m.type !== 'text') bubble.append(el('div', 'message-type', m.type));
        bubble.append(document.createTextNode(view?.text || m.content || `[${m.type || '非文本消息'}]`));
      }
    }
    const save=el('button','save-message','收藏');const sourceUser=selected.username;save.onclick=()=>openKnowledgeEditor({kind:'message',username:sourceUser,local_id:m.local_id,shard:m.shard}).catch(showError);
    body.append(bubble,save); row.append(body); area.append(row);
  }
  if (referenceMode && hasNewer) {
    const box = el('div', 'history'), button = el('button', '', loading ? '正在加载…' : '加载更新的消息'); button.disabled = loading;
    button.onclick = () => loadReferencePage('newer'); box.append(button); area.append(box);
  }
}
async function selectSession(session) {
  window.dispatchEvent(new Event('wechat-open-chat'));
  referenceMode = false; hasNewer = false; citationTarget = null;
  selected = session; generation++; messages = []; hasMore = false; loading = false;
  $('chat-title').textContent = session.display_name || session.username; $('chat-id').textContent = session.username;
  drawSessions(); await loadMessages(false);
  window.dispatchEvent(new Event('wechat-chat-selected'));
}
async function loadMessages(older) {
  if (!selected || loading) return;
  const token = generation, user = selected.username, offset = older ? messages.length : 0;
  const area = $('conversation'), oldHeight = area.scrollHeight, oldTop = area.scrollTop;
  loading = true; clearError();
  if (older) drawMessages(); else showLoading(area, '正在加载聊天记录…');
  try {
    const data = await window.wechat.messages(user, offset);
    if (token !== generation) return;
    messages = older ? messages.concat(data.messages) : data.messages; hasMore = data.has_more;
    loading = false; drawMessages();
    area.scrollTop = older ? oldTop + area.scrollHeight - oldHeight : area.scrollHeight;
  } catch (e) { if (token === generation) { showError(e); area.replaceChildren(el('div', 'list-hint', '读取失败，点击左侧会话可重试')); } }
  finally { if (token === generation) { loading = false; $('conversation').setAttribute('aria-busy','false'); } }
}
async function refresh(quiet = false) {
  if (refreshInFlight) return;
  const account = connectedAccount;
  refreshInFlight = true; $('refresh').disabled = true;
  sessionsPhase='loading';sessionsFailure='';drawSessions();
  if (!quiet) { clearError(); status('正在读取会话…'); }
  try {
    const result = await window.wechat.sessions(); if (account !== connectedAccount) return;
    sessions = result; sessionsPhase='ready';drawSessions(); window.dispatchEvent(new Event('wechat-sessions-updated'));
    status(`${sessions.length} 个会话 · 每 30 秒自动刷新 · ${new Date().toLocaleTimeString('zh-CN', { hour12:false })}`);
  } catch (e) {
    if (account === connectedAccount) { sessionsPhase='error';sessionsFailure=e.message;drawSessions();if (!quiet) showError(e); status(`刷新失败，30 秒后重试：${e.message}`); }
  } finally { refreshInFlight = false; $('refresh').disabled = !connected || connecting; }
}
function preferredAccount() { try { return localStorage.getItem('wechat-last-account'); } catch { return null; } }
async function connectAccount(account, automatic = false) {
  if (connecting || (!automatic && !account)) return;
  connecting = true;
  $('connection-open').classList.remove('is-connected'); $('connection-open').title = '正在连接微信…';
  $('connect').disabled = true; $('account').disabled = true; $('refresh').disabled = true; connected = false;
  connectedAccount = null; aiSelectedSessions.clear(); window.dispatchEvent(new Event('wechat-connecting'));
  referenceMode = false; hasNewer = false; citationTarget = null;
  generation++; mediaCache.clear(); selected = null; sessions = []; messages = []; loading=false;sessionsPhase='connecting';sessionsFailure='';drawSessions(); clearError();
  $('chat-title').textContent = '会话详情'; $('chat-id').textContent = '选择左侧会话，查看本地聊天记录';
  showLoading($('conversation'),'正在连接微信账号…','连接后将加载本机会话列表');
  $('identity').textContent = '正在连接…'; status('首次提取密钥和解密可能需要一些时间…');
  try {
    let info;
    if (automatic) {
      const startup = await window.wechat.startup(preferredAccount());
      $('account').replaceChildren();
      for (const item of startup.accounts) { const option = el('option', '', `${item.display_name || item.native_account || item.account}${item.running ? '（运行中）' : ''}`); option.value = item.account; $('account').append(option); }
      if (!startup.connected) { sessionsPhase='disconnected';drawSessions();$('conversation').setAttribute('aria-busy','false');$('conversation').replaceChildren(el('div','list-hint',startup.message||'请先登录微信，再到设置中连接'));$('identity').textContent = startup.message; status(startup.message); $('connection-open').title = '未连接，点击查看账号与连接设置'; return; }
      info = startup.info; $('account').value = info.account;
    } else info = await window.wechat.connect(account);
    connected = true;
    connectedAccount = info.account;
    $('connection-open').classList.add('is-connected'); $('connection-open').title = `已连接：${info.self.nick_name || info.self.username}`;
    // 连接结果直接显示在设置中，用户可继续配置模型或查看余额。
    try { localStorage.setItem('wechat-last-account', info.account); } catch {}
    $('identity').textContent = `${info.self.nick_name || info.self.username} · ${info.account}`;
    showLoading($('conversation'),'正在加载会话列表…');
    await refresh();
    $('conversation').setAttribute('aria-busy','false');
    $('conversation').replaceChildren(el('div','list-hint',sessionsPhase==='error'?'会话加载失败，请点击左侧刷新重试':sessions.length?'选择左侧会话查看聊天记录':'当前账号暂无会话'));
    window.dispatchEvent(new CustomEvent('wechat-connected', { detail: info }));
  } catch (e) { sessionsPhase='error';drawSessions();$('conversation').setAttribute('aria-busy','false');$('conversation').replaceChildren(el('div','list-hint','连接失败，请在左下角设置中重新连接'));showError(e); $('identity').textContent = '连接失败，请确认微信已登录'; $('connection-open').title = '连接失败，点击查看账号与连接设置'; status('连接失败'); }
  finally { connecting = false; $('connect').disabled = !$('account').options.length; $('account').disabled = false; $('refresh').disabled = !connected; }
}
$('connect').onclick = () => connectAccount($('account').value);
$('refresh').onclick = async () => { await refresh(); if (selected) await selectSession(selected); };
$('search').oninput = drawSessions;
async function refreshCurrentChat() {
  if (!selected || loading || (referenceMode && hasNewer)) return;
  if ([...$('conversation').querySelectorAll('video')].some(video => !video.paused)) return;
  const token = generation, user = selected.username, area = $('conversation');
  const oldTop = area.scrollTop, followLatest = !referenceMode && area.scrollHeight - area.clientHeight - oldTop < 60;
  const original = JSON.stringify(messages);
  if (!messages.length) {
    const result = await window.wechat.messages(user, 0);
    if (token !== generation) return;
    messages = result.messages; hasMore = result.has_more;
  } else {
    let boundary = messages[0], incoming = [], more = false;
    for (let page = 0; page < 3; page++) {
      const result = await window.wechat.messageReference({ account: connectedAccount, username: user, shard: boundary.shard, local_id: boundary.local_id, direction:'newer' });
      if (token !== generation || loading) return;
      incoming = result.messages.concat(incoming); more = result.has_newer;
      if (!more || !result.messages.length) break;
      boundary = result.messages[0];
    }
    const known = new Set(messages.map(m => JSON.stringify([m.shard, m.local_id])));
    messages = incoming.filter(m => !known.has(JSON.stringify([m.shard, m.local_id]))).concat(messages);
    if (more) { referenceMode = true; hasNewer = true; }
    const latest = await window.wechat.messages(user, 0);
    if (token !== generation || loading) return;
    const updates = new Map(latest.messages.map(m => [JSON.stringify([m.shard, m.local_id]), m]));
    messages = messages.map(m => updates.get(JSON.stringify([m.shard, m.local_id])) || m);
  }
  if (token !== generation) return;
  if (JSON.stringify(messages) !== original) { drawMessages(); area.scrollTop = followLatest ? area.scrollHeight : oldTop; }
}
async function pollUpdates() {
  if (polling || connecting || refreshInFlight) return;
  polling = true;
  try {
    if (!connected) await connectAccount(null, true);
    else { await refresh(true); if (!connecting) await refreshCurrentChat(); }
  } catch (e) { status(`自动刷新失败，30 秒后重试：${e.message}`); }
  finally { polling = false; }
}
setInterval(pollUpdates, 30000);
connectAccount(null, true);

async function openCitation(ref) {
  if (!connected || connectedAccount !== ref.account) throw new Error('请先连接该引用所属的微信账号');
  window.dispatchEvent(new Event('wechat-open-chat'));
  const token = ++generation; loading = true; clearError();
  if (document.fullscreenElement) await document.exitFullscreen();
  if (token !== generation) return;
  $('ai-panel').classList.remove('ai-expanded');
  if (typeof updateExpanded === 'function') updateExpanded();
  selected = sessions.find(s => s.username === ref.username) || { username: ref.username, display_name: ref.session_name };
  window.dispatchEvent(new Event('wechat-chat-selected'));
  $('chat-title').textContent = selected.display_name || selected.username;
  $('chat-id').textContent = `${selected.username} · 已定位引用，可继续加载前后聊天记录`;
  drawSessions();
  showLoading($('conversation'),'正在定位引用及前后聊天记录…');
  try {
    const result = await window.wechat.messageReference(ref);
    if (token !== generation) return;
    referenceMode = true; citationTarget = ref; messages = result.messages;
    hasMore = result.has_older; hasNewer = result.has_newer; loading = false; drawMessages();
    $('conversation').querySelector('.citation-target')?.scrollIntoView({ block: 'center', inline: 'nearest' });
  } catch (e) {
    if (token === generation) $('conversation').replaceChildren(el('div', 'list-hint', '引用定位失败，点击会话可返回最新聊天记录'));
    throw e;
  } finally { if (token === generation) { loading = false; $('conversation').setAttribute('aria-busy','false'); } }
}

async function loadReferencePage(direction) {
  if (!referenceMode || loading || !messages.length) return;
  const token = generation, area = $('conversation'), oldTop = area.scrollTop, oldHeight = area.scrollHeight;
  const boundary = direction === 'older' ? messages.at(-1) : messages[0];
  const ref = { account: connectedAccount, username: selected.username, shard: boundary.shard, local_id: boundary.local_id, direction };
  loading = true; clearError(); drawMessages();
  try {
    const result = await window.wechat.messageReference(ref);
    if (token !== generation) return;
    const known = new Set(messages.map(m => JSON.stringify([m.shard, m.local_id])));
    const incoming = result.messages.filter(m => !known.has(JSON.stringify([m.shard, m.local_id])));
    if (direction === 'older') { messages = messages.concat(incoming); hasMore = result.has_older; }
    else { messages = incoming.concat(messages); hasNewer = result.has_newer; }
  } catch (e) { if (token === generation) showError(e); }
  finally { if (token === generation) { loading = false; drawMessages(); area.scrollTop = direction === 'older' ? oldTop + area.scrollHeight - oldHeight : oldTop; } }
}
