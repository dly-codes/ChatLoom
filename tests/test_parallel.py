"""并行调度的依赖、预算预留、失败收尾与边界背景验证。"""
import asyncio
from copy import deepcopy

import pytest
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.usage import RunUsage

from chatloom.ai.parallel import RequestBudget, run_ready_nodes
from chatloom.ai.segmentation import add_boundary_context


def test_ready_nodes_respect_dependencies_and_skip_completed():
    async def exercise():
        nodes = [{'id': index, 'answer': '已完成' if index == 0 else None} for index in range(8)]
        nodes.extend([{'id': 8, 'deps': [0, 1, 2], 'answer': None},
                      {'id': 9, 'deps': [3, 4, 5], 'answer': None},
                      {'id': 10, 'deps': [6, 7], 'answer': None},
                      {'id': 11, 'deps': [8, 9, 10], 'answer': None}])
        usage = RunUsage(); budget = RequestBudget(usage, {'tokens': 10000, 'requests': 30})
        active = peak = 0; called = []
        async def execute(node, prepared):
            nonlocal active, peak
            assert all(nodes[index]['answer'] is not None for index in node.get('deps', []))
            called.append(node['id']); active += 1; peak = max(peak, active)
            try:
                await asyncio.sleep(0.01)
                usage.requests += 1; usage.input_tokens += 10; node['answer'] = '完成'
            finally:
                active -= 1
        await run_ready_nodes(nodes, budget, lambda node: {'reserve': 100}, execute, lambda exc: 0)
        assert peak == 7 and active == 0 and 0 not in called
        assert len(called) == len(set(called)) == 11
        assert called[-1] == 11 and budget.tokens == budget.requests == 0
    asyncio.run(exercise())


@pytest.mark.parametrize('ceiling,reserve,expected', [
    ({'tokens': 100, 'requests': 20}, 60, 5),
    ({'tokens': 10000, 'requests': 3}, 60, 3),
])
def test_inflight_reservations_limit_dispatch(ceiling, reserve, expected):
    async def exercise():
        nodes = [{'id': index, 'answer': None} for index in range(10)]
        usage = RunUsage(); budget = RequestBudget(usage, ceiling); called = []
        async def execute(node, prepared):
            called.append(node['id'])
            await asyncio.sleep(0)
            usage.requests += 1; usage.input_tokens += 10; node['answer'] = '完成'
        with pytest.raises(UsageLimitExceeded):
            await run_ready_nodes(nodes, budget, lambda node: {'reserve': reserve}, execute, lambda exc: 0)
        assert len(called) == expected and usage.requests == expected
        assert budget.tokens == budget.requests == 0
        assert usage.total_tokens <= ceiling['tokens']
    asyncio.run(exercise())


def test_failure_stops_new_dispatch_and_drains_inflight():
    async def exercise():
        nodes = [{'id': index, 'answer': None, 'deps': [] if index < 4 else [0]} for index in range(10)]
        usage = RunUsage(); budget = RequestBudget(usage, {'tokens': 10000, 'requests': 30}); called = []
        async def execute(node, prepared):
            called.append(node['id'])
            await asyncio.sleep(0.01 if node['id'] == 0 else 0.03)
            if node['id'] == 0:
                raise ValueError('人工失败')
            usage.requests += 1; node['answer'] = '完成'
        with pytest.raises(ValueError, match='人工失败'):
            await run_ready_nodes(nodes, budget, lambda node: {'reserve': 100}, execute, lambda exc: 0)
        assert called == [0, 1, 2, 3]
        assert all(nodes[index]['answer'] for index in (1, 2, 3))
        assert all(node['answer'] is None for node in nodes[4:])
        assert budget.tokens == budget.requests == 0
    asyncio.run(exercise())


def test_ready_parent_starts_before_unrelated_requests_finish():
    async def exercise():
        nodes = [{'id': index, 'answer': None, 'deps': [0] if index == 6 else []} for index in range(7)]
        hold = asyncio.Event(); parent_started = asyncio.Event()
        usage = RunUsage(); budget = RequestBudget(usage, {'tokens': 10000, 'requests': 30})
        async def execute(node, prepared):
            if node['id'] == 6:
                parent_started.set()
            if node['id'] != 0:
                await hold.wait()
            usage.requests += 1; node['answer'] = '完成'
        task = asyncio.create_task(run_ready_nodes(nodes, budget, lambda node: {'reserve': 10}, execute, lambda exc: 0))
        try:
            await asyncio.wait_for(parent_started.wait(), 2)
            assert nodes[0]['answer'] and all(nodes[index]['answer'] is None for index in range(1, 6))
        finally:
            hold.set()
            await asyncio.wait_for(task, 2)
        assert all(node['answer'] for node in nodes) and budget.tokens == 0
    asyncio.run(exercise())


def test_boundary_context_is_small_local_and_separate_from_core():
    nodes = [{'id': index, 'kind': 'extract', 'username': 'group-a', 'answer': None,
              'messages': [{'id': str(index*2+j), 'part': 1, 'text': '人工材料。'*600} for j in range(2)]}
             for index in range(3)]
    nodes.append({'id': 3, 'kind': 'extract', 'username': 'group-b', 'answer': None,
                  'messages': [{'id': 'other-group', 'text': '另一群'}]})
    original = deepcopy([node['messages'] for node in nodes])
    add_boundary_context(nodes)
    assert [node['messages'] for node in nodes] == original
    assert nodes[3]['background'] == []
    for node in nodes[:3]:
        background = node['background']
        assert background and len(background) <= 5 and sum(len(entry['text']) for entry in background) <= 2000
        assert all(entry['context_only'] and entry['id'] != 'other-group' for entry in background)
        assert not {entry['id'] for entry in background} & {entry['id'] for entry in node['messages']}
        assert any(entry['context_truncated'] for entry in background)
