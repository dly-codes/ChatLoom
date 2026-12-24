"""依赖就绪调度与在途预算预留；仅并行模型请求，不并行数据源读取。"""
import asyncio

from pydantic_ai.exceptions import UsageLimitExceeded


class RequestBudget:
    def __init__(self, usage, ceilings):
        self.usage = usage
        self.ceilings = ceilings
        self.tokens = 0
        self.requests = 0

    def reserve(self, tokens):
        if (self.usage.total_tokens + self.tokens + tokens > self.ceilings['tokens'] or
                self.usage.requests + self.requests + 1 > self.ceilings['requests']):
            return False
        self.tokens += tokens
        self.requests += 1
        return True

    def release(self, tokens):
        self.tokens -= tokens
        self.requests -= 1


async def run_ready_nodes(nodes, budget, prepare, execute, failure_priority):
    """失败后停止派发、等待在途收尾；用户取消时取消并回收全部子任务。"""
    running = {}
    failures = []
    try:
        while True:
            blocked = False
            active_ids = {node['id'] for node, _ in running.values()}
            if not failures:
                for node in nodes:
                    if node.get('answer') is not None or node['id'] in active_ids:
                        continue
                    if any(nodes[index].get('answer') is None for index in node.get('deps', [])):
                        continue
                    prepared = prepare(node)
                    if not budget.reserve(prepared['reserve']):
                        blocked = True
                        continue
                    task = asyncio.create_task(execute(node, prepared))
                    running[task] = (node, prepared['reserve'])
            if not running:
                if failures:
                    raise min(failures, key=failure_priority)
                if all(node.get('answer') is not None for node in nodes):
                    return
                if blocked:
                    raise UsageLimitExceeded('剩余预算不足以预留下一分段请求，已完成结果保留；点击继续分析可增加预算。')
                raise RuntimeError('分段依赖无法满足，未启动新的模型请求')
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in sorted(done, key=lambda item: running[item][0]['id']):
                node, reserved = running.pop(task)
                budget.release(reserved)
                try:
                    task.result()
                    if node.get('answer') is None:
                        raise RuntimeError('分段执行未保存结果')
                except Exception as exc:
                    failures.append(exc)
    except BaseException:
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
        for _, reserved in running.values():
            budget.release(reserved)
        raise
