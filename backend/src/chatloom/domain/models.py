"""与微信版本无关的标准模型，身份、显示名称和来源定位相互独立。"""
from typing import Literal
from pydantic import BaseModel, Field

class Capabilities(BaseModel):
    contacts: bool = True
    messages: bool = True
    incremental: bool = True
    media: bool = False
    recalls: bool = False

class Account(BaseModel):
    id: str
    display_name: str
    native_id: str
    source_id: str
    adapter_id: str
    version: str
    online: bool | None = None
    supported: bool = False
    note: str = ''

class Conversation(BaseModel):
    id: str
    account_id: str
    native_id: str
    name: str
    kind: Literal['direct','group']
    pinned: bool = False
    activity_time: int = 0
    order_value: int = 0
    unread: int = 0
    summary: str = ''

class Locator(BaseModel):
    provider: str
    source_id: str
    native_conversation: str
    shard: str
    local_id: int
    generation: str

class Message(BaseModel):
    id: str
    account_id: str
    conversation_id: str
    sender_id: str
    sender_name: str
    sent_at: int
    sequence: int
    kind: str
    text: str
    presentation: dict = Field(default_factory=dict)
    locator: Locator

class SyncRequest(BaseModel):
    history_days: int | None = Field(default=30, ge=1, le=3650)

class SourceError(Exception):
    """已知适配错误，向用户返回可操作的说明。"""
