# 来源：本地已验证项目 wechat_ai/dashboard.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""手动触发的群聊简报：独立分段提取、引用校验、缓存与覆盖状态。"""

import asyncio
import json
import re
import copy
import time
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.exceptions import UsageLimitExceeded, ContentFilterError
from pydantic_ai.usage import RunUsage, UsageLimits

from .agent import create_model
from .dashboard_store import DashboardStore, fingerprint
from .models import AnalysisScope, AskRequest
from .summary_rules import dashboard_rules

RULE_VERSION = 2
REQUEST_LIMIT = 80
TOKEN_LIMIT = 400000


def restore_legacy_sender_names(extracted, chunk):
    """仅在原分段内还原旧缓存代号，避免跨分段把不同用户错误合并。"""
    names=list(dict.fromkeys(item['sender'] for item in chunk))
    aliases={f's{i+1}':name for i,name in enumerate(names)}
    result=copy.deepcopy(extracted)
    def restore(text):
        return re.sub(r'(?<![A-Za-z0-9_])s[1-9]\d*(?![A-Za-z0-9_])',lambda m:aliases.get(m[0],m[0]),text)
    for section in ('highlights','knowledge'):
        for item in result.get(section,[]):
            for field in ('title','summary','topic'):
                if isinstance(item.get(field),str):item[field]=restore(item[field])
            for field in ('conclusions','differences'):
                if field in item:item[field]=[restore(text) for text in item[field]]
    return result


class BriefItem(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=1000)
    category: Literal["教程", "工具", "经验", "资源", "观点"] = "经验"
    citation_ids: list[str] = Field(min_length=1, max_length=5)
    url: str = Field(default="", max_length=2000)
    topic: str = Field(default="", max_length=100)
    conclusions: list[str] = Field(default_factory=list, max_length=3)
    differences: list[str] = Field(default_factory=list, max_length=2)


class BriefOutput(BaseModel):
    highlights: list[BriefItem] = Field(default_factory=list, max_length=5)
    knowledge: list[BriefItem] = Field(default_factory=list, max_length=10)


class DashboardService:
    """与普通 AI 问答共享任务锁和模型配置，避免并发重复费用。"""

    def __init__(self, parent):
        self.parent = parent
        self.store = DashboardStore(parent.repository)
        self.active_id = None
        self.active_account = None

    async def cancel(self, job_id):
        """包括任务尚未进入协程的情况，也必须留下明确的停止状态。"""
        if job_id != self.active_id or not self.parent.active or self.parent.active.done():
            return {"cancelled": False}
        self.parent.cancelled.set()
        self.parent.active.cancel()
        try:
            await self.parent.active
        except asyncio.CancelledError:
            job = self.store.job(self.active_account, job_id)
            job["result"]["error"] = "已停止分析，已完成的分段结果已保存"
            self.store.progress(job_id, "cancelled", job["result"])
            self.parent.emit({"event": "dashboard_progress", "job_id": job_id, "account": self.active_account,
                              "status": "cancelled", "result": job["result"]})
        return {"cancelled": True}

    async def dispatch(self, method, params):
        account = str(params.get("account", ""))
        if not account:
            raise ValueError("请先连接微信账号")
        if method == "dashboard_follow":
            return self.store.save_follows(account, params.get("usernames", []))
        groups = self.store.follows(account)
        if method == "dashboard_follows":
            return groups
        if method == "dashboard_job":
            return self.store.job(account, params["job_id"])
        if method not in ("dashboard_state", "dashboard_generate"):
            raise ValueError("未知看板操作")
        config = {"groups": groups, "start_time": int(params["start_time"]), "end_time": int(params["end_time"])}
        if config["start_time"] < 0 or config["end_time"] < config["start_time"]:
            raise ValueError("看板时间范围无效")
        if method == "dashboard_state":
            return {"follows": groups, "job": self.store.latest(account, config)}
        if not groups:
            raise ValueError("请先选择关注群")
        if self.parent.active and not self.parent.active.done():
            raise ValueError("当前有 AI 任务运行，请等待完成或先停止")
        settings = self.parent.repository.get_settings(reveal=True)
        model = self.parent.model or create_model(settings)
        cutoff = min(config["end_time"], int(time.time()))
        if params.get("resume_job_id"):
            previous = self.store.job(account, params["resume_job_id"])
            if previous["config"] != config:
                raise ValueError("关注群或时间范围已变化，请使用更新分析创建新快照")
            cutoff = previous["result"]["coverage_until"]
        scope = AnalysisScope(account=account, session_usernames=groups, start_time=config["start_time"], end_time=cutoff)
        request = AskRequest(question="生成群聊看板简报", scope=scope)
        result = {"groups": [{"username": user, "status": "pending", "message_count": 0, "processed": 0} for user in groups],
                  "highlights": [], "knowledge": [], "model": settings["model"], "coverage_until": scope.end_time,
                  "cached_chunks": 0, "usage": {}, "error": None, "resume_from":params.get("resume_job_id"),
                  "limits": {"requests": settings.get("dashboard_request_limit", REQUEST_LIMIT), "tokens": settings.get("dashboard_token_limit", TOKEN_LIMIT)}, "algorithm_version": 2}
        job_id = self.store.start(account, config, result)
        self.parent.active_id = job_id
        self.active_id, self.active_account = job_id, account
        import threading
        self.parent.cancelled = threading.Event()
        self.parent.active = asyncio.create_task(self._run(job_id, request, result, settings, model, self.parent.cancelled))
        return {"job_id": job_id}

    async def _run(self, job_id, request, result, settings, model, cancelled):
        parent = self.parent
        usage = RunUsage()
        sequence = 0
        status = "running"
        rules = dashboard_rules()

        def publish():
            result["usage"] = asdict(usage)
            self.store.progress(job_id, status, result)
            parent.emit({"event": "dashboard_progress", "job_id": job_id, "account": request.scope.account,
                         "status": status, "result": result})

        def quiet_event(name, payload):
            pass

        def read_group(context, user):
            frozen=self.store.snapshot(job_id,user) or (self.store.snapshot(result['resume_from'],user) if result.get('resume_from') else None)
            if frozen:
                self.store.save_snapshot(job_id,user,frozen)
                return frozen['rows'],False,frozen['stats']
            with parent.db_lock:
                context.check(user)
                rows=[]
                while True:
                    if cancelled.is_set():raise asyncio.CancelledError()
                    page=context.query_messages(user,limit=500,offset=len(rows))
                    rows.extend(page)
                    if len(page)<500:break
                stats=context.db.get_message_stats(user,request.scope.start_time,request.scope.end_time)
                stats['count']=len(rows)
                self.store.save_snapshot(job_id,user,{'rows':rows,'stats':stats})
                return rows,False,stats

        try:
            publish()
            context = await asyncio.to_thread(parent._context, request, job_id, quiet_event, cancelled)
            context.select_time("reference")
            result['stage']='准备消息快照'
            for planned in result['groups']:
                if cancelled.is_set():raise asyncio.CancelledError()
                rows, _, stats=await asyncio.to_thread(read_group,context,planned['username'])
                planned['message_count']=stats['count']
                publish()
            for group in result["groups"]:
                if cancelled.is_set():
                    raise asyncio.CancelledError()
                group["status"] = "running"
                result["stage"]="分群分析："+context.names.get(group["username"],group["username"])
                group["name"] = context.names.get(group["username"], group["username"])
                publish()
                rows, capped, stats = await asyncio.to_thread(read_group, context, group["username"])
                group.update(message_count=stats["count"], snapshot_stats=stats, capped=capped)
                entries = []
                for row in reversed(rows):
                    item = context.present(group["username"], row)
                    entry = {"id": item["citation_id"], "time": datetime.fromtimestamp(item["create_time"]).isoformat(sep=" ", timespec="seconds"),
                             "sender": item["sender_name"], "type": item["type"], "text": item["content"], "truncated": item["content_truncated"]}
                    entries.append(entry)
                base = {"rule": RULE_VERSION, "instructions": fingerprint(rules), "account": request.scope.account, "group": group["username"],
                        "group_name": group["name"], "model": settings["model"], "base_url": settings["base_url"]}
                plan_key = fingerprint({**base, "start_time": request.scope.start_time})
                chunks, cursor = [], 0
                # 已成功的边界固定，新增消息不会让所有旧分段失效。
                for part in self.store.plan(plan_key):
                    candidate = entries[cursor:cursor + part["count"]]
                    if len(candidate) != part["count"] or fingerprint(candidate) != part["hash"] or self.store.cached(fingerprint({**base, "messages": candidate})) is None:
                        break
                    chunks.append(candidate); cursor += len(candidate)
                # 兼容第一版的小分段缓存，不要求升级后付费重算已完成部分。
                if not chunks:
                    legacy, chars = [], 0
                    for entry in entries:
                        size = len(json.dumps(entry, ensure_ascii=False))
                        if legacy and (chars + size > 10000 or len(legacy) >= 150):
                            if self.store.cached(fingerprint({**base, "messages": legacy})) is None:
                                break
                            chunks.append(legacy); cursor += len(legacy); legacy, chars = [], 0
                        legacy.append(entry); chars += size
                    else:
                        if legacy and self.store.cached(fingerprint({**base, "messages": legacy})) is not None:
                            chunks.append(legacy); cursor += len(legacy)
                chunk, chars = [], 0
                for entry in entries[cursor:]:
                    size = len(json.dumps(entry, ensure_ascii=False))
                    if chunk and (chars + size > 30000 or len(chunk) >= 500):
                        chunks.append(chunk); chunk, chars = [], 0
                    chunk.append(entry); chars += size
                if chunk: chunks.append(chunk)
                self.store.save_plan(plan_key, [{"count":len(part),"hash":fingerprint(part)} for part in chunks])
                group["chunks"] = len(chunks)
                group["processed_chunks"] = 0
                group["remaining_chunks"] = len(chunks)
                group["truncated_messages"] = sum(item["truncated"] for part in chunks for item in part)
                group_requests_before, group_tokens_before = usage.requests, usage.total_tokens
                group_request_budget = max(2, result["limits"]["requests"] // len(result["groups"]))
                group_token_budget = max(15000, result["limits"]["tokens"] // len(result["groups"]))
                for chunk_index, chunk in enumerate(chunks):
                    if cancelled.is_set():
                        raise asyncio.CancelledError()
                    key = fingerprint({**base, "messages": chunk})
                    extracted = self.store.cached(key)
                    allowed = {item["id"] for item in chunk}
                    if extracted is None:
                        # 在发出下一次请求前检查，避免模型已返回的有效分段因累计预算被丢弃。
                        if usage.total_tokens >= result["limits"]["tokens"]:
                            raise UsageLimitExceeded(f"The next request would exceed the total_tokens_limit of {result['limits']['tokens']} (total_tokens={usage.total_tokens})")
                        if usage.requests - group_requests_before >= group_request_budget or usage.total_tokens - group_tokens_before >= group_token_budget:
                            group["pause_reason"] = "本轮该群预算已用完，可点击继续分析；已完成分段不会重复调用模型"
                            break
                        agent = Agent(model, output_type=BriefOutput, retries=1,
                            instructions=rules,
                            model_settings={"max_tokens": 4000, "timeout": 90})

                        @agent.output_validator
                        def validate_sources(ctx: RunContext, output: BriefOutput) -> BriefOutput:
                            """未知引用必须重试，不能将无来源的卡片当作成功结果。"""
                            if any(not set(item.citation_ids) <= allowed for item in output.highlights + output.knowledge):
                                raise ModelRetry("引用 ID 必须来自本批次 messages 中真实存在的 id，请修正后重新返回。")
                            return output

                        payload = {"group":group["name"], "columns":["id","time","sender","type","text","truncated"],
                                   "existing_topics":list(dict.fromkeys(card.get("topic") or card["title"] for card in result["highlights"] if card.get("group_username")==group["username"]))[:20],
                                   "messages":[[item["id"], item["time"], item["sender"], item["type"], item["text"], item["truncated"]] for item in chunk]}
                        estimate=len(json.dumps(payload,ensure_ascii=False))+len(rules)+4000
                        if usage.total_tokens+estimate>result["limits"]["tokens"] or usage.requests>=result["limits"]["requests"]:
                            raise UsageLimitExceeded(f'下一段预算预留约 {estimate} Token，本轮剩余预算不足；请继续分析未完成部分')
                        async with agent.iter(json.dumps(payload, ensure_ascii=False, separators=(',',':')),
                                              usage=usage, usage_limits=UsageLimits(request_limit=result["limits"]["requests"]), timeout=240) as run:
                            async for node in run:
                                if Agent.is_model_request_node(node):
                                    sequence += 1
                                    started = time.monotonic()
                                    requests_before = usage.requests
                                    stream = None
                                    record = {"sequence": sequence, "model": settings["model"], "status": "running",
                                              "group": group["name"], "chunk": chunk_index + 1, "tools": [],
                                              "usage_reported": False,
                                              "input_tokens": None, "output_tokens": None, "total_tokens": None, "elapsed_ms": None}
                                    parent.repository.model_call(job_id, record)
                                    parent.emit({"event": "dashboard_model_call", "job_id": job_id, "account": request.scope.account, "call": record, "usage": asdict(usage)})
                                    try:
                                        async with node.stream(run.ctx) as stream:
                                            async for _ in stream:
                                                if cancelled.is_set():
                                                    raise asyncio.CancelledError()
                                        record["status"] = "completed"
                                    except BaseException as request_error:
                                        record["status"] = "blocked" if isinstance(request_error, UsageLimitExceeded) and stream is None and usage.requests == requests_before else "interrupted"
                                        raise
                                    finally:
                                        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
                                        if stream is not None:
                                            measured = stream.response.usage
                                            if not measured.unmeasured_requests and measured.total_tokens:
                                                record.update(input_tokens=measured.input_tokens, output_tokens=measured.output_tokens, total_tokens=measured.total_tokens)
                                                record["usage_reported"] = True
                                        parent.repository.model_call(job_id, record)
                                        parent.emit({"event": "dashboard_model_call", "job_id": job_id, "account": request.scope.account, "call": record, "usage": asdict(usage)})
                            if run.result is not None and run.result.response.finish_reason == 'content_filter':
                                raise ContentFilterError('模型服务终止生成')
                            if run.result is None or run.result.response.finish_reason in ("length", "error"):
                                raise ValueError("模型没有完整返回本段简报，请重试")
                            extracted = run.result.output.model_dump()
                        self.store.cache(key, extracted)
                    else:
                        result["cached_chunks"] += 1
                        extracted=restore_legacy_sender_names(extracted,chunk)
                    text = "\n".join(item["text"] for item in chunk)
                    for section in ("highlights", "knowledge"):
                        for item in extracted.get(section, []):
                            refs = [context.citations[cid] for cid in item["citation_ids"] if cid in allowed]
                            if not refs:
                                continue
                            url = item.get("url", "")
                            if not url.startswith(("http://", "https://")) or url not in text:
                                url = ""
                            topic = item.get("topic") or item["title"]
                            topic_key = ''.join(char.lower() for char in topic if char.isalnum())
                            existing = next((card for card in result[section] if card.get("group_username")==group["username"] and
                                             ((url and card["url"] == url) or (section=="highlights" and card.get("topic_key")==topic_key) or
                                              (card["title"] == item["title"] and card["summary"] == item["summary"]))), None)
                            if existing:
                                existing["citations"] = list({ref["citation_id"]: ref for ref in existing["citations"] + refs}.values())
                                for field in ("conclusions", "differences"):
                                    existing[field] = list(dict.fromkeys(existing.get(field, []) + item.get(field, [])))[:5]
                                if item["summary"] not in existing["summary"]:
                                    existing["summary"] = (existing["summary"] + "\n" + item["summary"])[:2000]
                            else:
                                result[section].append({"id": fingerprint([section, group["username"], item["title"], refs[0]["citation_id"]])[:16],
                                    "title": item["title"], "summary": item["summary"], "category": item["category"], "url": url, "citations": refs,
                                    "group_username":group["username"], "topic":topic, "topic_key":topic_key,
                                    "conclusions":item.get("conclusions",[]), "differences":item.get("differences",[])})
                    group["processed"] += len(chunk)
                    group["processed_chunks"] += 1
                    group["remaining_chunks"] = len(chunks) - group["processed_chunks"]
                    timestamps = [context.citations[item["id"]]["create_time"] for item in chunk]
                    group["covered_start"] = min(group.get("covered_start", min(timestamps)), min(timestamps))
                    group["covered_end"] = max(group.get("covered_end", max(timestamps)), max(timestamps))
                    publish()
                group["status"] = "partial" if capped or group["truncated_messages"] or group["processed"] < len(rows) else "completed"
                group["usage"] = {"requests":usage.requests-group_requests_before,"tokens":usage.total_tokens-group_tokens_before}
                group["snapshot_until"] = request.scope.end_time
                publish()
            status = "partial" if any(group["status"] != "completed" for group in result["groups"]) else "completed"
        except asyncio.CancelledError:
            status = "cancelled"
            result["error"] = "已停止分析，已完成的分段结果已保存"
        except Exception as exc:
            status = "partial" if any(group["processed"] for group in result["groups"]) else "failed"
            from .errors import public_model_error
            error = public_model_error(exc) or str(exc)
            if isinstance(exc, UsageLimitExceeded):
                error = "本轮达到模型调用或 Token 上限，已完成分段保留；下次更新会复用缓存。" + error
            if settings.get("api_key"):
                error = error.replace(settings["api_key"], "[已隐藏密钥]")
            result["error"] = error
        finally:
            result["stage"]="已完成" if status=="completed" else "已暂停，已完成分段保留"
            for group in result["groups"]:
                if group["status"] == "running":
                    group["status"] = "partial" if group["processed"] else "failed"
            publish()
