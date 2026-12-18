"""验证新HTTP/WebSocket通信下的原AI流程，使用离线FunctionModel。"""
from decimal import Decimal
from fastapi.testclient import TestClient
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import FunctionModel,DeltaToolCall
from chatloom.api.server import create_app


def test_streaming_tools_evidence_history_and_collection_without_mirror(tmp_path):
    app=create_app(tmp_path,'t'*64,demo=True)
    async def stream(messages,info):
        returned={p.tool_name:p.content for m in messages for p in m.parts if isinstance(p,ToolReturnPart)}
        for name,args in [('get_analysis_scope','{}'),('select_time_range','{"source":"reference"}'),('get_conversation_batch','{}')]:
            if name not in returned:
                yield {0:DeltaToolCall(name=name,json_args=args)}
                return
        citation=returned['get_conversation_batch']['rows'][0][0]
        yield '已核实群内讨论，建议保留版本适配边界。 [W:'+citation+']'
    app.state.assistant.model=FunctionModel(stream_function=stream)
    headers={'Authorization':'Bearer '+'t'*64}
    with TestClient(app) as client:
        client.headers.update(headers)
        startup=client.post('/read',json={'method':'startup','params':{}}).json()
        account=startup['info']['account']
        chats=client.post('/read',json={'method':'sessions','params':{}}).json()
        user=chats[0]['username']
        with client.websocket_connect('/events',headers=headers) as ws:
            ws.send_json({'after':0})
            accepted=client.post('/ai',json={'method':'ask','params':{'question':'总结这个群的讨论','scope':{'account':account,'session_usernames':[user]}}})
            assert accepted.status_code==200,accepted.text
            run=accepted.json();events=[]
            for _ in range(150):
                event=ws.receive_json()
                if event['event_type']=='assistant.event':
                    payload=event['payload'];events.append(payload)
                    if payload.get('run_id')==run['run_id'] and payload['event'] in ('run_completed','run_failed','run_incomplete'):break
            assert any(e['event']=='text_delta' for e in events)
            assert any(e['event']=='run_completed' for e in events),events
            assert any(e['event']=='model_call' for e in events)
        history=client.post('/ai',json={'method':'conversation','params':{'account':account,'conversation_id':run['conversation_id']}}).json()
        report=history['runs'][0]
        assert report['status']=='completed' and report['citations']
        ref=report['citations'][0]
        context=client.post('/read',json={'method':'message_reference','params':ref})
        assert context.status_code==200 and context.json()['messages']
        saved=client.post('/ai',json={'method':'knowledge_save','params':{'account':account,'source':{'kind':'ai','run_id':run['run_id']},'metadata':{'title':'版本适配经验','tags':['架构'],'note':'核实后收藏'}}})
        assert saved.status_code==200,saved.text
        assert saved.json()['snapshot']['citations'][0]['account']==account
    assert not list(tmp_path.rglob('messages.sqlite'))
    assert not (tmp_path/'accounts').exists()


def test_balance_decimal_remains_precise_string(tmp_path,monkeypatch):
    from chatloom.ai import balance
    async def query(settings):return {'balance':Decimal('0.12345678901234567890')}
    monkeypatch.setattr(balance,'query_balance',query)
    app=create_app(tmp_path,'t'*64,demo=True)
    with TestClient(app) as client:
        response=client.post('/ai',headers={'Authorization':'Bearer '+'t'*64},json={'method':'balance','params':{}})
        assert response.status_code==200
        assert response.json()['balance']=='0.12345678901234567890'

def test_default_storage_does_not_open_old_project(tmp_path,monkeypatch):
    from chatloom.ai.repository import Repository
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path))
    monkeypatch.setenv('WECHAT_AI_DATA_DIR',str(tmp_path/'old-project'))
    monkeypatch.delenv('CHATLOOM_AI_DATA_DIR',raising=False)
    monkeypatch.delenv('CHATLOOM_DATA_DIR',raising=False)
    repo=Repository()
    assert repo.directory==tmp_path/'ChatLoom'/'assistant'
    assert not (tmp_path/'old-project').exists()
