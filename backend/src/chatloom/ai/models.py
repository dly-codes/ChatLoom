# 来源：本地已验证项目 wechat_ai/models.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""AI 请求的数据结构与范围校验。"""

from pydantic import BaseModel, Field, field_validator, model_validator


class AnalysisScope(BaseModel):
    account: str = Field(min_length=1, max_length=200)
    session_usernames: list[str] = Field(default_factory=list, max_length=5000)
    all_sessions: bool = False
    start_time: int | None = Field(default=None, ge=0)
    end_time: int | None = Field(default=None, ge=0)

    @field_validator("account")
    @classmethod
    def validate_account(cls, value):
        """账号用于本地缓存目录，不允许路径穿越或盘符。"""
        if value in (".", "..") or any(char in value for char in '\\/:*?"<>|') or any(ord(char) < 32 for char in value):
            raise ValueError("账号必须是完整账号目录名，不能是路径")
        return value

    @model_validator(mode="after")
    def validate_scope(self):
        """明确要求选择会话或使用全部会话，避免空选择意外扩大范围。"""
        self.session_usernames = sorted(set(self.session_usernames))
        if not self.all_sessions and not self.session_usernames:
            raise ValueError("请选择一个或多个会话，或明确选择全部会话")
        if self.start_time is not None and self.end_time is not None and self.start_time > self.end_time:
            raise ValueError("开始时间不能晚于结束时间")
        return self

    def fingerprint(self):
        """用于判断历史模型上下文是否可以安全复用。"""
        return self.model_dump_json()


class AskRequest(BaseModel):
    conversation_id: str | None = None
    question: str = Field(min_length=1, max_length=20000)
    scope: AnalysisScope
    skill: str = "conversation-summary"

    @field_validator("question")
    @classmethod
    def validate_question(cls, value):
        """拒绝空白提问。"""
        if not value.strip():
            raise ValueError("问题不能为空")
        return value.strip()

