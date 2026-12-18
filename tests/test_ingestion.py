"""验证独立子进程真实协议与异常恢复状态。"""
import asyncio,json
from chatloom.infrastructure.store import Store
from chatloom.ingestion.service import Ingestion

def test_demo_worker_to_mirror(tmp_path):
    async def run():
        store=Store(tmp_path);service=Ingestion(store,demo=True)
        accounts=await service.discover();assert len(accounts)==1
        job=service.start(accounts[0]['id'],30)
        await service.tasks[accounts[0]['id']]
        assert store.job(job['id'])['status']=='completed'
        assert len(store.conversations(accounts[0]['id']))==3
        assert len(store.query(accounts[0]['id'],limit=100)['items'])==100
        assert store.events(0)
        await service.close()
    asyncio.run(run())

def test_interrupted_job_recovered(tmp_path):
    store=Store(tmp_path)
    with store.app() as c:c.execute("INSERT INTO sync_jobs VALUES('test','account','running','{}',NULL,1,1)")
    recovered=Store(tmp_path)
    assert recovered.job('test')['status']=='interrupted'
