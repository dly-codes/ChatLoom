# 来源：本地已验证项目 wechat_ai/dashboard_store.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""关注群、看板分析结果及分段缓存的持久化。"""

import hashlib
import json
import time
import uuid


def fingerprint(value):
    """生成稳定的配置或内容指纹。"""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class DashboardStore:
    """复用 AI 数据库，每个账号独立保存关注清单和看板。"""

    def __init__(self, repository):
        self.repository = repository
        with repository.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS dashboard_snapshots(job_id TEXT NOT NULL,username TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(job_id,username));
                CREATE TABLE IF NOT EXISTS dashboard_follows(account TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS dashboard_jobs(id TEXT PRIMARY KEY, account TEXT NOT NULL,
                    scope_hash TEXT NOT NULL, config TEXT NOT NULL, status TEXT NOT NULL,
                    result TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS dashboard_job_scope ON dashboard_jobs(account,scope_hash,created);
                CREATE TABLE IF NOT EXISTS dashboard_cache(cache_key TEXT PRIMARY KEY, data TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS dashboard_chunk_plans(plan_key TEXT PRIMARY KEY, data TEXT NOT NULL);
            """)
            for row in conn.execute("SELECT id,result FROM dashboard_jobs WHERE status='running'").fetchall():
                result = json.loads(row["result"])
                result["error"] = "上次分析进程已中断，已完成结果保留，可点击更新继续利用缓存"
                for group in result.get("groups", []):
                    if group["status"] == "running":
                        group["status"] = "partial" if group.get("processed") else "failed"
                conn.execute("UPDATE dashboard_jobs SET status='interrupted',result=? WHERE id=?", (json.dumps(result, ensure_ascii=False), row["id"]))

    def follows(self, account):
        with self.repository.connection() as conn:
            row = conn.execute("SELECT data FROM dashboard_follows WHERE account=?", (account,)).fetchone()
        return json.loads(row[0]) if row else []

    def save_follows(self, account, users):
        users = sorted(set(users))
        if len(users) > 50 or any(not isinstance(user, str) or not user.endswith("@chatroom") or len(user) > 200 for user in users):
            raise ValueError("最多关注 50 个群聊，请使用群聊 username")
        with self.repository.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO dashboard_follows VALUES(?,?)", (account, json.dumps(users)))
        return users

    def latest(self, account, config):
        with self.repository.connection() as conn:
            row = conn.execute("SELECT * FROM dashboard_jobs WHERE account=? AND scope_hash=? ORDER BY created DESC LIMIT 1",
                               (account, fingerprint(config))).fetchone()
        return self._decode(row) if row else None

    def job(self, account, job_id):
        with self.repository.connection() as conn:
            row = conn.execute("SELECT * FROM dashboard_jobs WHERE account=? AND id=?", (account, job_id)).fetchone()
        if not row:
            raise ValueError("看板任务不存在或不属于当前账号")
        return self._decode(row)

    def _decode(self, row):
        result = dict(row)
        result["config"] = json.loads(result["config"])
        result["result"] = json.loads(result["result"])
        with self.repository.connection() as conn:
            result["model_calls"] = [json.loads(r[0]) for r in conn.execute("SELECT data FROM model_calls WHERE run_id=? ORDER BY sequence", (result["id"],))]
        return result

    def start(self, account, config, result):
        job_id = uuid.uuid4().hex
        now = time.time()
        with self.repository.connection() as conn:
            conn.execute("INSERT INTO dashboard_jobs VALUES(?,?,?,?,?,?,?,?)",
                         (job_id, account, fingerprint(config), json.dumps(config), "running", json.dumps(result, ensure_ascii=False), now, now))
        return job_id

    def progress(self, job_id, status, result):
        with self.repository.connection() as conn:
            conn.execute("UPDATE dashboard_jobs SET status=?,result=?,updated=? WHERE id=?",
                         (status, json.dumps(result, ensure_ascii=False, default=str), time.time(), job_id))

    def cached(self, key):
        with self.repository.connection() as conn:
            row = conn.execute("SELECT data FROM dashboard_cache WHERE cache_key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache(self, key, data):
        with self.repository.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO dashboard_cache VALUES(?,?,?)", (key, json.dumps(data, ensure_ascii=False), time.time()))

    def plan(self, key):
        with self.repository.connection() as conn:
            row = conn.execute("SELECT data FROM dashboard_chunk_plans WHERE plan_key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else []

    def save_plan(self, key, value):
        with self.repository.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO dashboard_chunk_plans VALUES(?,?)", (key, json.dumps(value)))

    def snapshot(self, job_id, username):
        with self.repository.connection() as conn:
            row=conn.execute('SELECT data FROM dashboard_snapshots WHERE job_id=? AND username=?',(job_id,username)).fetchone()
        return json.loads(row[0]) if row else None

    def save_snapshot(self, job_id, username, data):
        with self.repository.connection() as conn:
            conn.execute('INSERT OR REPLACE INTO dashboard_snapshots VALUES(?,?,?)',(job_id,username,json.dumps(data,ensure_ascii=False,default=str)))
