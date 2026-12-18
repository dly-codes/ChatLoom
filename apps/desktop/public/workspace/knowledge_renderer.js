// 来源：已验证工作区 desktop/knowledge_renderer.js；ChatLoom迁移修改：通信与数据端口，功能契约保留。
// 收藏编辑和检索仅访问本地存储，追问复用简报草稿流程。
const knowledgeState={account:null,epoch:0,version:0,detailVersion:0,editorVersion:0,items:[],selected:null,editing:null,source:null};
let knowledgeSearchTimer;
const knowledgeStatus=text=>{$('knowledge-status').textContent=text;};
const knowledgeCall=(method,params={})=>window.wechat.knowledge.call(method,{account:knowledgeState.account,...params});
function knowledgeButton(label,action){const b=el('button','',label);b.onclick=()=>Promise.resolve().then(action).catch(e=>knowledgeStatus(e.message));return b;}
async function reloadKnowledge(){
  if(!knowledgeState.account)return;const epoch=knowledgeState.epoch,version=++knowledgeState.version;
  const data=await knowledgeCall('list',{query:$('knowledge-search').value,tag:$('knowledge-tag').value});if(epoch!==knowledgeState.epoch||version!==knowledgeState.version)return;
  knowledgeState.items=data.items;const tag=$('knowledge-tag').value;$('knowledge-tag').replaceChildren(el('option','','全部标签'));$('knowledge-tag').firstChild.value='';for(const text of data.tags){const o=el('option','',text);o.value=text;$('knowledge-tag').append(o);}$('knowledge-tag').value=tag;if(tag&&!data.tags.includes(tag)){$('knowledge-tag').value='';return reloadKnowledge();}
  const list=$('knowledge-list');list.replaceChildren();for(const item of data.items){const card=el('button','knowledge-card');card.classList.toggle('active',knowledgeState.selected===item.id);card.append(el('strong','',item.metadata.title),knowledgeTags(item.metadata.tags),el('p','',item.snapshot.content.replace(/\[W:[a-f0-9]+\]/g,'')),el('span','knowledge-source',`${knowledgeKind(item.snapshot.kind)} · ${dashboardDate(item.created)}`));card.onclick=()=>openKnowledgeItem(item.id).catch(e=>knowledgeStatus(e.message));list.append(card);}
  if(!data.items.length)list.append(el('p','knowledge-empty',data.total?'没有匹配的收藏':'还没有收藏，可从聊天原文、AI 回答、看板或报告开始收藏。'));
  knowledgeStatus(`共 ${data.total} 条收藏 · 当前显示 ${data.items.length} 条${data.limited?'（最多200条，请使用搜索缩小范围）':''} · 收藏快照保存在本机`);
}
function knowledgeKind(kind){return {message:'聊天原文',ai:'AI 回答',task:'任务报告',dashboard:'群聊看板'}[kind]||kind;}
function knowledgeTags(tags){const box=el('div','knowledge-tags');for(const tag of tags)box.append(el('span','',tag));return box;}
async function openKnowledgeEditor(source=null,item=null){
  if(!knowledgeState.account)throw Error('请先连接微信账号');
  const epoch=knowledgeState.epoch,version=++knowledgeState.editorVersion;
  if($('home-report-dialog').open)$('home-report-dialog').close();
  if(!item&&!source)throw Error('没有可收藏的来源');
  const snapshot=item?.snapshot||await knowledgeCall('source',{source});if(!item&&snapshot.existing_id)item=await knowledgeCall('get',{item_id:snapshot.existing_id});if(epoch!==knowledgeState.epoch||version!==knowledgeState.editorVersion)return;
  knowledgeState.editing=item?.id||null;knowledgeState.source=source;
  $('knowledge-edit-heading').textContent=item?'编辑收藏':'收藏到知识库';$('knowledge-edit-title').value=item?.metadata.title||snapshot.title||'我的收藏';$('knowledge-edit-tags').value=(item?.metadata.tags||[]).join(', ');$('knowledge-edit-note').value=item?.metadata.note||'';$('knowledge-edit-error').textContent='';
  if(!$('knowledge-edit-dialog').open)$('knowledge-edit-dialog').showModal();
}
async function openKnowledgeItem(id){
  const epoch=knowledgeState.epoch,version=++knowledgeState.detailVersion,item=await knowledgeCall('get',{item_id:id});if(epoch!==knowledgeState.epoch||version!==knowledgeState.detailVersion)return;
  knowledgeState.selected=id;const target=$('knowledge-detail'),snapshot=item.snapshot;target.replaceChildren(el('h2','',item.metadata.title),knowledgeTags(item.metadata.tags),el('p','knowledge-source',`${knowledgeKind(snapshot.kind)} · 收藏于 ${dashboardDate(item.created)} · 来源状态：${taskLabels[snapshot.status]||({original:'原始消息'}[snapshot.status])||snapshot.status}`));
  target.append(el('p','knowledge-source','这是收藏时保存的快照，内容不会随来源后续更新；原文能否定位取决于本地数据是否仍可读取。'));
  if(item.metadata.note)target.append(el('div','knowledge-note','我的备注\n'+item.metadata.note));
  const body=el('div','ai-answer');if(snapshot.kind==='message'){body.textContent=snapshot.content;body.classList.add('knowledge-original');}else renderAnswer({body},snapshot.content,snapshot.citations||[]);target.append(body);
  const actions=el('div','knowledge-detail-actions');actions.append(knowledgeButton('编辑标签与备注',()=>openKnowledgeEditor(null,item)),knowledgeButton('复制内容',()=>window.wechat.ai.copy(homeCopy({answer:snapshot.content,citations:snapshot.citations||[]}))),knowledgeButton('继续追问',()=>followupHome({id:'knowledge:'+id,title:item.metadata.title,kind:'knowledge',scope:snapshot.scope},{answer:snapshot.content,citations:snapshot.citations||[],scope:snapshot.scope})),knowledgeButton('删除收藏',async()=>{if(confirm('删除这条收藏？不会删除聊天原文和原分析报告。')){await knowledgeCall('delete',{item_id:id});knowledgeState.selected=null;target.replaceChildren(el('p','','收藏已删除'));await reloadKnowledge();}}));
  for(const ref of (snapshot.citations||[]).slice(0,8))actions.append(knowledgeButton(`查看原文 · ${ref.session_name||ref.username}`,()=>openCitation(ref)));
  target.append(actions);await reloadKnowledge();
}
$('knowledge-edit-form').onsubmit=async event=>{event.preventDefault();const epoch=knowledgeState.epoch;$('knowledge-edit-save').disabled=true;try{const metadata={title:$('knowledge-edit-title').value,tags:$('knowledge-edit-tags').value.split(/[,，、]/).map(t=>t.trim()).filter(Boolean),note:$('knowledge-edit-note').value};const item=await knowledgeCall('save',{item_id:knowledgeState.editing,source:knowledgeState.source,metadata});if(epoch!==knowledgeState.epoch)return;$('knowledge-edit-dialog').close();knowledgeStatus('已收藏，同一来源不会重复创建');await reloadKnowledge();if(dashboardState.page==='knowledge')await openKnowledgeItem(item.id);}catch(e){if(epoch===knowledgeState.epoch)$('knowledge-edit-error').textContent=e.message;}finally{$('knowledge-edit-save').disabled=false;}};
$('knowledge-edit-close').onclick=()=>{$('knowledge-edit-dialog').close();knowledgeState.editorVersion++;};
$('nav-knowledge').onclick=()=>{showWorkspace('knowledge');reloadKnowledge().catch(e=>knowledgeStatus(e.message));};$('knowledge-refresh').onclick=()=>reloadKnowledge().catch(e=>knowledgeStatus(e.message));
$('knowledge-search').oninput=()=>{clearTimeout(knowledgeSearchTimer);knowledgeSearchTimer=setTimeout(()=>reloadKnowledge().catch(e=>knowledgeStatus(e.message)),250);};$('knowledge-tag').onchange=()=>reloadKnowledge().catch(e=>knowledgeStatus(e.message));
window.addEventListener('wechat-connecting',()=>{knowledgeState.epoch++;knowledgeState.account=null;knowledgeState.selected=null;knowledgeState.source=null;$('knowledge-edit-dialog').close();$('knowledge-search').value='';$('knowledge-tag').value='';$('knowledge-list').replaceChildren();$('knowledge-detail').replaceChildren();knowledgeStatus('正在切换账号…');});
window.addEventListener('wechat-connected',event=>{knowledgeState.account=event.detail.account;if(dashboardState.page==='knowledge')reloadKnowledge().catch(e=>knowledgeStatus(e.message));});
if(connectedAccount)knowledgeState.account=connectedAccount;
