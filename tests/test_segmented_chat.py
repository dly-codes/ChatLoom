"""普通大范围总结分段隔离、覆盖统计、预算续跑和服务商失败的离线验证。"""
import asyncio
import hashlib
import json
import re
from contextlib import asynccontextmanager

import pytest
from pydantic_ai.exceptions import ContentFilterError
from pydantic_ai import Agent
from pydantic_ai.messages import UserPromptPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel, FunctionStreamedResponse

from chatloom.ai.errors import CONTENT_FILTER_MESSAGE
from chatloom.ai.repository import Repository
from chatloom.ai.segmented_chat import load_plan
from chatloom.ai.service import AIService
from chatloom.ai.memory import available_memories
from chatloom.ai.models import AnalysisScope, AskRequest
from chatloom.ai.tools import ToolContext
from chatloom.ai import segmented_chat


class Reader:
    account = 'fixture'

    def __init__(self):
        self.reads = []
        self.long_text = 'RAW_FIXTURE_LONG_MESSAGE_' + '长文本人工证据。' * 1500

    def get_sessions(self, limit=-1):
        return [{'username': 'test-group'}]

    def get_nickname(self, user):
        return '人工测试群'

    def get_message_stats(self, *args):
        return {'count': 620}

    def get_messages(self, user, limit, offset, start_time=None, end_time=None):
        assert (start_time, end_time) == (100, 1000)
        self.reads.append(offset)
        rows = [{'local_id': index, 'shard': 'demo', 'type': '文本', 'create_time': 900-index,
                 'sender_username': 'fixture-person', 'content': self.long_text if index == 0
                 else 'RAW_FIXTURE_MESSAGE_' + str(index) + '。人工材料。' * 18} for index in range(620)]
        return rows[offset:offset+limit]


def settings(repo, monkeypatch):
    value = {'model': 'fixture', 'base_url': 'http://fixture.invalid/v1', 'api_key': 'fixture',
             'token_limit': 50000, 'request_limit': 30, 'tool_limit': 40, 'summary_concurrency': 1}
    monkeypatch.setattr(repo, 'get_settings', lambda reveal=False: dict(value))
    return value


def model_stream(payloads, fail=False):
    async def stream(messages, info):
        parts = [p for m in messages for p in m.parts if isinstance(p, UserPromptPart)]
        try:
            payload = json.loads(parts[-1].content)
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict) and 'goal' in payload:
            # 各分段使用独立上下文；汇总仅接收分析结果，不携带任何原文批次。
            assert len(parts) == 1
            assert not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)
            assert 'get_conversation_batch' not in (info.instructions or '')
            assert 'select_time_range' not in (info.instructions or '')
            payloads.append(payload)
            if fail and len(payloads) == 2:
                raise ContentFilterError('Content filter triggered', body='PRIVATE_FIXTURE_PROVIDER_BODY')
            if 'messages' in payload:
                assert len(payload['messages']) <= 200
                assert all(len(entry['text']) <= 4000 for entry in payload['messages'])
                refs = list(dict.fromkeys(entry['id'] for entry in payload['messages']))
            else:
                assert len(payload['sections']) <= 3
                assert 'RAW_FIXTURE' not in json.dumps(payload)
                refs = re.findall(r'\[W:([a-z0-9]+)\]', json.dumps(payload))
            marker = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:8]
            yield '已整理本段的人工证据与结论。' + marker + ''.join('[W:' + ref + ']' for ref in refs[:3])
            return
        returned = {p.tool_name: p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart)}
        for name, args in [('get_analysis_scope', {}), ('select_time_range', {'source': 'reference'})]:
            if name not in returned:
                yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}
                return
        raise AssertionError('大范围总结应在确定时间后自动转入分段流程')
    return stream


def test_large_summary_resumes_completed_segments_after_restart(tmp_path, monkeypatch):
    async def exercise():
        original = FunctionStreamedResponse.__post_init__
        def measured(self):
            original(self); self._usage.input_tokens = 5000
        monkeypatch.setattr(FunctionStreamedResponse, '__post_init__', measured)
        reader = Reader(); payloads = []; events = []
        repo = Repository(tmp_path); settings(repo, monkeypatch)
        service = AIService(events.append, repo, FunctionModel(stream_function=model_stream(payloads)), lambda account: reader)
        scope = {'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}
        accepted = await service.dispatch('ask', {'question': '总结这段时间的聊天', 'scope': scope})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'incomplete', report['error']
        assert report['coverage']['mode'] == 'segmented'
        assert report['coverage']['done'] > 0 and report['can_resume']
        assert report['answer'] == '' and report['citations'] == []
        assert reader.reads == [0, 500]
        plan = load_plan(repo, accepted['run_id'])
        all_parts = [m for node in plan['nodes'] if node['kind'] == 'extract' for m in node['messages']]
        assert ''.join(m['text'] for m in all_parts if m['id'] == all_parts[0]['id']) == reader.long_text
        assert len({m['id'] for m in all_parts}) == 620
        await service.close()
        repo = Repository(tmp_path); settings(repo, monkeypatch)
        service = AIService(events.append, repo, FunctionModel(stream_function=model_stream(payloads)), lambda account: reader)
        for _ in range(5):
            await service.dispatch('resume', {'account': reader.account, 'run_id': accepted['run_id'], 'scope': scope})
            await service.active
            report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
            if report['status'] == 'completed':
                break
            assert report['status'] == 'incomplete', report['error']
        assert report['status'] == 'completed', report['error']
        assert report['coverage']['read_messages'] == 620
        assert report['coverage']['done'] == report['coverage']['total']
        assert report['citations'] and not report['can_resume']
        assert report['answer']
        assert all(not e['answer'] and not e['citations'] for e in events if e['event'] == 'analysis_progress')
        assert sum(e['event'] == 'run_completed' for e in events) == 1
        assert not any(e['event'] == 'text_delta' for e in events)
        assert available_memories(repo, accepted['conversation_id'], reader.account,
                                  AnalysisScope.model_validate(scope))[0]['run_id'] == accepted['run_id']
        assert reader.reads == [0, 500]
        keys = [hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest() for p in payloads]
        assert len(keys) == len(set(keys)), '续跑不能再次调用已完成节点'
        assert not list(tmp_path.rglob('messages.sqlite'))
        assert any(e['event'] == 'analysis_progress' for e in events)
        with repo.connection() as conn:
            calls = [row[0] for row in conn.execute('SELECT tool FROM tool_calls WHERE run_id=?', (accepted['run_id'],))]
        assert calls.count('select_time_range') == 1 and 'get_conversation_batch' not in calls
        await service.close()
    asyncio.run(exercise())


def test_multi_chat_summary_keeps_distinct_sources(tmp_path, monkeypatch):
    class MultiReader(Reader):
        def get_sessions(self, limit=-1):
            return [{'username': 'group-a'}, {'username': 'group-b'}]
        def get_message_stats(self, *args):
            return {'count': 310}
        def get_messages(self, user, limit, offset, start_time=None, end_time=None):
            rows = super().get_messages(user, min(limit, 310-offset), offset, start_time, end_time)
            if offset == 0:
                rows[1]['type'] = '图片'
            return rows
    async def exercise():
        reader = MultiReader(); payloads = []; repo = Repository(tmp_path); settings(repo, monkeypatch)
        service = AIService(lambda event: None, repo, FunctionModel(stream_function=model_stream(payloads)), lambda account: reader)
        accepted = await service.dispatch('ask', {'question': '总结两个聊天的讨论', 'scope': {
            'account': reader.account, 'all_sessions': True, 'start_time': 100, 'end_time': 1000}})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'completed', report['error']
        assert report['coverage']['read_messages'] == 620
        assert report['coverage']['queried_chats'] == 2 and report['coverage']['media_messages'] == 2
        plan = load_plan(repo, accepted['run_id'])
        assert {g['username'] for g in plan['groups']} == {'group-a', 'group-b'}
        assert plan['nodes'][-1]['label'] == '跨聊天综合分析'
        await service.close()
    asyncio.run(exercise())


def test_segment_filter_preserves_done_nodes_without_retry(tmp_path, monkeypatch):
    async def exercise():
        reader = Reader(); payloads = []; events = []
        repo = Repository(tmp_path); settings(repo, monkeypatch)
        service = AIService(events.append, repo, FunctionModel(stream_function=model_stream(payloads, True)), lambda account: reader)
        accepted = await service.dispatch('ask', {'question': '总结聊天内容', 'scope': {
            'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'failed' and report['error'] == CONTENT_FILTER_MESSAGE
        assert not report['can_resume'] and report['coverage']['done'] == 1
        assert report['answer'] == '' and report['citations'] == []
        assert len(payloads) == 2
        assert 'PRIVATE_FIXTURE_PROVIDER_BODY' not in json.dumps(report)
        assert any(n.get('answer') for n in load_plan(repo, accepted['run_id'])['nodes'])
        await service.close()
    asyncio.run(exercise())


def test_old_partial_segment_reports_are_hidden_without_deleting_checkpoints(tmp_path):
    repo = Repository(tmp_path)
    scope = AnalysisScope(account='fixture', session_usernames=['test-group'])
    cid, rid = repo.start_run(AskRequest(question='总结', scope=scope), 'fixture')
    repo.progress(rid, status='incomplete', answer='旧版拼接的分段中间稿')
    repo.read_coverage(rid, {'mode': 'segmented', 'done': 1, 'total': 3})
    assert repo.conversation(cid, 'fixture')['runs'][0]['answer'] == ''
    with repo.connection() as conn:
        assert conn.execute('SELECT answer FROM runs WHERE id=?', (rid,)).fetchone()[0] == '旧版拼接的分段中间稿'
    repo.progress(rid, status='completed', answer='完整最终报告')
    assert repo.conversation(cid, 'fixture')['runs'][0]['answer'] == '完整最终报告'


def test_all_ready_requests_ignore_legacy_cap_and_keep_final_report(tmp_path, monkeypatch):
    async def exercise():
        reader = Reader(); payloads = []; events = []; repo = Repository(tmp_path)
        config = settings(repo, monkeypatch); config['token_limit'] = 400000
        base_stream = model_stream(payloads); active = peak = 0
        async def parallel_stream(messages, info):
            nonlocal active, peak
            prompts = [p for m in messages for p in m.parts if isinstance(p, UserPromptPart)]
            try:
                payload = json.loads(prompts[-1].content)
            except (ValueError, TypeError):
                payload = None
            independent = isinstance(payload, dict) and 'goal' in payload
            if independent:
                active += 1; peak = max(peak, active)
                if 'messages' in payload:
                    assert len(payload['background']) <= 5
                    assert sum(len(entry['text']) for entry in payload['background']) <= 2000
                    assert all(entry['context_only'] and re.fullmatch(r'r\d+', entry['id']) for entry in payload['background'])
            try:
                if independent:
                    await asyncio.sleep(0.03)
                async for part in base_stream(messages, info):
                    yield part
            finally:
                if independent:
                    active -= 1
        service = AIService(events.append, repo, FunctionModel(stream_function=parallel_stream), lambda account: reader)
        accepted = await service.dispatch('ask', {'question': '总结聊天内容', 'scope': {
            'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'completed', report['error']
        expected = sum(node['kind'] == 'extract' for node in load_plan(repo, accepted['run_id'])['nodes'])
        assert peak == expected and peak > 4 and active == 0
        assert report['coverage']['dispatch_mode'] == 'budget_and_dependencies'
        assert report['coverage']['active_requests'] == 0 and 'concurrency_limit' not in report['coverage']
        assert report['coverage']['reserved_tokens'] == 0 and report['coverage']['read_messages'] == 620
        calls = report['model_calls']
        assert [call['sequence'] for call in calls] == list(range(1, len(calls)+1))
        assert report['usage']['input_tokens'] == sum(call['input_tokens'] for call in calls)
        assert report['usage']['output_tokens'] == sum(call['output_tokens'] for call in calls)
        assert max(e['coverage']['active_requests'] for e in events if e['event'] == 'analysis_progress') == expected
        assert all(call['started_at'] <= call['finished_at'] for call in calls if 'node_id' in call)
        assert all(not e['answer'] for e in events if e['event'] == 'analysis_progress')
        assert report['answer'] and report['citations'] and reader.reads == [0, 500]
        await service.close()
    asyncio.run(exercise())


def test_cancel_stops_all_budget_admitted_requests(tmp_path, monkeypatch):
    async def exercise():
        reader = Reader(); repo = Repository(tmp_path); config = settings(repo, monkeypatch)
        config.update(summary_concurrency=4, token_limit=400000)
        base_stream = model_stream([]); all_started = asyncio.Event(); active = 0; started = 0; target = 0
        async def blocked_stream(messages, info):
            nonlocal active, started, target
            prompts = [p for m in messages for p in m.parts if isinstance(p, UserPromptPart)]
            try:
                payload = json.loads(prompts[-1].content)
            except (ValueError, TypeError):
                payload = None
            if isinstance(payload, dict) and 'goal' in payload:
                active += 1; started += 1
                if not target:
                    target = sum(node['kind'] == 'extract' for node in load_plan(repo, accepted['run_id'])['nodes'])
                if active == target:
                    all_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    active -= 1
            else:
                async for part in base_stream(messages, info):
                    yield part
        service = AIService(lambda event: None, repo, FunctionModel(stream_function=blocked_stream), lambda account: reader)
        try:
            accepted = await service.dispatch('ask', {'question': '总结聊天内容', 'scope': {
                'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}})
            await asyncio.wait_for(all_started.wait(), 5)
            await service.dispatch('cancel', {'run_id': accepted['run_id']})
            assert active == 0 and started == target and target > 4 and service.active.done()
            report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
            assert report['status'] == 'cancelled' and report['can_resume']
            assert report['coverage']['active_requests'] == report['coverage']['reserved_tokens'] == 0
            assert report['usage']['unmeasured_requests'] >= target
            assert not report['answer'] and reader.reads == [0, 500]
        finally:
            await service.close()
    asyncio.run(exercise())


def test_parallel_failures_keep_their_own_diagnostics_and_stop_dispatch(tmp_path, monkeypatch):
    async def exercise():
        reader = Reader(); repo = Repository(tmp_path); config = settings(repo, monkeypatch)
        config.update(summary_concurrency=4, token_limit=400000)
        base_stream = model_stream([]); started = 0
        async def mixed_failures(messages, info):
            nonlocal started
            prompts = [p for m in messages for p in m.parts if isinstance(p, UserPromptPart)]
            try:
                payload = json.loads(prompts[-1].content)
            except (ValueError, TypeError):
                payload = None
            if isinstance(payload, dict) and 'goal' in payload:
                index = started; started += 1
                await asyncio.sleep(0.02 if index == 0 else 0.04)
                if index == 0:
                    yield '人工无效引用。[W:0000000000000000]'
                    return
                if index == 1:
                    raise ContentFilterError('Content filter triggered', body='PRIVATE_PARALLEL_BODY')
            async for part in base_stream(messages, info):
                yield part
        service = AIService(lambda event: None, repo, FunctionModel(stream_function=mixed_failures), lambda account: reader)
        accepted = await service.dispatch('ask', {'question': '总结聊天内容', 'scope': {
            'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'failed' and report['error'] == CONTENT_FILTER_MESSAGE
        expected = sum(node['kind'] == 'extract' for node in load_plan(repo, accepted['run_id'])['nodes'])
        assert started == expected and expected > 4 and report['coverage']['done'] == expected-2
        assert report['coverage']['active_requests'] == report['coverage']['reserved_tokens'] == 0
        plan = load_plan(repo, accepted['run_id'])
        assert plan['nodes'][0]['failure']['error_code'] == 'invalid_citations'
        assert plan['nodes'][0]['failure']['invalid_citation_count'] == 1
        assert plan['nodes'][1]['failure']['error_code'] == 'content_filter'
        assert 'invalid_citation_count' not in plan['nodes'][1]['failure']
        assert not report['answer'] and 'PRIVATE_PARALLEL_BODY' not in json.dumps(report)
        await service.close()
    asyncio.run(exercise())


def test_invalid_citation_records_precise_diagnostics_without_retry(tmp_path, monkeypatch):
    async def exercise():
        reader = Reader(); payloads = []; events = []; base_stream = model_stream(payloads)
        async def invalid_once(messages, info):
            prompts = [p for m in messages for p in m.parts if isinstance(p, UserPromptPart)]
            try:
                payload = json.loads(prompts[-1].content)
            except (ValueError, TypeError):
                payload = None
            if isinstance(payload, dict) and 'goal' in payload and len(payloads) == 1:
                payloads.append(payload)
                yield '人工无效引用。[W:0000000000000000]'
                return
            async for part in base_stream(messages, info):
                yield part
        repo = Repository(tmp_path); settings(repo, monkeypatch)
        service = AIService(events.append, repo, FunctionModel(stream_function=invalid_once), lambda account: reader)
        accepted = await service.dispatch('ask', {'question': '总结聊天内容', 'scope': {
            'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'failed' and not report['can_resume']
        assert '1个不属于本段输入' in report['error']
        assert report['coverage']['done'] >= 1
        failures = [call for call in report['model_calls'] if call.get('error_code') == 'invalid_citations']
        assert len(failures) == 1
        last = failures[0]
        node_ids = [call['node_id'] for call in report['model_calls'] if 'node_id' in call]
        assert len(node_ids) == len(set(node_ids)), '失败分段不能自动重试'
        assert last['failure_type'] == 'OutputRetriesExceeded'
        assert last['error_code'] == 'invalid_citations' and last['invalid_citation_count'] == 1
        assert last['usage_reported'] is True
        plan = load_plan(repo, accepted['run_id'])
        assert any(node.get('answer') for node in plan['nodes'])
        assert plan['nodes'][last['node_id']]['answer'] is None
        assert plan['nodes'][last['node_id']]['failure']['error_code'] == 'invalid_citations'
        assert '0000000000000000' not in json.dumps(plan)
        await service.close()
    asyncio.run(exercise())


@pytest.mark.parametrize('legacy', [False, True])
def test_timeout_can_resume_without_outer_deadline_or_repeated_reads(tmp_path, monkeypatch, legacy):
    async def exercise():
        monkeypatch.setattr(segmented_chat, 'SEGMENT_TIMEOUT', 0.15)
        original_iter = Agent.iter
        state = {'outer_active': False, 'timed_out': False}
        @asynccontextmanager
        async def checked_iter(agent, *args, **kwargs):
            outer = isinstance(kwargs.get('deps'), ToolContext)
            if outer:
                state['outer_active'] = True
            else:
                assert not state['outer_active'], '分段不能继承外层问答的整轮超时'
            try:
                async with original_iter(agent, *args, **kwargs) as run:
                    yield run
            finally:
                if outer:
                    state['outer_active'] = False
        monkeypatch.setattr(Agent, 'iter', checked_iter)
        reader = Reader(); payloads = []; events = []
        base_stream = model_stream(payloads)
        async def slow_once(messages, info):
            if len(payloads) == 1 and not state['timed_out']:
                state['timed_out'] = True
                await asyncio.sleep(0.4)
            async for part in base_stream(messages, info):
                yield part
        repo = Repository(tmp_path); settings(repo, monkeypatch)
        service = AIService(events.append, repo, FunctionModel(stream_function=slow_once), lambda account: reader)
        scope = {'account': reader.account, 'session_usernames': ['test-group'], 'start_time': 100, 'end_time': 1000}
        accepted = await service.dispatch('ask', {'question': '总结聊天内容', 'scope': scope})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'incomplete' and report['can_resume'], report['error']
        assert '超时' in report['error'] and report['coverage']['done'] >= 1
        timed = [call for call in report['model_calls'] if call['status'] == 'timed_out']
        assert len(timed) == 1 and timed[0]['usage_reported'] is False
        assert report['usage']['unmeasured_requests'] >= 1
        assert len(payloads) == report['coverage']['done'] and reader.reads == [0, 500]
        if legacy:
            repo.progress(accepted['run_id'], status='failed', error='The agent run timed out.')
            recovered = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
            assert recovered['status'] == 'incomplete' and recovered['can_resume'] and '超时' in recovered['error']
        await service.close()
        repo = Repository(tmp_path); settings(repo, monkeypatch)
        monkeypatch.setattr(segmented_chat, 'SEGMENT_TIMEOUT', 10)
        service = AIService(events.append, repo, FunctionModel(stream_function=base_stream), lambda account: reader)
        await service.dispatch('resume', {'account': reader.account, 'run_id': accepted['run_id'], 'scope': scope})
        await service.active
        report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
        assert report['status'] == 'completed', report['error']
        assert reader.reads == [0, 500]
        assert len({hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest() for p in payloads}) == len(payloads)
        assert report['usage']['unmeasured_requests'] >= 1
        await service.close()
    asyncio.run(exercise())
