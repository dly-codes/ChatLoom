"""离线契约测试：不读取个人微信数据。"""
from chatloom.infrastructure.store import Store
from chatloom.adapters.demo import DemoSource

def seeded(tmp_path):
    store=Store(tmp_path);source=DemoSource();account=source.accounts()[0];store.save_accounts([account]);batch=next(source.batches(account['descriptor'],{},30));store.ingest(account['account']['id'],batch);return store,account['account']['id'],batch

def test_idempotent_import_and_revision(tmp_path):
    store,account,batch=seeded(tmp_path);store.ingest(account,batch)
    with store.messages(account) as c:assert c.execute('SELECT COUNT(*) FROM messages').fetchone()[0]==108
    message=batch['messages'][0];message['text']='修订后的原文';store.ingest(account,{'messages':[message]})
    with store.messages(account) as c:assert c.execute('SELECT COUNT(*) FROM revisions WHERE message_id=?',(message['id'],)).fetchone()[0]==2

def test_pagination_search_and_context(tmp_path):
    store,account,batch=seeded(tmp_path);chat=batch['conversations'][0]['id'];first=store.query(account,chat,limit=10);second=store.query(account,chat,before=first['next_cursor'],limit=10)
    assert len(first['items'])==10 and not ({m['id'] for m in first['items']}&{m['id'] for m in second['items']})
    found=store.query(account,chat,query='适配器');assert found['items']
    window=store.context(account,first['items'][0]['id']);assert window['conversation_id']==chat

def test_atomic_checkpoint_and_account_isolation(tmp_path):
    import pytest
    from chatloom.infrastructure.store import stable_id
    store,account,batch=seeded(tmp_path)
    with pytest.raises(ValueError):store.ingest(account,{'messages':[{**batch['messages'][0],'account_id':'wrong'}],'checkpoint':{'native_id':'test','until':100}})
    assert not store.checkpoints(account)
    with pytest.raises(KeyError):store.message(stable_id('other'),batch['messages'][0]['id'])
