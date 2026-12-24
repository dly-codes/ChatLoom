"""普通问答触限后增加预算、恢复已读证据与历史进度的离线验证。"""
import asyncio
import json

import pytest
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel, FunctionStreamedResponse

from chatloom.ai.repository import Repository
from chatloom.ai.service import AIService
from chatloom.ai.models import AskRequest, AnalysisScope


class Reader:
    account = 'fixture'

    def __init__(self):
        self.offsets = []

    def get_sessions(self, limit=-1):
        return [{'username': 'group@chatroom'}]

    def get_nickname(self, user):
        return '测试群'

    def get_messages(self, user, limit, offset, start_time=None, end_time=None):
        self.offsets.append(offset)
        assert (start_time, end_time) == (100, 900)
        rows = [{'local_id': i, 'shard': 'demo', 'type': '文本', 'content': '人工测试材料。' * 35,
                 'create_time': 800-i, 'sender_username': 'person'} for i in range(300)]
        return rows[offset:offset+limit]

    def get_message_stats(self, *args):
        return {'count': 300}


def configure(repo, monkeypatch):
    original = FunctionStreamedResponse.__post_init__

    def measured(self):
        original(self)
        self._usage.input_tokens = 500

    monkeypatch.setattr(FunctionStreamedResponse, '__post_init__', measured)
    settings = {'model': 'test', 'base_url': 'http://fixture.invalid/v1', 'api_key': 'fixture',
                'token_limit': 1600, 'request_limit': 20, 'tool_limit': 40}
    monkeypatch.setattr(repo, 'get_settings', lambda reveal=False: dict(settings))
    return settings


async def stream(messages, info):
    returned = [(p.tool_name, p.content) for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
    results = dict(returned)
    for name, args in [('get_analysis_scope', {}), ('select_time_range', {'source': 'reference'})]:
        if name not in results:
            yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}
            return
    batches = [r for name, r in returned if name == 'get_conversation_batch' and not r.get('already_read')]
    if not batches or batches[-1]['has_more']:
        offset = batches[-1]['next_offset'] if batches else 0
        yield {0: DeltaToolCall(name='get_conversation_batch', json_args=json.dumps({'offset': offset}))}
        return
    assert sum(batch['returned'] for batch in batches) == 300
    yield '已完成全部人工材料的总结。[W:' + batches[0]['rows'][0][0] + ']'


@pytest.mark.parametrize('legacy', [False, True])
def test_resume_extends_budget_without_repeating_reads(tmp_path, monkeypatch, legacy):
    async def exercise():
        repo = Repository(tmp_path); settings = configure(repo, monkeypatch)
        reader = Reader(); events = []
        service = AIService(events.append, repo, FunctionModel(stream_function=stream), lambda account: reader)
        scope = {'account': 'fixture', 'session_usernames': ['group@chatroom'], 'start_time': 100, 'end_time': 900}
        result = await service.dispatch('ask', {'question': '查询测试材料', 'scope': scope})
        await service.active
        report = repo.conversation(result['conversation_id'], 'fixture')['runs'][0]
        assert report['status'] == 'incomplete' and report['can_resume']
        assert report['coverage']['read_messages'] > 0
        assert reader.offsets == [0]
        previous_tokens = report['usage']['input_tokens'] + report['usage']['output_tokens']
        if legacy:
            with repo.connection() as conn:
                conn.execute('DELETE FROM run_checkpoints WHERE run_id=?', (result['run_id'],))
        # 模拟退出后再打开历史；数据库中的工具结果和进度足以续跑。
        await service.close()
        repo = Repository(tmp_path); settings = configure_settings(repo, monkeypatch, settings)
        service = AIService(events.append, repo, FunctionModel(stream_function=stream), lambda account: reader)
        for _ in range(5):
            resumed = await service.dispatch('resume', {'account': 'fixture', 'run_id': result['run_id'], 'scope': scope})
            assert resumed['run_id'] == result['run_id']
            assert resumed['limits']['tokens'] >= previous_tokens + settings['token_limit']
            with pytest.raises(ValueError, match='当前有 AI 任务'):
                await service.dispatch('resume', {'account': 'fixture', 'run_id': result['run_id'], 'scope': scope})
            await service.active
            report = repo.conversation(result['conversation_id'], 'fixture')['runs'][0]
            tokens = report['usage']['input_tokens'] + report['usage']['output_tokens']
            assert tokens > previous_tokens
            previous_tokens = tokens
            if report['status'] == 'completed':
                break
            assert report['status'] == 'incomplete', report['error']
        assert report['status'] == 'completed', report['error']
        assert not report['can_resume']
        assert len(reader.offsets) == len(set(reader.offsets)), reader.offsets
        assert report['coverage']['read_messages'] == 300
        assert report['citations'] and report['time_range']['start_time'] == 100
        assert len(repo.conversation(result['conversation_id'], 'fixture')['runs']) == 1
        assert any(e['event'] == 'run_resumed' for e in events)
        calls = report['model_calls']
        assert len({c['sequence'] for c in calls}) == len(calls)
        with repo.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM tool_calls WHERE run_id=? AND tool='select_time_range'", (result['run_id'],)).fetchone()[0] == 1
        await service.close()
    asyncio.run(exercise())


def configure_settings(repo, monkeypatch, settings):
    monkeypatch.setattr(repo, 'get_settings', lambda reveal=False: dict(settings))
    return settings


def test_resume_checks_account_scope_and_model(tmp_path, monkeypatch):
    async def exercise():
        repo = Repository(tmp_path); settings = configure(repo, monkeypatch)
        service = AIService(lambda event: None, repo, FunctionModel(stream_function=stream), lambda account: Reader())
        scope = {'account': 'fixture', 'session_usernames': ['group@chatroom'], 'start_time': 100, 'end_time': 900}
        accepted = await service.dispatch('ask', {'question': '查询', 'scope': scope})
        await service.active
        params = {'account': 'fixture', 'run_id': accepted['run_id'], 'scope': scope}
        with pytest.raises(ValueError, match='不属于当前微信账号'):
            await service.dispatch('resume', {**params, 'account': 'other'})
        with pytest.raises(ValueError, match='范围已变化'):
            await service.dispatch('resume', {**params, 'scope': {**scope, 'end_time': 901}})
        settings['base_url'] = 'http://other.invalid/v1'
        with pytest.raises(ValueError, match='模型或 API 地址已改变'):
            await service.dispatch('resume', params)
        assert service.active.done()
        await service.close()
    asyncio.run(exercise())


def test_failed_time_tool_reports_specific_reason(tmp_path, monkeypatch):
    async def exercise():
        repo = Repository(tmp_path); configure(repo, monkeypatch)
        async def wrong_time(messages, info):
            yield {0: DeltaToolCall(name='select_time_range', json_args=json.dumps(
                {'source': 'incremental', 'user_expression': '继续总结'}))}
        service = AIService(lambda event: None, repo, FunctionModel(stream_function=wrong_time), lambda account: Reader())
        monkeypatch.setattr(repo, 'get_settings', lambda reveal=False: {
            'model': 'test', 'base_url': 'http://fixture.invalid/v1', 'api_key': 'fixture',
            'token_limit': 120000, 'request_limit': 20, 'tool_limit': 40})
        scope = {'account': 'fixture', 'session_usernames': ['group@chatroom'], 'start_time': 100, 'end_time': 900}
        cid, rid = repo.start_run(AskRequest(question='旧分析', scope=AnalysisScope.model_validate(scope)), 'test')
        repo.progress(rid, status='completed', answer='人工历史分析')
        repo.time_range(rid, {'source': 'reference', 'start_time': 100, 'end_time': 900})
        accepted = await service.dispatch('ask', {'question': '继续总结', 'scope': scope, 'conversation_id': cid})
        await service.active
        report = repo.conversation(accepted['conversation_id'], 'fixture')['runs'][-1]
        assert report['status'] == 'incomplete'
        assert '增量读取必须逐字引用当前问题的更新要求' in report['error']
        assert '继续分析' in report['error']
        assert report['usage']['input_tokens'] < 120000
        await service.close()
    asyncio.run(exercise())
