# 来源：本地已验证项目 wechat_ai/repository.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""在独立 SQLite 中保存 AI 问答和执行进度，不使用临时目录。"""

import base64
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class Repository:
    """每次操作独立连接，允许模型工具线程记录事件。"""

    def __init__(self, directory=None):
        self.directory = Path(directory or os.environ.get("CHATLOOM_AI_DATA_DIR") or
                              Path(os.environ.get("CHATLOOM_DATA_DIR") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ChatLoom") / "assistant")
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "ai.sqlite3"
        with self.connection() as conn:
            conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, account TEXT NOT NULL, title TEXT NOT NULL,
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, scope TEXT NOT NULL,
                    skill TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL,
                    question TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '',
                    history TEXT, citations TEXT NOT NULL DEFAULT '[]', usage TEXT,
                    error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS runs_conversation ON runs(conversation_id, created);
                CREATE TABLE IF NOT EXISTS tool_calls (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, tool TEXT NOT NULL,
                    args TEXT NOT NULL, result TEXT, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS analysis_memories(run_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS run_memory_usage(run_id TEXT NOT NULL,source_run_id TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(run_id,source_run_id));
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS conversation_selection(account TEXT PRIMARY KEY, conversation_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS model_calls (
                    run_id TEXT NOT NULL, sequence INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(run_id, sequence));
                CREATE TABLE IF NOT EXISTS run_read_coverage(run_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS run_checkpoints(run_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS chat_analysis_plans(run_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS run_time_ranges (
                    run_id TEXT PRIMARY KEY, data TEXT NOT NULL);
            """)
            if 'kind' not in {row[1] for row in conn.execute('PRAGMA table_info(conversations)')}:
                conn.execute("ALTER TABLE conversations ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat'")
            # 进程异常退出时保留部分回答，并将未完成任务标记为中断。
            conn.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
            for row in conn.execute("SELECT run_id,sequence,data FROM model_calls"):
                record = json.loads(row["data"])
                if record.get("status") == "running":
                    record["status"] = "interrupted"
                    conn.execute("UPDATE model_calls SET data=? WHERE run_id=? AND sequence=?",
                                 (json.dumps(record, ensure_ascii=False), row["run_id"], row["sequence"]))

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path, timeout=20)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def get_settings(self, reveal=False):
        with self.connection() as conn:
            row = conn.execute("SELECT data FROM settings WHERE id=1").fetchone()
        settings = json.loads(row[0]) if row else {"model": "gpt-4.1-mini", "base_url": "https://api.openai.com/v1"}
        from .settings import budget_settings
        settings.update(budget_settings(settings))
        # 旧版并行数配置不再限制调度。
        settings.pop('summary_concurrency', None)
        protected = settings.pop("protected_key", None)
        if reveal:
            key = os.environ.get("WECHAT_AI_API_KEY", "")
            if protected:
                import win32crypt
                key = win32crypt.CryptUnprotectData(base64.b64decode(protected), None, None, None, 0)[1].decode()
            settings["api_key"] = key
        else:
            settings["has_api_key"] = bool(protected or os.environ.get("WECHAT_AI_API_KEY"))
        return settings

    def save_settings(self, data):
        from urllib.parse import urlparse
        model = str(data.get("model", "")).strip()
        base_url = str(data.get("base_url", "")).strip().rstrip("/")
        parsed = urlparse(base_url)
        if not model or parsed.scheme not in ("https", "http") or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("请填写模型名称和有效的 HTTP/HTTPS API 地址")
        from .settings import budget_settings
        budgets = budget_settings(data)
        with self.connection() as conn:
            row = conn.execute("SELECT data FROM settings WHERE id=1").fetchone()
            stored = json.loads(row[0]) if row else {}
            stored.update(model=model, base_url=base_url)
            stored.update(budgets)
            stored.pop('summary_concurrency', None)
            if data.get("clear_key"):
                stored.pop("protected_key", None)
            elif data.get("api_key"):
                import win32crypt
                blob = win32crypt.CryptProtectData(data["api_key"].encode(), "wechat-ai", None, None, None, 0)
                stored["protected_key"] = base64.b64encode(blob).decode()
            conn.execute("INSERT OR REPLACE INTO settings VALUES(1,?)", (json.dumps(stored),))
        return self.get_settings()

    def conversations(self, account):
        with self.connection() as conn:
            selection = conn.execute("SELECT conversation_id FROM conversation_selection WHERE account=?", (account,)).fetchone()
            return [dict(row, is_last_opened=bool(selection and selection[0] == row["id"])) for row in conn.execute(
                "SELECT * FROM conversations WHERE account=? AND kind='chat' ORDER BY updated DESC", (account,))]

    def rename_conversation(self, conversation_id, account, title):
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 100:
            raise ValueError("对话名称不能为空，且不能超过 100 个字符")
        title = title.strip()
        with self.connection() as conn:
            changed = conn.execute("UPDATE conversations SET title=? WHERE id=? AND account=?", (title, conversation_id, account)).rowcount
            if not changed:
                raise ValueError("AI 对话不存在或不属于当前微信账号")
        return {"id": conversation_id, "title": title}

    def conversation(self, conversation_id, account):
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id=? AND account=?", (conversation_id, account)).fetchone()
            if not row:
                raise ValueError("AI 对话不存在或不属于当前微信账号")
            if row['kind'] == 'chat':
                conn.execute("INSERT OR REPLACE INTO conversation_selection VALUES(?,?)", (account, conversation_id))
            runs = [dict(r) for r in conn.execute(
                "SELECT id,question,answer,status,error,citations,scope,skill,created,usage FROM runs WHERE conversation_id=? ORDER BY created", (conversation_id,))]
            resumable = {r[0] for r in conn.execute('''SELECT r.id FROM runs r
                WHERE r.conversation_id=? AND r.status IN ('incomplete','cancelled','interrupted')
                AND (EXISTS(SELECT 1 FROM run_checkpoints p WHERE p.run_id=r.id)
                OR (EXISTS(SELECT 1 FROM run_time_ranges t WHERE t.run_id=r.id)
                AND EXISTS(SELECT 1 FROM tool_calls t WHERE t.run_id=r.id AND t.tool IN
                ('get_messages','get_conversation_batch','search_messages','get_message_context','get_citation_context'))))''', (conversation_id,))}
            budgets = {r[0]: json.loads(r[1]).get('ceilings') for r in conn.execute(
                'SELECT p.run_id,p.data FROM run_checkpoints p JOIN runs r ON r.id=p.run_id WHERE r.conversation_id=?', (conversation_id,))}
            calls = {}
            for record in conn.execute("SELECT m.run_id,m.data FROM model_calls m JOIN runs r ON r.id=m.run_id WHERE r.conversation_id=? ORDER BY m.sequence", (conversation_id,)):
                calls.setdefault(record[0], []).append(json.loads(record[1]))
            time_ranges = {r[0]: json.loads(r[1]) for r in conn.execute(
                "SELECT t.run_id,t.data FROM run_time_ranges t JOIN runs r ON r.id=t.run_id WHERE r.conversation_id=?", (conversation_id,))}
            memory_usage={}
            for record in conn.execute("SELECT u.run_id,u.data FROM run_memory_usage u JOIN runs r ON r.id=u.run_id WHERE r.conversation_id=?",(conversation_id,)):
                memory_usage.setdefault(record[0],[]).append(json.loads(record[1]))
            coverage={r[0]:json.loads(r[1]) for r in conn.execute('SELECT c.run_id,c.data FROM run_read_coverage c JOIN runs r ON r.id=c.run_id WHERE r.conversation_id=?',(conversation_id,))}
        for run in runs:
            from .errors import public_saved_error, is_saved_timeout
            if run['status'] == 'failed' and run['id'] in budgets and is_saved_timeout(run['error']):
                run['status'] = 'incomplete'
                resumable.add(run['id'])
            run['error'] = public_saved_error(run['error'])
            run['can_resume'] = row['kind'] == 'chat' and run['id'] in resumable
            run['limits'] = budgets.get(run['id'])
            run["citations"] = json.loads(run["citations"])
            # 旧版保存的引用预览可能仍是 XML，展示时统一转为可读摘要。
            from chatloom.application.chat_reader import parse_message_content
            for ref in run["citations"]:
                ref["excerpt"] = parse_message_content(ref.get("excerpt", ""))["summary"]
            run["scope"] = json.loads(run["scope"])
            run["usage"] = json.loads(run["usage"]) if run["usage"] else None
            run["model_calls"] = calls.get(run["id"], [])
            run["time_range"] = time_ranges.get(run["id"])
            run["coverage"] = coverage.get(run["id"])
            # 历史中未完成的分段拼接稿仅是检查点，不作为最终报告展示。
            if run['coverage'] and run['coverage'].get('mode') == 'segmented' and run['status'] != 'completed':
                run['answer'] = ''
                run['citations'] = []
            run["memory_usage"] = memory_usage.get(run["id"],[])
        return {**dict(row), "runs": runs}

    def start_run(self, request, model, kind='chat'):
        now = time.time()
        cid = request.conversation_id or uuid.uuid4().hex
        rid = uuid.uuid4().hex
        with self.connection() as conn:
            if request.conversation_id:
                row = conn.execute("SELECT account FROM conversations WHERE id=?", (cid,)).fetchone()
                if not row or row[0] != request.scope.account:
                    raise ValueError("AI 对话账号不匹配")
            else:
                conn.execute("INSERT INTO conversations(id,account,title,created,updated,kind) VALUES(?,?,?,?,?,?)", (cid, request.scope.account, request.question[:36], now, now, kind))
            conn.execute("INSERT INTO runs(id,conversation_id,scope,skill,model,status,question,created,updated) VALUES(?,?,?,?,?,'running',?,?,?)",
                         (rid, cid, request.scope.fingerprint(), request.skill, model, request.question, now, now))
            conn.execute("UPDATE conversations SET updated=? WHERE id=?", (now, cid))
            if kind=='chat':
                conn.execute("INSERT OR REPLACE INTO conversation_selection VALUES(?,?)", (request.scope.account, cid))
        return cid, rid

    def memory_use(self, run_id, data):
        """记录本轮复用来源，不保存新的微信消息副本。"""
        with self.connection() as conn:
            row=conn.execute("SELECT data FROM run_memory_usage WHERE run_id=? AND source_run_id=?",(run_id,data['source_run_id'])).fetchone()
            if row:
                previous=json.loads(row[0])
                data={**data,"segments":sorted(set(data['segments'])|set(previous.get('segments',[])))}
            conn.execute("INSERT OR REPLACE INTO run_memory_usage VALUES(?,?,?)", (run_id,data["source_run_id"],json.dumps(data,ensure_ascii=False)))
        return data

    def previous_history(self, cid, scope):
        with self.connection() as conn:
            row = conn.execute("SELECT scope,history FROM runs WHERE conversation_id=? AND status='completed' ORDER BY created DESC LIMIT 1", (cid,)).fetchone()
        # 改变分析范围后不复用旧工具结果，防止把范围外的聊天带入新问题。
        if row and row[0] == scope.fingerprint() and row[1] and len(row[1]) < 180000:
            return row[1]
        return None

    def progress(self, rid, **fields):
        allowed = {"answer", "status", "history", "citations", "usage", "error"}
        if not fields or not set(fields) <= allowed:
            raise ValueError("不支持的进度字段")
        with self.connection() as conn:
            conn.execute("UPDATE runs SET " + ",".join(f"{key}=?" for key in fields) + ",updated=? WHERE id=?",
                         (*fields.values(), time.time(), rid))

    def tool_call(self, rid, tool, args, result):
        with self.connection() as conn:
            conn.execute("INSERT INTO tool_calls(run_id,tool,args,result,created) VALUES(?,?,?,?,?)",
                         (rid, tool, json.dumps(args, ensure_ascii=False), json.dumps(result, ensure_ascii=False), time.time()))

    def model_call(self, rid, record):
        """逐次持久化模型请求，即使任务未产生最终回答也可追溯。"""
        with self.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO model_calls VALUES(?,?,?)",
                         (rid, record["sequence"], json.dumps(record, ensure_ascii=False)))

    def time_range(self, rid, record):
        """保留页面参考范围及本轮实际采用的时间范围。"""
        with self.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO run_time_ranges VALUES(?,?)",
                         (rid, json.dumps(record, ensure_ascii=False)))

    def read_coverage(self, rid, data):
        with self.connection() as conn:
            conn.execute('INSERT OR REPLACE INTO run_read_coverage VALUES(?,?)',(rid,json.dumps(data,ensure_ascii=False)))
