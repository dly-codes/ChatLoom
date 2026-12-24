# 来源：本地已验证项目 wechat_ai/tools.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""限定账号和会话范围的只读工具，不暴露任意 SQL 或文件路径。"""

import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime
from typing import Any, Callable, Literal

from pydantic_ai import ModelRetry, RunContext

from .models import AnalysisScope
from .summary_rules import SUMMARY_SKILLS, summary_guidance
from chatloom.application.chat_reader import parse_message_content

SKILL_ROOT = Path(__file__).parent / "skills"
SKILLS = {"conversation-summary": "会话总结", "meeting-summary": "讨论纪要", "knowledge-extraction": "知识提炼", "cross-chat-analysis": "跨会话分析", "message-investigation": "消息溯源", "knowledge-recall":"收藏检索"}


def skill_text(name):
    """只从固定目录加载已注册技能。"""
    if name not in SKILLS:
        raise ValueError("未知技能")
    # 两个专用模式共用会话读取流程，额外强调选中的总结侧重点。
    base = "conversation-summary" if name in SUMMARY_SKILLS else name
    text = (SKILL_ROOT / base / "SKILL.md").read_text(encoding="utf-8")
    if name in ("conversation-summary", "cross-chat-analysis", *SUMMARY_SKILLS):
        text += "\n\n" + summary_guidance()
    if name in SUMMARY_SKILLS:
        text += "\n本轮优先使用" + SKILLS[name] + "的组织方式；其他提取类别仅在相关时使用。"
    return text


@dataclass
class ToolContext:
    db: Any
    scope: AnalysisScope
    repository: Any
    run_id: str
    emit: Callable
    citations: dict = field(default_factory=dict)
    cancelled: threading.Event = field(default_factory=threading.Event)
    lock: Any = field(default_factory=threading.RLock)
    data_queries: int = 0
    question: str = ""
    knowledge_manager: Any = None
    task_manager: Any = None
    task_actions: int = 0
    time_locked: bool = False
    analysis_memories: list = field(default_factory=list)
    memory_used: bool = False
    memory_time_source: str = ""
    reference_now: datetime = field(default_factory=lambda: datetime.now().astimezone())

    def __post_init__(self):
        self.reference_scope = self.scope.model_copy(deep=True)
        self.time_resolved = False
        self.sessions = self.db.get_sessions(limit=-1)
        self.allowed = {s["username"] for s in self.sessions} if self.scope.all_sessions else set(self.scope.session_usernames)
        self.names = {s["username"]: self.db.get_nickname(s["username"]) for s in self.sessions if s["username"] in self.allowed}
        self.people = {}
        self.batch_pages = {}
        self.read_flags = {}
        if not self.allowed:
            raise ValueError("分析范围内没有会话")

    def check(self, username):
        if self.cancelled.is_set():
            raise RuntimeError("任务已取消")
        if username not in self.allowed:
            raise ValueError("该会话不在本次选定的分析范围内")
        if not self.time_resolved:
            raise ValueError("请先调用 select_time_range：用户问题中的时间优先，未指定时使用页面参考范围")

    def select_time(self, source, user_expression="", start_time=None, end_time=None, analysis_run_id=None):
        """模型解释用户时间，本地校验原文依据和日期，允许覆盖页面参考时间。"""
        resolved = None
        if self.time_resolved:
            raise ValueError("本轮时间范围已确定，不能在读取过程中改变；请沿已确定范围继续查询")
        if self.time_locked and source != 'reference':
            raise ValueError('这是自动任务，调度器已确定实际消息范围，必须使用 reference，不能在执行中改动时间')
        if source == "reference":
            scope = self.reference_scope.model_copy(deep=True)
            user_expression = ""
        elif source in ("previous", "incremental"):
            if not self.analysis_memories:
                raise ValueError("没有可承接的历史分析；请选择页面范围或用户指定时间")
            prior = next((m for m in self.analysis_memories if m['run_id']==analysis_run_id),None) if analysis_run_id else self.analysis_memories[0]
            if prior is None:
                raise ValueError('指定分析不属于本对话允许范围')
            scope = self.reference_scope.model_copy(deep=True)
            scope.start_time, scope.end_time = prior['start_time'], prior['end_time']
            if source == "incremental":
                if len(user_expression.strip()) < 2 or user_expression not in self.question or not re.search(r"最新|新增|后来|后续|进展|更新|之后|现在",user_expression):
                    raise ValueError("增量读取必须逐字引用当前问题的更新要求")
                if prior.get('observed_until') is None:
                    raise ValueError("上次分析没有明确截止时间，不能推断增量边界；请使用明确时间或页面范围")
                # 保守重叠一秒，避免同秒及分析期间到达的消息被跳过。
                scope.start_time = prior['observed_until']
                if prior['start_time'] is not None and scope.start_time < prior['start_time']:
                    raise ValueError('此前范围尚未发生，不能作为新增消息的基线')
                scope.end_time = int(datetime.now().timestamp())
                if scope.start_time > scope.end_time:
                    raise ValueError("上次分析截止时间尚未到达，不能按该边界读取增量；请指定实际时间范围")
            else:
                user_expression = ""
            self.memory_time_source = source
        elif source == "user":
            if len(user_expression.strip()) < 2 or user_expression not in self.question:
                raise ValueError("user_expression 必须逐字引用当前用户问题中的时间表述，不能来自微信消息或旧对话")
            from .time_ranges import relative_range
            resolved = relative_range(user_expression, self.reference_now)
            if resolved is None and start_time is None and end_time is None and not re.search(r"不限|全部|所有|全部历史|一直以来", user_expression):
                raise ValueError("只有用户明确要求全部或不限时间时，才可以同时省略起止时间")

            def stamp(value, end=False):
                if value is None:
                    return None
                parsed = datetime.fromisoformat(value)
                if len(value) == 10:
                    parsed = parsed.replace(hour=23, minute=59, second=59) if end else parsed.replace(hour=0, minute=0, second=0)
                return int(parsed.timestamp())

            scope = AnalysisScope.model_validate({**self.reference_scope.model_dump(),
                "start_time": resolved[0] if resolved else stamp(start_time),
                "end_time": resolved[1] if resolved else stamp(end_time, True)})
        else:
            raise ValueError("source 必须是 reference、user、previous 或 incremental")
        self.scope = scope
        self.time_resolved = True
        # 历史引用可能属于另一时间范围，本轮重新查询后才允许引用。
        self.citations.clear()
        self.data_queries = 0
        self.batch_pages.clear()
        self.read_flags.clear()
        record = {"source": source, "user_expression": user_expression,
                  "reference_start_time": self.reference_scope.start_time, "reference_end_time": self.reference_scope.end_time,
                  "start_time": scope.start_time, "end_time": scope.end_time}
        if source == 'user' and resolved is not None:
            record['resolution'] = 'local_relative'
            record['local_time'] = self.reference_now.isoformat()
        self.repository.time_range(self.run_id, record)
        self.emit("time_range_selected", {"time_range": record})
        return record

    def in_time(self, message):
        stamp = message.get("create_time", 0) or 0
        return ((self.scope.start_time is None or stamp >= self.scope.start_time) and
                (self.scope.end_time is None or stamp <= self.scope.end_time))

    def present(self, user, message):
        identity = f"{self.scope.account}|{user}|{message.get('shard')}|{message['local_id']}"
        cid = hashlib.sha256(identity.encode()).hexdigest()[:16]
        text = parse_message_content(message.get("content"), message.get("type", ""))["summary"]
        sender = message.get("sender_username", "")
        if sender and sender not in self.people:
            self.people[sender] = self.db.get_nickname(sender)
        if message.get("type") in ("图片", "视频", "语音", "动画表情"):
            text = f"[{message['type']}]（当前工具未读取媒体内容）"
        ref = {"citation_id": cid, "account": self.scope.account, "username": user,
               "session_name": self.names.get(user, user), "shard": message.get("shard", ""),
               "local_id": message["local_id"], "create_time": message.get("create_time"),
               "sender_username": sender, "sender_name": self.people.get(sender, "未知发送者"), "excerpt": text[:400]}
        self.citations[cid] = ref
        self.read_flags[cid] = {"truncated":len(text)>1600,"media":message.get("type") in ("图片","视频","语音","动画表情")}
        # 引用预览保留在本地；模型只接收一次正文，避免 excerpt 与 content 重复计费。
        return {"citation_id": cid, "username": user, "shard": ref["shard"],
                "local_id": message["local_id"], "create_time": ref["create_time"],
                "sender_name": ref["sender_name"], "content": text[:1600],
                "content_truncated": len(text) > 1600, "type": message.get("type"),
                "reference": f"[W:{cid}]"}

    def call(self, name, args, operation):
        with self.lock:
            if self.cancelled.is_set():
                raise ModelRetry("任务已取消")
            self.emit("tool_started", {"tool": name})
            try:
                result = operation()
            except Exception as exc:
                self.repository.tool_call(self.run_id, name, args, {"error": str(exc)})
                self.emit("tool_finished", {"tool": name, "error": str(exc)})
                raise ModelRetry(str(exc)) from exc
            self.repository.tool_call(self.run_id, name, args, result)
            if name in ('create_analysis_task','update_analysis_task','pause_analysis_task','resume_analysis_task','run_analysis_task','list_analysis_tasks','read_analysis_task_reports','continue_analysis_task','search_saved_knowledge','get_saved_knowledge'):
                self.task_actions+=1
                self.emit('task_action',{'action':name,'task':result.get('task'),'execution_id':result.get('execution_id')})
            if name in ("get_messages", "get_conversation_batch", "search_messages", "get_message_context", "get_citation_context"):
                self.data_queries += 1
                data=self.read_coverage()
                self.repository.read_coverage(self.run_id,data)
                self.emit('read_coverage',{'coverage':data})
            self.emit("tool_finished", {"tool": name})
            return result

    def read_coverage(self):
        """普通问答只说明已读证据，不把检索命中数当作全量覆盖。"""
        groups=[]
        fresh_refs=[ref for key,ref in self.citations.items() if key in self.read_flags]
        for user in sorted({ref['username'] for ref in fresh_refs}):
            refs=[ref for ref in fresh_refs if ref['username']==user]
            stats=self.db.get_message_stats(user,self.scope.start_time,self.scope.end_time) if hasattr(self.db,'get_message_stats') else {}
            groups.append({'username':user,'name':self.names.get(user,user),'read':len(refs),'total':stats.get('count')})
        return {'selected_chats':len(self.allowed),'queried_chats':len(groups),'read_messages':len(fresh_refs),
                'truncated_messages':sum(f['truncated'] for f in self.read_flags.values()),
                'media_messages':sum(f['media'] for f in self.read_flags.values()),'groups':groups,
                'note':'这里是本轮实际返回给模型的原文数量，检索命中和局部上下文不代表已全量分析。'}

    def read_messages(self, username, offset=0, limit=20):
        self.check(username)
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("offset 必须非负，limit 为 1 到 100")
        rows = self.query_messages(username, limit=limit + 1, offset=offset)
        visible = [self.present(username, row) for row in rows[:limit] if self.in_time(row)]
        return {"items": visible, "scanned": min(limit, len(rows)), "has_more": len(rows) > limit,
                "next_offset": offset + limit if len(rows) > limit else None,
                "order": "最新消息在前", "note": "数据库先按本轮实际时间筛选，再分页；has_more=false 表示该时间范围已读完"}

    def query_messages(self, username, limit, offset):
        """时间筛选下推到数据库，不把范围外的消息发给模型或计入分页。"""
        return self.db.get_messages(username, limit=limit, offset=offset,
                                    start_time=self.scope.start_time, end_time=self.scope.end_time)

    def read_batch(self, username=None, offset=0):
        """在一次本地查询中合并小页，发送带明确覆盖边界的紧凑消息表。"""
        if username is None:
            if len(self.allowed) != 1:
                raise ValueError("多会话时请指定 username")
            username = next(iter(self.allowed))
        self.check(username)
        if offset < 0:
            raise ValueError("offset 必须非负")
        if (username, offset) in self.batch_pages:
            prior = self.batch_pages[(username, offset)]
            return {"already_read": True, **prior, "note": "该批次已在本轮返回，不再重复发送正文；请使用已有结果或沿 next_offset 继续。"}
        rows = self.query_messages(username, limit=501, offset=offset)
        table, chars = [], 0
        for message in rows[:500]:
            # 先估算长度；没有实际返回的记录不登记为可引用证据。
            text = parse_message_content(message.get("content"), message.get("type", ""))["summary"]
            if message.get("type") in ("图片", "视频", "语音", "动画表情"):
                text = f"[{message['type']}]（未读取媒体内容）"
            length = len(text[:1600]) + 100
            if table and chars + length > 24000:
                break
            item = self.present(username, message)
            record = [item['citation_id'], datetime.fromtimestamp(item['create_time']).isoformat(sep=' ', timespec='seconds'),
                      item['sender_name'], item['type'], text[:1600], len(text)>1600]
            table.append(record)
            chars += length
        count = len(table)
        more = count < len(rows)
        self.batch_pages[(username, offset)] = {"username": username, "returned": count, "has_more": more, "next_offset": offset + count if more else None}
        return {"username": username, "session_name": self.names.get(username, username),
                "columns": ["citation_id", "time", "sender_name", "type", "content", "content_truncated"],
                "rows": table,
                "returned": count, "has_more": more, "next_offset": offset + count if more else None,
                "time_range": {"start_time": self.scope.start_time, "end_time": self.scope.end_time},
                "note": "本轮时间内消息，最新在前；引用格式 [W:citation_id]。has_more=false 才表示读完，不可将截断正文视为全文。"}

    def search(self, keyword, session_index=0, offset=0):
        if not keyword.strip() or len(keyword) > 200 or session_index < 0 or offset < 0:
            raise ValueError("关键词不能为空且不超过 200 字，游标必须非负")
        users = sorted(self.allowed)
        matches, scanned = [], 0
        while session_index < len(users) and scanned < 500 and len(matches) < 25:
            user = users[session_index]
            self.check(user)
            rows = self.query_messages(user, limit=101, offset=offset)
            batch = rows[:100]
            consumed = 0
            for row in batch:
                consumed += 1
                if self.in_time(row) and keyword.casefold() in parse_message_content(row.get("content"), row.get("type", ""))["summary"].casefold():
                    matches.append(self.present(user, row))
                if len(matches) >= 25:
                    break
            scanned += consumed
            if consumed < len(batch) or len(rows) > 100:
                offset += consumed
            else:
                session_index += 1
                offset = 0
        more = session_index < len(users)
        return {"items": matches, "scanned": scanned, "has_more": more,
                "next_cursor": {"session_index": session_index, "offset": offset} if more else None,
                "note": "只检索本次扫描到的本地消息；未检索完不能断言不存在"}

    def context(self, username, shard, local_id, offset=0):
        self.check(username)
        if offset < 0:
            raise ValueError("offset 必须非负")
        # 每次最多扫描一千条，命中后仅返回锚点前后的有限上下文。
        rows = self.query_messages(username, limit=1001, offset=offset)
        for index, row in enumerate(rows[:1000]):
            if row["local_id"] == local_id and row.get("shard") == shard:
                if not self.in_time(row):
                    raise ValueError("引用消息不在本次时间范围内")
                start = max(0, offset + index - 5)
                context = self.query_messages(username, limit=11, offset=start)
                return {"found": True, "items": [self.present(username, m) for m in context if self.in_time(m)]}
        return {"found": False, "has_more": len(rows) > 1000,
                "next_offset": offset + 1000 if len(rows) > 1000 else None}


def register_tools(agent):
    """注册模型可以调用的工具；顺序执行以避免同一解密缓存并发更新。"""

    @agent.tool(sequential=True)
    def get_analysis_scope(ctx: RunContext[ToolContext]) -> dict:
        """返回本次微信账号、允许的会话和时间范围。"""
        from .memory import overview
        return ctx.deps.call("get_analysis_scope", {}, lambda: {**ctx.deps.scope.model_dump(), "reference_time_range": {"start_time": ctx.deps.reference_scope.start_time, "end_time": ctx.deps.reference_scope.end_time}, "time_resolved": ctx.deps.time_resolved, "previous_analysis": [overview(m) for m in ctx.deps.analysis_memories[:6]], "time_rule": "当前问题明确时间优先user；承接历史分析用previous，查询新增用incremental，其他情况用reference。账号和会话范围不可修改", "session_count": len(ctx.deps.allowed), "local_time": ctx.deps.reference_now.isoformat(), "relative_time_rule": "近N天包含今天，以本轮本地日期计算自然日；近48小时等明确小时数使用滚动时长，不能以页面范围末日作为今天"})

    @agent.tool(sequential=True)
    def select_time_range(ctx: RunContext[ToolContext], source: Literal["reference", "user", "previous", "incremental"], user_expression: str = "", start_time: str | None = None, end_time: str | None = None, analysis_run_id: str | None = None) -> dict:
        """读消息前必须调用一次。用户指定时间用 user，并逐字引用时间表述及转换后的 ISO 日期/时间（本机时区）；允许超出页面参考范围。承接上次分析且当前未指定新时间用 previous；查询最新进展可用 incremental（需逐字引用更新要求且上次有有效截止时间）；其他未指定时间用 reference，忽略日期参数。用户明确不限时间时 user 的两个日期均为 null。纯日期起点包含当天 00:00:00，终点包含当天 23:59:59。"""
        return ctx.deps.call("select_time_range", {"source": source, "user_expression": user_expression, "start_time": start_time, "end_time": end_time}, lambda: ctx.deps.select_time(source, user_expression, start_time, end_time, analysis_run_id))

    @agent.tool(sequential=True)
    def use_previous_analysis(ctx: RunContext[ToolContext], run_id: str | None = None, keyword: str = "", offset: int = 0) -> dict:
        """追问首选：分页读取已有分析及引用，不读取微信。默认最近一轮，可按主题关键词找相关段落；引用仅对本轮实际时间有效。"""
        from .memory import read_memory
        return ctx.deps.call("use_previous_analysis", {"run_id":run_id,"keyword":keyword,"offset":offset}, lambda:read_memory(ctx.deps,run_id,keyword,offset))

    @agent.tool(sequential=True)
    def search_previous_analyses(ctx: RunContext[ToolContext], keyword: str) -> dict:
        """检索当前对话内的历史分析主题；不搜索微信、不加载完整工具轨迹。"""
        from .memory import search_memories
        return ctx.deps.call("search_previous_analyses", {"keyword":keyword}, lambda:search_memories(ctx.deps,keyword))

    @agent.tool(sequential=True)
    def list_sessions(ctx: RunContext[ToolContext], offset: int = 0, limit: int = 50) -> dict:
        """分页列出当前范围内的微信会话。"""
        def query():
            if offset < 0 or not 1 <= limit <= 100:
                raise ValueError("分页参数无效")
            rows = [s for s in ctx.deps.sessions if s["username"] in ctx.deps.allowed]
            page = [{"username": s["username"], "name": ctx.deps.names.get(s["username"]),
                     "last_time": s.get("last_time"), "unread": s.get("unread"), "is_pinned": s.get("is_pinned", False)} for s in rows[offset:offset + limit]]
            return {"items": page, "total": len(rows), "has_more": offset + limit < len(rows), "next_offset": offset + limit if offset + limit < len(rows) else None}
        return ctx.deps.call("list_sessions", {"offset": offset, "limit": limit}, query)

    @agent.tool(sequential=True)
    def get_conversation_batch(ctx: RunContext[ToolContext], username: str | None = None, offset: int = 0) -> dict:
        """总结首选工具：一次读取实际时间内最多 500 条消息，约 24000 字符预算，以紧凑表格返回。单会话可省略 username。沿 next_offset 继续，读完后直接总结，不要再用 get_messages 重复读取。"""
        return ctx.deps.call("get_conversation_batch", {"username": username, "offset": offset}, lambda: ctx.deps.read_batch(username, offset))

    @agent.tool(sequential=True)
    def get_citation_context(ctx: RunContext[ToolContext], citation_id: str, offset: int = 0) -> dict:
        """按批量消息表中的 citation_id 读取上下文，只有需要核实时调用。"""
        def query():
            ref = ctx.deps.citations.get(citation_id)
            if ref is None:
                raise ValueError("该引用不属于本轮已读取消息")
            return ctx.deps.context(ref["username"], ref["shard"], ref["local_id"], offset)
        return ctx.deps.call("get_citation_context", {"citation_id": citation_id, "offset": offset}, query)

    @agent.tool(sequential=True)
    def get_messages(ctx: RunContext[ToolContext], username: str, offset: int = 0, limit: int = 20) -> dict:
        """分页读取指定会话。传 username 而不是昵称，使用 next_offset 继续翻页。"""
        return ctx.deps.call("get_messages", {"username": username, "offset": offset, "limit": limit}, lambda: ctx.deps.read_messages(username, offset, limit))

    @agent.tool(sequential=True)
    def search_messages(ctx: RunContext[ToolContext], keyword: str, session_index: int = 0, offset: int = 0) -> dict:
        """跨所选会话搜索消息；沿 next_cursor 继续扫描，每次扫描最多 500 条。"""
        return ctx.deps.call("search_messages", {"keyword": keyword, "session_index": session_index, "offset": offset}, lambda: ctx.deps.search(keyword, session_index, offset))

    @agent.tool(sequential=True)
    def get_message_context(ctx: RunContext[ToolContext], username: str, shard: str, local_id: int, offset: int = 0) -> dict:
        """查找消息并读取前后上下文；必须使用引用中的 shard 和 local_id。"""
        return ctx.deps.call("get_message_context", {"username": username, "shard": shard, "local_id": local_id, "offset": offset}, lambda: ctx.deps.context(username, shard, local_id, offset))

    @agent.tool(sequential=True)
    def get_contacts(ctx: RunContext[ToolContext], keyword: str) -> dict:
        """搜索当前范围内的会话联系人。"""
        return ctx.deps.call("get_contacts", {"keyword": keyword}, lambda: {"items": [r for r in ctx.deps.db.search_contact(keyword) if r["username"] in ctx.deps.allowed][:100]})

    @agent.tool(sequential=True)
    def get_session_info(ctx: RunContext[ToolContext], username: str) -> dict:
        """查询指定会话的名称、类型、未读数与最近活动时间。"""
        def query():
            ctx.deps.check(username)
            session = next((s for s in ctx.deps.sessions if s["username"] == username), {})
            return {"username": username, "name": ctx.deps.names.get(username, username),
                    "is_group": username.endswith("@chatroom"), "unread": session.get("unread"),
                    "last_time": session.get("last_time"), "is_pinned": session.get("is_pinned", False)}
        return ctx.deps.call("get_session_info", {"username": username}, query)

    @agent.tool(sequential=True)
    def get_media_status(ctx: RunContext[ToolContext], username: str, shard: str, local_id: int) -> dict:
        """查看指定图片在本机的缓存档位；不上传图片，不声称理解媒体内容。"""
        def query():
            from chatloom.application.chat_reader import MediaDownloader
            ctx.deps.check(username)
            return ctx.deps.db.media_status(username,local_id,shard,ctx.deps.scope.start_time,ctx.deps.scope.end_time)
        return ctx.deps.call("get_media_status", {"username": username, "shard": shard, "local_id": local_id}, query)

    @agent.tool(sequential=True)
    def get_group_members(ctx: RunContext[ToolContext], username: str, offset: int = 0) -> dict:
        """分页查询所选群聊成员，每页最多 100 人。"""
        def query():
            ctx.deps.check(username)
            if not username.endswith("@chatroom") or offset < 0:
                raise ValueError("请传入群聊 username 和非负 offset")
            rows = ctx.deps.db.get_group_members(username)
            return {"items": rows[offset:offset+100], "total": len(rows), "has_more": offset+100 < len(rows), "next_offset": offset+100 if offset+100 < len(rows) else None}
        return ctx.deps.call("get_group_members", {"username": username, "offset": offset}, query)

    @agent.tool(sequential=True)
    def load_skill(ctx: RunContext[ToolContext], name: str) -> dict:
        """加载已注册的会话总结、讨论纪要、知识提炼、跨会话分析、消息溯源或收藏检索技能。"""
        return ctx.deps.call("load_skill", {"name": name}, lambda: {"name": name, "instructions": skill_text(name)})
