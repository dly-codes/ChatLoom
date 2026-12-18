# 部分实现源自已验证工作区 desktop/backend.py；ChatLoom修改：摘取原读取应用服务，SQL移入版本适配层，来源详见functional-migration清单。
"""保留已验证的聊天读取契约，不保存聊天消息副本。"""
import hashlib
from pathlib import Path
from .chat_reader import parse_message_content

class ConversationService:
    """封装数据库读取，后续分析模块可以复用返回的消息字段。"""

    def __init__(self):
        self.db = None
        self.media = None

    def present_message(self, row):
        """普通列表和引用定位共用同一展示数据。"""
        sender = row.get("sender_username", "")
        return dict(row, presentation=parse_message_content(row.get("content"), row.get("type", "")),
                    is_self=bool(sender and sender == self.db.wxid),
                    sender_name=self.db.get_nickname(sender) if sender else "未知发送者")

    def dispatch(self, method, params):
        from .chat_reader import WeChatDB,list_accounts

        if method == "accounts":
            return list_accounts()
        if method == "startup":
            from .chat_reader import detect_running_accounts
            preferred = params.get("preferred_account")
            accounts = detect_running_accounts(list_accounts(), preferred)
            candidates = sorted((item for item in accounts if item["running"]),
                                key=lambda item: (item["account"] != preferred, -item["last_activity"]))
            errors = []
            for candidate in candidates:
                try:
                    info = self.dispatch("connect", {"account": candidate["account"]})
                    return {"accounts": accounts, "connected": True, "info": info}
                except Exception as exc:
                    errors.append(str(exc))
            return {"accounts": accounts, "connected": False,
                    "message": errors[0] if errors else "未检测到已登录微信账号，将每 30 秒重新检测；也可手动选择连接"}
        if method == "connect":
            account = params.get("account")
            db = WeChatDB(account=account)
            if account and db.account != account:
                raise RuntimeError("实际读取账号与所选账号不一致，请检查登录状态")
            info = db.get_self_info()
            self.db = db
            self.media = None
            return {"account": db.account, "self": info}
        if self.db is None:
            raise RuntimeError("请先连接微信账号")
        if method == "dashboard_groups":
            return self.db.list_groups()
        if method == "dashboard_stats":
            if params.get("account") != self.db.account:
                raise ValueError("看板账号与当前连接账号不一致")
            users = list(dict.fromkeys(params.get("usernames", [])))
            if len(users) > 50 or any(not isinstance(user, str) or not user.endswith("@chatroom") for user in users):
                raise ValueError("看板统计仅支持最多 50 个群聊")
            return {user: self.db.get_message_stats(user, int(params["start_time"]), int(params["end_time"])) for user in users}
        if method == "message_reference":
            if params.get("account") != self.db.account:
                raise ValueError("引用账号与当前连接账号不一致")
            user = params["username"]
            window = self.db.get_message_window(user, int(params["local_id"]), params["shard"],
                                                direction=params.get("direction", "around"))
            if window is None:
                raise ValueError("本地已找不到这条引用消息")
            return {**window, "messages": [self.present_message(row) for row in window["messages"]]}
        if method == "sessions":
            return [dict(s, summary=parse_message_content(s.get("summary"))["summary"], display_name=self.db.get_nickname(s["username"]))
                    for s in self.db.get_sessions(limit=5000)]
        if method == "messages":
            user = params["username"]
            offset = max(0, int(params.get("offset", 0)))
            rows = self.db.get_messages(user, limit=51, offset=offset)
            messages = []
            for row in rows[:50]:
                sender = row.get("sender_username", "")
                messages.append(dict(row,
                    presentation=parse_message_content(row.get("content"), row.get("type", "")),
                    is_self=bool(sender and sender == self.db.wxid),
                    sender_name=self.db.get_nickname(sender) if sender else "未知发送者"))
            return {"messages": messages, "has_more": len(rows) > 50}
        if method == "media":
            from .chat_reader import MediaDownloader

            user = params["username"]
            local_id = int(params["local_id"])
            shard = params.get("shard")
            kind = params.get("kind")
            if kind not in ("图片", "视频") or not shard:
                raise ValueError("媒体请求缺少消息类型或分片信息")
            if self.media is None:
                self.media = MediaDownloader(self.db, image_key_scan_timeout=3.0)
            # 同号消息在不同分片可能对应不同文件，缓存目录必须包含分片身份。
            identity = hashlib.sha256(f"{user}|{shard}|{local_id}".encode()).hexdigest()
            folder = Path(self.db.workdir) / "desktop_media" / identity
            folder.mkdir(parents=True, exist_ok=True)
            if kind == "图片":
                output = self.media.download_image(user, local_id, save_dir=str(folder),
                                                   tier="best", shard=shard)
                hint = "本机没有可用图片，或图片密钥尚未获取。请在微信中打开该图片后重试。"
            else:
                output = self.media.download_video(user, local_id, save_dir=str(folder), shard=shard)
                hint = "本机尚无可播放的视频文件，请先在微信中下载或播放该视频后重试。"
            if not output or not Path(output).is_file():
                return {"available": False, "message": hint}
            return {"available": True, "path": str(Path(output).resolve())}
        raise ValueError("不支持的读取操作")
