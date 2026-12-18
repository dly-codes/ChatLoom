"""未知微信消息类型必须保留正文并通过标准模型，不能阻断整批同步。"""
import sys,types
import pytest
from chatloom.adapters.wechat.v4.normalization import message_kind,normalize_content
from chatloom.adapters.wechat.v4.adapter import WeChatV4Source
from chatloom.adapters.demo import DemoSource
from chatloom.infrastructure.store import Store

@pytest.mark.parametrize('raw,expected',[(66,'未知消息（类型66）'),('66','未知消息（类型66）'),(1,'文本'),('图片','图片'),(None,'未知消息'),('', '未知消息'),(999999999,'未知消息（类型999999999）')])
def test_kind_is_always_readable_string(raw,expected):
    assert message_kind(raw)==expected
    kind,content=normalize_content('保留未知类型的正文',raw)
    assert isinstance(kind,str) and content['summary']=='保留未知类型的正文'
    assert content['source_type']==raw

def test_empty_unknown_message_has_placeholder():
    kind,content=normalize_content('',66)
    assert content['summary']=='[未知消息（类型66）]'

def test_adapter_batch_with_unknown_type_is_committed_atomically(tmp_path,monkeypatch):
    shard=tmp_path/'message_0.db';shard.write_bytes(b'1234567890123456')
    native='g@chatroom'
    class FakeDB:
        account='demo-user'
        _db_files=[('message_0.db',str(shard),0)]
        def __init__(self,**kwargs):pass
        def get_sessions(self,limit=-1):return [{'username':native,'last_time':1,'sort_timestamp':1}]
        def get_nickname(self,user):return '测试群' if user==native else '测试发送者'
        def get_messages(self,user,limit=500,offset=0,**kwargs):
            if offset:return []
            return [{'local_id':i+1,'type':raw,'content':'类型测试正文','sender_username':'person','create_time':1,'sort_seq':i+1,'shard':'message_0.db'} for i,raw in enumerate(['文本',66,'图片',None])]
    monkeypatch.setitem(sys.modules,'chatloom.adapters.wechat.v4.vendor_db',types.SimpleNamespace(WeChatDB=FakeDB))
    monkeypatch.setenv('CHATLOOM_WORKER_CACHE',str(tmp_path/'cache'))
    item=DemoSource().accounts()[0];item['account']['version']='4.2.1.11'
    descriptor={'account':item['account'],'data_root':str(tmp_path)}
    store=Store(tmp_path/'data');store.save_accounts([{'account':item['account'],'descriptor':descriptor}])
    for batch in WeChatV4Source().batches(descriptor,{},30):store.ingest(item['account']['id'],batch)
    result=store.query(item['account']['id'])['items']
    assert len(result)==4
    assert all(isinstance(message['kind'],str) for message in result)
    unknown=next(message for message in result if message['presentation']['source_type']==66)
    assert unknown['text']=='类型测试正文'
    assert store.checkpoints(item['account']['id'])[native]['until']>0
    # 再次同步仍然幂等，不会重复创建消息。
    for batch in WeChatV4Source().batches(descriptor,{},30):store.ingest(item['account']['id'],batch)
    assert len(store.query(item['account']['id'])['items'])==4
