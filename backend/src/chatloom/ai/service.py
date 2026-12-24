# 来源：本地已验证项目 wechat_ai/service.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""AI 运行管理：流式输出、取消、引用和历史恢复。"""

import asyncio
import json
import hashlib
import re
import tempfile
import threading
import time
from importlib.metadata import version
from dataclasses import asdict
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.exceptions import UsageLimitExceeded, UnexpectedModelBehavior, ContentFilterError
from pydantic_ai.messages import ModelRequest, ModelResponse, UserPromptPart, PartStartEvent, PartDeltaEvent, TextPart, TextPartDelta
from pydantic_ai.usage import UsageLimits, RunUsage

from .agent import create_agent
from .models import AskRequest
from .repository import Repository
from .tools import SKILLS, ToolContext, skill_text
from .errors import public_model_error, CONTENT_FILTER_MESSAGE, is_timeout_error


def explain_limit(error):
    """把框架的精确限额异常转成可读原因，保留原始统计供排查。"""
    text = str(error)
    for marker, label in (("tool_calls_limit", "工具调用次数"), ("request_limit", "模型请求次数"),
                          ("total_tokens_limit", "累计 Token 用量"), ("input_tokens_limit", "输入 Token 用量"),
                          ("output_tokens_limit", "输出 Token 用量")):
        if marker in text:
            match = re.search(re.escape(marker) + r"(?:`)?\s+of\s+(\d+)", text)
            limit = match[1] if match else "配置值"
            return f"达到本轮{label}上限（{limit}）。分析已停止，部分回答已保存。详情：{text}"
    return f"达到本轮使用上限，部分回答已保存。详情：{text}"


class AIService:
    """AI 使用独立进程和独立解密缓存，避免阻塞桌面消息阅读。"""

    def __init__(self, emit, repository=None, model=None, db_factory=None):
        self.repository = repository or Repository()
        self.emit = emit
        self.model = model
        self.db_factory = db_factory
        self.active = None
        self.active_id = None
        self.cancelled = None
        self.db_lock = threading.RLock()
        from .dashboard import DashboardService
        self.dashboard = DashboardService(self)
        from .tasks import TaskService
        self.tasks = TaskService(self)
        from .briefing import BriefingService
        self.briefing = BriefingService(self)
        from .knowledge import KnowledgeService
        self.knowledge = KnowledgeService(self)

    def _context(self, request, rid, emit, cancelled, scheduled=False):
        with self.db_lock:
            if self.db_factory:
                db = self.db_factory(request.scope.account)
            else:
                from chatloom.application.chat_reader import WeChatDB
                # 不与桌面阅读进程同时改写同一份解密缓存。
                folder = Path(tempfile.gettempdir()) / "chatloom_ai_read_cache" / request.scope.account
                db = WeChatDB(account=request.scope.account, workdir=str(folder))
            if db.account != request.scope.account:
                raise ValueError("AI 实际读取账号与所选账号不一致")
            return ToolContext(db, request.scope.model_copy(deep=True), self.repository, rid, emit, cancelled=cancelled, lock=self.db_lock, question=request.question,
                               task_manager=None if scheduled else self.tasks,knowledge_manager=None if scheduled else self.knowledge,time_locked=scheduled)

    async def dispatch(self, method, params):
        if method.startswith('knowledge_'):
            return await self.knowledge.dispatch(method,params)
        if method.startswith('briefing_'):
            return await self.briefing.dispatch(method,params)
        if method.startswith('tasks_'):
            return await self.tasks.dispatch(method,params)
        if method.startswith("dashboard_"):
            return await self.dashboard.dispatch(method, params)
        repo = self.repository
        if method == "settings":
            return {**repo.get_settings(), "skills": SKILLS, "storage_path": str(repo.path)}
        if method == "test_connection":
            from .settings import test_connection
            return await test_connection(repo, params)
        if method == "balance":
            from .balance import query_balance
            return await query_balance(repo.get_settings(reveal=True))
        if method == "save_settings":
            if self.active and not self.active.done():
                raise ValueError("请等待当前回答结束后再修改模型配置")
            return repo.save_settings(params)
        if method == "conversations":
            return repo.conversations(params["account"])
        if method == "conversation":
            return repo.conversation(params["conversation_id"], params["account"])
        if method == "rename_conversation":
            return repo.rename_conversation(params["conversation_id"], params["account"], params["title"])
        if method == "cancel":
            if self.dashboard.active_id == params.get("run_id"):
                return await self.dashboard.cancel(params.get("run_id"))
            if self.active_id == params.get("run_id") and self.active and not self.active.done():
                self.cancelled.set()
                self.active.cancel()
                try:
                    await self.active
                except asyncio.CancelledError:
                    self.repository.progress(self.active_id, status="cancelled")
                    self.emit({"event": "run_cancelled", "run_id": self.active_id})
                return {"cancelled": True}
            return {"cancelled": False}
        if method == 'resume':
            if self.active and not self.active.done():
                raise ValueError('当前有 AI 任务运行，请等待完成或先停止')
            from .continuation import prepare
            settings = repo.get_settings(reveal=True)
            request, previous, usage, ceilings = prepare(repo, params, settings)
            agent = create_agent(settings, request.skill, self.model)
            rid = previous['id']; cid = previous['conversation_id']
            repo.progress(rid, status='running', error=None)
            self.active_id = rid; self.cancelled = threading.Event()
            self.active = asyncio.create_task(self._run(request, settings, agent, cid, rid,
                self.cancelled, limits=ceilings, continuation=previous, initial_usage=usage))
            return {'conversation_id': cid, 'run_id': rid, 'limits': ceilings,
                    'added_tokens': settings['token_limit']}
        if method == "ask":
            if self.active and not self.active.done():
                raise ValueError("当前回答尚未结束，请先停止或等待完成")
            request = AskRequest.model_validate(params)
            skill_text(request.skill)
            settings = repo.get_settings(reveal=True)
            agent = create_agent(settings, request.skill, self.model)
            cid, rid = repo.start_run(request, settings["model"])
            instructions = skill_text(request.skill)
            repo.tool_call(rid, "load_skill", {"name": request.skill, "source": "initial"},
                           {"sha256": hashlib.sha256(instructions.encode()).hexdigest(), "instructions": instructions})
            self.active_id = rid
            self.cancelled = threading.Event()
            self.active = asyncio.create_task(self._run(request, settings, agent, cid, rid, self.cancelled))
            return {"conversation_id": cid, "run_id": rid}
        raise ValueError("不支持的 AI 操作")

    async def _run(self, request, settings, agent, cid, rid, cancelled, limits=None, scheduled=False, task_execution_id=None, context_override=None, continuation=None, initial_usage=None):
        answer = continuation['answer'] if continuation else ""
        context = None
        usage = initial_usage if initial_usage is not None else RunUsage()
        sequence = 0
        if continuation:
            with self.repository.connection() as conn:
                sequence = conn.execute('SELECT COALESCE(MAX(sequence),0) FROM model_calls WHERE run_id=?', (rid,)).fetchone()[0]
        ceilings = limits or {'requests': settings.get('request_limit', 20),
            'tools': 80 if scheduled else settings.get('tool_limit', 40), 'tokens': settings.get('token_limit', 120000)}
        loop = asyncio.get_running_loop()

        def event(name, payload):
            loop.call_soon_threadsafe(self.emit, {"event": name, "conversation_id": cid, "run_id": rid, **({'task_execution_id':task_execution_id} if task_execution_id else {}), **payload})

        def save_partial(status="running", error=None):
            refs = list(context.citations.values()) if context else []
            self.repository.progress(rid, answer=answer, status=status, error=error,
                                     citations=json.dumps(refs, ensure_ascii=False), usage=json.dumps(asdict(usage), default=str))
            if context and not scheduled:
                from .continuation import checkpoint
                checkpoint(self.repository, context, settings, ceilings)

        event("run_started", {'limits': ceilings})
        try:
            context = context_override or await asyncio.to_thread(self._context, request, rid, event, cancelled, scheduled)
            context.emit=event
            from .memory import available_memories, context_prompt
            context.analysis_memories = [] if scheduled else available_memories(self.repository, cid, request.scope.account, request.scope)
            # 只注入有预算的主题目录；完整分析通过工具按需分页，不回放消息原文轨迹。
            history = []
            memory_prompt = context_prompt(context.analysis_memories, request.question)
            prompt = request.question + memory_prompt
            if continuation:
                from .continuation import restore, history as saved_history, resume_prompt
                restore(context, continuation)
                event('run_resumed', {'limits': ceilings, 'added_tokens': settings['token_limit']})
                if continuation['time_range']:
                    event('time_range_selected', {'time_range': continuation['time_range']})
                from .segmented_chat import load_plan, run_segmented_chat
                if load_plan(self.repository, rid) is not None:
                    await run_segmented_chat(self, request, settings, context, cid, rid, usage, ceilings, event)
                    return
                history = saved_history(continuation)
                prompt = resume_prompt(continuation)
                event('read_coverage', {'coverage': context.read_coverage()})
            last_save = time.monotonic()
            handoff = False
            # 遍历完整图流程，文本和工具调用同轮出现时也必须继续执行工具。
            async with agent.iter(
                prompt, deps=context, message_history=history,
                usage_limits=UsageLimits(request_limit=ceilings['requests'], tool_calls_limit=ceilings.get('tools', 80 if scheduled else settings.get('tool_limit',40)), total_tokens_limit=ceilings['tokens']),
                timeout=600,
                usage=usage,
            ) as agent_run:
                async for node in agent_run:
                    if Agent.is_model_request_node(node):
                        if not scheduled and context.time_resolved:
                            from .segmented_chat import should_segment, run_segmented_chat
                            if await should_segment(request, context):
                                handoff = True
                                break
                        # 在下一次模型请求前保存已执行工具状态，不重放历史副作用。
                        save_partial()
                        sequence += 1
                        started = time.monotonic()
                        requests_before = usage.requests
                        stream = None
                        record = {"sequence": sequence, "status": "running", "model": settings["model"],
                                  "input_tokens": None, "output_tokens": None, "total_tokens": None,
                                  "elapsed_ms": None, "tools": []}
                        self.repository.model_call(rid, record)
                        event("model_call", {"call": record, "usage": asdict(usage)})
                        answer = ""
                        event("answer_reset", {})
                        try:
                            async with node.stream(agent_run.ctx) as stream:
                                async for item in stream:
                                    if cancelled.is_set():
                                        raise asyncio.CancelledError()
                                    delta = ""
                                    if isinstance(item, PartStartEvent) and isinstance(item.part, TextPart):
                                        delta = item.part.content
                                    elif isinstance(item, PartDeltaEvent) and isinstance(item.delta, TextPartDelta):
                                        delta = item.delta.content_delta
                                    if delta:
                                        answer += delta
                                        event("text_delta", {"delta": delta})
                                    if time.monotonic() - last_save > 1:
                                        save_partial()
                                        last_save = time.monotonic()
                            record["status"] = "completed"
                        except BaseException as request_error:
                            record["status"] = "blocked" if isinstance(request_error, UsageLimitExceeded) and stream is None and usage.requests == requests_before else "interrupted"
                            raise
                        finally:
                            record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
                            if stream is not None:
                                response = stream.response
                                measured = response.usage
                                record["usage_reported"] = not bool(measured.unmeasured_requests) and (record["status"] == "completed" or measured.total_tokens > 0)
                                if record["usage_reported"]:
                                    record.update(input_tokens=measured.input_tokens, output_tokens=measured.output_tokens,
                                                  total_tokens=measured.total_tokens, reasoning_tokens=measured.output_reasoning_tokens,
                                                  cache_read_tokens=measured.cache_read_tokens)
                                record["tools"] = [part.tool_name for part in response.parts if part.part_kind == "tool-call"]
                                record["finish_reason"] = response.finish_reason
                            self.repository.model_call(rid, record)
                            self.repository.progress(rid, usage=json.dumps(asdict(usage), default=str))
                            event("model_call", {"call": record, "usage": asdict(usage)})
                if not handoff:
                    result = agent_run.result
                    if result is None:
                        raise RuntimeError("Agent 未返回最终分析结果")
                    answer = result.output
                    if result.response.finish_reason == 'content_filter':
                        save_partial('failed', CONTENT_FILTER_MESSAGE)
                        refs = [ref for ref in context.citations.values() if f"[W:{ref['citation_id']}]" in answer]
                        event('run_failed', {'answer': answer, 'error': CONTENT_FILTER_MESSAGE,
                              'citations': refs, 'can_resume': False})
                        return
                    if result.response.finish_reason in ("length", "content_filter", "error"):
                        reason = "模型输出达到长度上限或被服务中断，回答尚未完成。请缩小范围或继续提问。"
                        save_partial("incomplete", reason)
                        refs = [ref for ref in context.citations.values() if f"[W:{ref['citation_id']}]" in answer]
                        event("run_incomplete", {"answer": answer, "error": reason, "citations": refs, 'can_resume': not scheduled})
                        return
                    # 只展示可以回溯到真实工具结果的引用。
                    answer = re.sub(r"\[W:([a-f0-9]+)\]", lambda m: m[0] if m[1] in context.citations else "（引用未核实）", answer)
                    ids = set(re.findall(r"\[W:([a-f0-9]+)\]", answer))
                    citations = [ref for key, ref in context.citations.items() if key in ids]
                    usage = result.usage
                    self.repository.progress(rid, answer=answer, status="completed",
                        history=json.dumps({"format": 1, "library_version": version("pydantic-ai-slim"), "messages": json.loads(result.all_messages_json())}, ensure_ascii=False), citations=json.dumps(citations, ensure_ascii=False),
                        usage=json.dumps(asdict(usage), default=str))
            if handoff:
                # 原问答图退出后再执行分段，避免600秒外层时限覆盖所有分段。
                await run_segmented_chat(self, request, settings, context, cid, rid, usage, ceilings, event)
                return
            event("run_completed", {"answer": answer, "citations": citations})
        except asyncio.CancelledError:
            cancelled.set()
            save_partial("cancelled")
            refs = [ref for ref in context.citations.values() if f"[W:{ref['citation_id']}]" in answer] if context else []
            event("run_cancelled", {"answer": answer, "citations": refs, 'can_resume': bool(context) and not scheduled})
        except Exception as exc:
            # 模型错误可能带请求信息，不能将 API Key 写进历史或页面。
            error = public_model_error(exc) or str(exc)
            if settings.get("api_key"):
                error = error.replace(settings["api_key"], "[已隐藏密钥]")
            status = "incomplete" if isinstance(exc, UsageLimitExceeded) or is_timeout_error(exc) else "failed"
            if isinstance(exc, UsageLimitExceeded):
                error = explain_limit(exc)
            elif isinstance(exc, UnexpectedModelBehavior) and not isinstance(exc, ContentFilterError) and context and not context.data_queries and not context.citations:
                status = "incomplete"
                with self.repository.connection() as conn:
                    last_error = conn.execute("SELECT result FROM tool_calls WHERE run_id=? AND result LIKE '%\"error\"%' ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
                detail = json.loads(last_error[0]).get('error') if last_error else None
                error = ('模型未完成聊天内容查询与分析：' + detail + '。未完成分析请使用原回答的「继续分析」；查询新增进展才使用增量时间。') if detail else '模型未完成聊天内容查询与分析。请重试，或检查所选模型是否支持工具调用。'
            if settings.get('api_key'):
                error = error.replace(settings['api_key'], '[已隐藏密钥]')
            save_partial(status, error)
            refs = [ref for ref in context.citations.values() if f"[W:{ref['citation_id']}]" in answer] if context else []
            event("run_incomplete" if status == "incomplete" else "run_failed", {"error": error, "answer": answer, "citations": refs, 'can_resume': status == 'incomplete' and bool(context) and not scheduled})

    async def close(self):
        await self.tasks.close()
        if self.active and not self.active.done():
            self.cancelled.set()
            self.active.cancel()
            await self.active
