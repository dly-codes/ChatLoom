"""模型服务异常不能将响应正文、内部推理或密钥暴露到错误提示。"""
import asyncio
import json

import pytest
from pydantic_ai.exceptions import ContentFilterError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import TextPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel, FunctionStreamedResponse

from chatloom.adapters.demo_reader import DemoReader
from chatloom.ai.errors import CONTENT_FILTER_MESSAGE, MODEL_RESPONSE_MESSAGE, public_model_error
from chatloom.ai.models import AnalysisScope, AskRequest
from chatloom.ai.repository import Repository
from chatloom.ai.service import AIService

PRIVATE = 'ARTIFICIAL_PROVIDER_RESPONSE_NOT_FOR_DISPLAY'


@pytest.mark.parametrize('read_first', [False, True])
@pytest.mark.parametrize('mode', ['filter_error', 'http_error', 'filter_text'])
def test_model_error_is_safe_and_not_automatically_retried(tmp_path, monkeypatch, read_first, mode):
    async def exercise():
        repo = Repository(tmp_path); reader = DemoReader(); events = []; calls = []
        monkeypatch.setattr(repo, 'get_settings', lambda reveal=False: {
            'model': 'fixture', 'base_url': 'http://fixture.invalid/v1', 'api_key': 'fixture-secret',
            'token_limit': 120000, 'request_limit': 20, 'tool_limit': 40})
        if mode == 'filter_text':
            original = FunctionStreamedResponse.get
            def filtered(self):
                response = original(self)
                if any(isinstance(part, TextPart) for part in response.parts):
                    response.finish_reason = 'content_filter'
                return response
            monkeypatch.setattr(FunctionStreamedResponse, 'get', filtered)

        async def stream(messages, info):
            calls.append(1)
            returned = {p.tool_name: p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart)}
            if read_first or mode == 'filter_text':
                for name, args in [('get_analysis_scope', {}), ('select_time_range', {'source': 'reference'}),
                                   ('get_conversation_batch', {})]:
                    if name not in returned:
                        yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}
                        return
            if mode == 'http_error':
                raise ModelHTTPError(429, 'fixture', body={'details': PRIVATE, 'key': 'fixture-secret'})
            if mode == 'filter_error':
                raise ContentFilterError('Content filter triggered', body=PRIVATE + ' fixture-secret')
            yield '人工部分结果，服务终止后不能标成已完成。'

        service = AIService(events.append, repo, FunctionModel(stream_function=stream), lambda account: reader)
        scope = {'account': reader.account, 'session_usernames': [reader.chats[0]['username']]}
        accepted = await service.dispatch('ask', {'question': '总结人工演示材料', 'scope': scope})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'failed' and not report['can_resume']
        if mode == 'http_error':
            assert 'HTTP 429' in report['error']
        else:
            assert report['error'] == CONTENT_FILTER_MESSAGE
        assert PRIVATE not in json.dumps(events) and 'fixture-secret' not in json.dumps(events)
        with repo.connection() as conn:
            stored = conn.execute('SELECT error FROM runs WHERE id=?', (accepted['run_id'],)).fetchone()[0]
            assert PRIVATE not in stored and 'fixture-secret' not in stored
            assert conn.execute('SELECT 1 FROM run_checkpoints WHERE run_id=?', (accepted['run_id'],)).fetchone()
        expected_calls = 4 if read_first or mode == 'filter_text' else 1
        assert len(calls) == expected_calls
        assert any(e['event'] == 'run_failed' for e in events)
        await service.close()
    asyncio.run(exercise())


def test_legacy_content_filter_error_is_sanitized_on_read(tmp_path):
    repo = Repository(tmp_path)
    cid, rid = repo.start_run(AskRequest(question='人工测试', scope=AnalysisScope(
        account='fixture', session_usernames=['test'])), 'fixture')
    raw = 'Content filter triggered. Finish reason: content_filter, body: ' + PRIVATE
    repo.progress(rid, status='failed', error=raw)
    report = repo.conversation(cid, 'fixture')['runs'][0]
    assert report['error'] == CONTENT_FILTER_MESSAGE
    with repo.connection() as conn:
        assert conn.execute('SELECT error FROM runs WHERE id=?', (rid,)).fetchone()[0] == raw


def test_unexpected_response_body_is_not_a_public_error():
    assert public_model_error(UnexpectedModelBehavior('provider detail', body=PRIVATE)) == MODEL_RESPONSE_MESSAGE
