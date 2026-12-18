"""可重复、无真实聊天数据的演示适配器，用于离线验收契约。"""
from chatloom.domain.models import Capabilities
from chatloom.domain.identity import stable_id
class DemoSource:
    adapter_id='demo.v1';capabilities=Capabilities()
    def accounts(self):
        account={'id':stable_id('demo','account'),'native_id':'demo-user','display_name':'演示账号','source_id':'demo','adapter_id':self.adapter_id,'version':'1','online':True,'supported':True,'note':'人工构造的演示数据'}
        return [{'account':account,'descriptor':{'provider':'demo','account':account}}]
    def batches(self,descriptor,checkpoints,history_days):
        a=descriptor['account'];chats=[];messages=[]
        scenarios = {
            'ChatLoom 产品讨论': [
                '今天评审消息阅读、AI问答和看板的首版体验。', '林舟：加载时间长时必须明确显示进度，不能让用户误以为空列表。',
                '陈悦：我建议会话列表保留微信原顺序，AI分析区可以使用更大的阅读空间。', '大家讨论了设置入口、余额查询和模型连接测试。',
                '分歧：有人希望关闭窗口后退出，也有人需要托盘继续执行定时任务。', '决定：本轮先保留托盘，后续增加用户可配置的退出策略。',
                '待办：补充慢速读取、空数据、失败重试三种状态的演示。', '待办：把引用消息定位到完整聊天上下文，而不是只展示单条。',
                '陈悦分享：分析范围应该优先服从用户问题里的时间，而不是页面默认日期。', '林舟：追问应复用上一轮总结，只有询问最新进展时才读取新增消息。',
                '风险：如果把历史总结当成最新事实，可能遗漏后来撤回或修改的消息。', '结论：历史分析保存引用和截止时间，新增分析使用保守边界。',
            ],
            '本地模型学习群': [
                '本周分享本地模型部署经验：先确认显存，再选择量化版本。', '知识卡片：RAG 不是把所有文档塞进上下文，而是先检索再按需加载。',
                '小周：Embedding 召回要观察命中率，不能只看向量距离。', '阿宁：长文本总结可以分段，但分段之间要保留主题和证据。',
                '有人推荐用 7B 模型做分类，用更大模型做最终归纳。', '讨论了流式输出、工具调用和结构化 JSON 的兼容性。',
                '踩坑：部分 OpenAI 兼容服务不返回 usage，Token 监控只能标记为不完整。', '建议：测试连接只发送最小请求，不能携带真实聊天内容。',
                '知识分享：提示词中的范围、时间和引用规则应比角色描述更具体。', '分歧：是否需要向量数据库？当前分析记忆规模不大，先用 SQLite 主题检索。',
                '结论：先验证产品闭环，再根据数据量决定是否引入向量检索。', '行动项：记录每次模型请求耗时、输入输出 Token 和工具调用。',
            ],
            '文件传输助手': [
                '【热点】今天讨论新能源、利率和科技板块的市场消息。', '提醒：以下内容只是演示聊天，不是投资建议，也不代表实时行情。',
                '小周：某科技股盘中上涨 4.8%，成交量明显放大。', '阿宁：需要区分新闻带来的短期波动和公司的长期基本面。',
                '行情记录：示例指数 3120 点，数据时间为 14:30，可能存在延迟。', '有人转发了未经核实的政策截图，大家提醒先查看官方来源。',
                '讨论：热点新闻引用时要同时保留来源、发布时间和不确定性。', '风险：把聊天里的价格当成实时行情会导致错误判断。',
                '林舟：分析股票话题时，先提取事实，再列出观点和未知信息。', '结论：演示报告应明确数据截止时间，不生成买卖建议。',
                '闲聊：周末有人去看展，也有人讨论最近学会的咖啡冲煮方法。', '最后约定下周继续分享公开资料，未经核实的内容不进入知识收藏。',
            ],
        }
        for n,name in enumerate(scenarios):
            chat_id=stable_id(a['id'],name);native=f'demo-chat-{n}';scenario=scenarios[name]
            chats.append({'id':chat_id,'native_id':native,'account_id':a['id'],'name':name,'kind':'group' if n<2 else 'direct','pinned':n==0,'activity_time':1797552000-n,'order_value':1797552000-n,'unread':n+2,'summary':scenario[-1]})
            rows=(scenario*3)[:36]
            for i,text in enumerate(rows):
                sender=['林舟','陈悦','我'][i%3]
                messages.append({'id':stable_id(chat_id,i),'account_id':a['id'],'conversation_id':chat_id,'sender_id':f'demo-person-{i%3}','sender_name':sender,'sent_at':1797550000+i*300,'sequence':i,'kind':'文本','text':text,'presentation':{'kind':'text','text':text,'summary':text},'locator':{'provider':'demo','source_id':'demo','native_conversation':native,'shard':'demo','local_id':i,'generation':'1'}})
        yield {'conversations':chats,'messages':messages}
