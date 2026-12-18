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
        for n,name in enumerate(['ChatLoom 产品讨论','本地模型学习群','文件传输助手']):
            chat_id=stable_id(a['id'],name);native=f'demo-chat-{n}'
            chats.append({'id':chat_id,'native_id':native,'account_id':a['id'],'name':name,'kind':'group' if n<2 else 'direct','pinned':n==0,'activity_time':1797552000-n,'order_value':1797552000-n,'unread':0,'summary':'欢迎使用聊知，数据来自演示适配器'})
            for i in range(36):
                text=['先把消息读取与AI分析解耦。','每个微信版本由独立适配器接入。','原文引用使用稳定消息ID。','任务中断后复用已保存的分段。'][i%4]
                messages.append({'id':stable_id(chat_id,i),'account_id':a['id'],'conversation_id':chat_id,'sender_id':f'demo-person-{i%3}','sender_name':['林舟','陈悦','我'][i%3],'sent_at':1797550000+i*30,'sequence':i,'kind':'文本','text':text,'presentation':{'kind':'text','text':text,'summary':text},'locator':{'provider':'demo','source_id':'demo','native_conversation':native,'shard':'demo','local_id':i,'generation':'1'}})
        yield {'conversations':chats,'messages':messages}
