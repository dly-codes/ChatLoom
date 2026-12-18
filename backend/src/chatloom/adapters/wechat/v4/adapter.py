"""4.x源表结构只在此处出现；上层接收统一模型。"""
import hashlib,os,struct,time
from pathlib import Path
from chatloom.domain.models import Capabilities,SourceError
from chatloom.domain.identity import stable_id
from chatloom.adapters.wechat.detection import SUPPORTED_BUILDS,discover
from .normalization import normalize_content

class WeChatV4Source:
    adapter_id='wechat.windows.v4';capabilities=Capabilities()
    def accounts(self):return discover()
    def batches(self,descriptor,checkpoints,history_days):
        from .vendor_db import WeChatDB
        a=descriptor['account']
        if a['version'] not in SUPPORTED_BUILDS:raise SourceError('此客户端版本尚未注册适配，不能套用4.x解析器')
        if struct.calcsize('P')!=8:raise SourceError('微信读取要求64位Python')
        cache=Path(os.environ['CHATLOOM_WORKER_CACHE'])/a['id'];cache.mkdir(parents=True,exist_ok=True)
        db=WeChatDB(db_dir=descriptor['data_root'],account=a['native_id'],workdir=str(cache))
        if db.account!=a['native_id']:raise SourceError('实际读取账号不匹配')
        # 此查询也是当前 SessionTable 结构的兼容性校验，异常时停止，不回退到其他版本。
        sessions=db.get_sessions(limit=-1);names={}
        def name(user):
            if not user:return '未知发送者'
            if user not in names:names[user]=db.get_nickname(user)
            return names[user]
        generations={}
        for rel,path,_ in db._db_files:
            with open(path,'rb') as f:salt=f.read(16)
            generations[rel.replace(os.sep,'__')]=hashlib.sha256(salt).hexdigest()[:20]
        chats=[{'id':stable_id(a['id'],s['username']),'account_id':a['id'],'native_id':s['username'],'name':name(s['username']),'kind':'group' if s['username'].endswith('@chatroom') else 'direct','pinned':s.get('is_pinned',False),'activity_time':int(s.get('last_time') or 0),'order_value':int(s.get('sort_timestamp') or 0),'unread':int(s.get('unread') or 0),'summary':s.get('summary') or ''} for s in sessions]
        yield {'conversations':chats,'messages':[]}
        until=int(time.time())
        for chat in chats:
            cp=checkpoints.get(chat['native_id']);initial=until-history_days*86400 if history_days else 0
            # 回读一天以捕获近期内容变化；较早历史变更需手动扩大同步范围。
            start=max(0,int(cp['until'])-86400) if cp and cp.get('history_days')==history_days else max(0,initial)
            offset=0
            while True:
                rows=db.get_messages(chat['native_id'],limit=500,offset=offset,start_time=start,end_time=until)
                messages=[]
                for row in rows:
                    shard=row.get('shard') or '';generation=generations.get(shard)
                    if not generation:raise SourceError('无法确认消息来源分片，停止同步以防身份错误')
                    kind,content=normalize_content(row.get('content'),row.get('type'));sender=row.get('sender_username') or ''
                    messages.append({'id':stable_id(a['id'],chat['native_id'],shard,generation,row['local_id']),'account_id':a['id'],'conversation_id':chat['id'],'sender_id':stable_id(a['id'],sender) if sender else 'unknown','sender_name':name(sender),'sent_at':int(row['create_time'] or 0),'sequence':int(row['sort_seq'] or 0),'kind':kind,'text':content['summary'],'presentation':content,'locator':{'provider':'wechat','source_id':a['source_id'],'native_conversation':chat['native_id'],'shard':shard,'local_id':row['local_id'],'generation':generation}})
                offset+=len(rows)
                yield {'messages':messages,'conversation_name':chat['name'],'checkpoint':{'native_id':chat['native_id'],'until':until,'history_days':history_days} if len(rows)<500 else None}
                if len(rows)<500:break
