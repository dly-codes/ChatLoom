// 来源：已验证工作区 desktop/preload.js；ChatLoom迁移修改：通信与数据端口，功能契约保留。
const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('chatloom',{
 request:(path,options)=>ipcRenderer.invoke('api:request',path,options),
 onEvent:listener=>{const handler=(_event,data)=>listener(data);ipcRenderer.on('api:event',handler);return()=>ipcRenderer.removeListener('api:event',handler);}
});


contextBridge.exposeInMainWorld('wechat', {
  openExternal: url => ipcRenderer.invoke('wechat:open-external', url),
  accounts: () => ipcRenderer.invoke('wechat:read', 'accounts', {}),
  startup: preferred_account => ipcRenderer.invoke('wechat:read', 'startup', { preferred_account }),
  connect: account => ipcRenderer.invoke('wechat:read', 'connect', { account }),
  sessions: () => ipcRenderer.invoke('wechat:read', 'sessions', {}),
  messages: (username, offset) => ipcRenderer.invoke('wechat:read', 'messages', { username, offset }),
  media: (username, local_id, shard, kind) => ipcRenderer.invoke('wechat:read', 'media', { username, local_id, shard, kind }),
  messageReference: ref => ipcRenderer.invoke('wechat:read', 'message_reference', ref),
  dashboard: {
    groups: () => ipcRenderer.invoke('wechat:read', 'dashboard_groups', {}),
    stats: params => ipcRenderer.invoke('wechat:read', 'dashboard_stats', params),
    follows: account => ipcRenderer.invoke('wechat:ai', 'dashboard_follows', { account }),
    saveFollows: (account, usernames) => ipcRenderer.invoke('wechat:ai', 'dashboard_follow', { account, usernames }),
    state: params => ipcRenderer.invoke('wechat:ai', 'dashboard_state', params),
    generate: params => ipcRenderer.invoke('wechat:ai', 'dashboard_generate', params),
    job: (account, job_id) => ipcRenderer.invoke('wechat:ai', 'dashboard_job', { account, job_id })
  },
  knowledge: {
    call: (method, params) => ipcRenderer.invoke('wechat:ai', `knowledge_${method}`, params)
  },
  briefing: {
    state: params => ipcRenderer.invoke('wechat:ai', 'briefing_state', params),
    read: params => ipcRenderer.invoke('wechat:ai', 'briefing_read', params)
  },
  tasks: {
    call: (method, params) => ipcRenderer.invoke('wechat:ai', `tasks_${method}`, params)
  },
  ai: {
    copy: text => ipcRenderer.invoke('wechat:ai-copy', text),
    testConnection: data => ipcRenderer.invoke('wechat:ai', 'test_connection', data),
    settings: () => ipcRenderer.invoke('wechat:ai', 'settings', {}),
    balance: () => ipcRenderer.invoke('wechat:ai', 'balance', {}),
    saveSettings: data => ipcRenderer.invoke('wechat:ai', 'save_settings', data),
    conversations: account => ipcRenderer.invoke('wechat:ai', 'conversations', { account }),
    conversation: (account, conversation_id) => ipcRenderer.invoke('wechat:ai', 'conversation', { account, conversation_id }),
    renameConversation: (account, conversation_id, title) => ipcRenderer.invoke('wechat:ai', 'rename_conversation', { account, conversation_id, title }),
    ask: request => ipcRenderer.invoke('wechat:ai', 'ask', request),
    resume: params => ipcRenderer.invoke('wechat:ai', 'resume', params),
    cancel: run_id => ipcRenderer.invoke('wechat:ai', 'cancel', { run_id }),
    onEvent: listener => {
      const handler = (_event, data) => listener(data);
      ipcRenderer.on('wechat:ai-event', handler);
      return () => ipcRenderer.removeListener('wechat:ai-event', handler);
    }
  }
});
