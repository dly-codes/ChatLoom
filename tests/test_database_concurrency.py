"""真实SQLite写事务期间，查询不得再触发建表、写水位或切换日志模式。"""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from chatloom.infrastructure.store import Store
from chatloom.adapters.demo import DemoSource
from chatloom.api.server import create_app


def seeded(path):
    store=Store(path);source=DemoSource();item=source.accounts()[0]
    store.save_accounts([item]);batch=next(source.batches(item['descriptor'],{},30))
    store.ingest(item['account']['id'],batch)
    return store,item['account']['id'],batch

@pytest.mark.parametrize('cold_reader',[False,True])
def test_reads_continue_while_writer_transaction_is_open(tmp_path,cold_reader):
    writer,account,batch=seeded(tmp_path)
    reader=Store(tmp_path) if cold_reader else writer
    with writer.messages(account) as connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('UPDATE messages SET revision=revision WHERE id=?',(batch['messages'][0]['id'],))
        pool=ThreadPoolExecutor(max_workers=1)
        future=pool.submit(lambda:(reader.conversations(account),reader.query(account,limit=10)))
        try:
            chats,page=future.result(timeout=2)
            assert len(chats)==3 and len(page['items'])==10
        finally:
            connection.rollback()
            pool.shutdown(wait=True)


def test_read_connections_issue_no_schema_or_journal_writes(tmp_path,monkeypatch):
    from contextlib import contextmanager
    store,account,_=seeded(tmp_path)
    # 新Store也必须识别已有版本，不能依赖进程内热缓存来规避DDL。
    reader=Store(tmp_path);original=reader.connect;statements=[]
    @contextmanager
    def traced(path):
        with original(path) as connection:
            connection.set_trace_callback(statements.append)
            yield connection
    monkeypatch.setattr(reader,'connect',traced)
    reader.conversations(account);reader.query(account,limit=5)
    forbidden=('CREATE ','INSERT ','UPDATE ','DELETE ','PRAGMA JOURNAL_MODE')
    assert not [sql for sql in statements if sql.strip().upper().startswith(forbidden)]



def test_failed_database_initialization_can_be_retried(tmp_path,monkeypatch):
    store,account,_=seeded(tmp_path)
    reader=Store(tmp_path);original=reader.connect;attempts=0
    from contextlib import contextmanager
    @contextmanager
    def flaky(path):
        nonlocal attempts
        if str(path).endswith('messages.sqlite'):
            attempts+=1
            if attempts==1:raise sqlite3.OperationalError('database is locked')
        with original(path) as connection:yield connection
    monkeypatch.setattr(reader,'connect',flaky)
    with pytest.raises(sqlite3.OperationalError):reader.conversations(account)
    assert len(reader.conversations(account))==3
