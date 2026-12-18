# 来源：本地已验证项目 wechat_ai/task_models.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""自动分析任务的定义、固定时区调度和消息窗口。"""

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class TaskSchedule(BaseModel):
    kind: Literal['daily', 'weekly', 'interval', 'once'] = 'daily'
    time: str = '21:00'
    weekdays: list[int] = Field(default_factory=lambda: [4], max_length=7)
    interval_minutes: int = Field(default=60, ge=5, le=10080)
    run_at: int | None = Field(default=None, ge=0)
    utc_offset_minutes: int = Field(default=480, ge=-720, le=840)

    @model_validator(mode='after')
    def validate_schedule(self):
        """不接受隐含执行时刻或不合法的星期。"""
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', self.time):
            raise ValueError('执行时间必须为 HH:MM')
        self.weekdays = sorted(set(self.weekdays))
        if any(day < 0 or day > 6 for day in self.weekdays) or (self.kind == 'weekly' and not self.weekdays):
            raise ValueError('每周任务至少选择一天，星期一为 0，星期日为 6')
        if self.kind == 'once' and self.run_at is None:
            raise ValueError('单次任务必须指定 run_at 时间戳')
        return self


class TaskDefinition(BaseModel):
    mode: Literal['analysis','topic'] = 'analysis'
    topic: str = Field(default='',max_length=200)
    name: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=6000)
    usernames: list[str] = Field(min_length=1, max_length=50)
    schedule: TaskSchedule = Field(default_factory=TaskSchedule)
    window: Literal['today', 'yesterday', 'last_24h', 'this_week', 'last_week', 'since_success', 'last_7d'] = 'today'
    token_limit: int = Field(default=120000, ge=5000, le=400000)
    request_limit: int = Field(default=20, ge=3, le=80)
    monthly_token_limit: int = Field(default=2000000, ge=0, le=20000000)

    @model_validator(mode='after')
    def validate_definition(self):
        """任务仅持有明确的账号内会话 ID，不把昵称当作消息接口参数。"""
        self.name, self.prompt = self.name.strip(), self.prompt.strip()
        self.topic=self.topic.strip()
        if self.mode=='topic' and not self.topic:raise ValueError('请填写要持续追踪的话题')
        self.usernames = list(dict.fromkeys(self.usernames))
        if not self.name or not self.prompt or any(not user.strip() or len(user)>200 for user in self.usernames):
            raise ValueError('请填写任务名称、分析目标并选择会话 ID')
        return self


def next_due(schedule, after, anchor):
    """确定性计算下一时刻；不调用模型、不受服务器本地时区变化影响。"""
    if schedule.kind == 'once':
        return schedule.run_at if schedule.run_at > after else None
    if schedule.kind == 'interval':
        period = schedule.interval_minutes * 60
        return int(anchor + max(1, math.floor((after-anchor)/period)+1)*period)
    zone = timezone(timedelta(minutes=schedule.utc_offset_minutes))
    local = datetime.fromtimestamp(after, zone)
    hour, minute = map(int, schedule.time.split(':'))
    for day in range(8):
        candidate = (local+timedelta(days=day)).replace(hour=hour,minute=minute,second=0,microsecond=0)
        if candidate.timestamp()>after and (schedule.kind=='daily' or candidate.weekday() in schedule.weekdays):
            return int(candidate.timestamp())
    raise ValueError('无法计算下一次执行时间')


def latest_due(schedule, first_due, now, anchor):
    """漏跑时合并为最近一期，避免恢复运行后突发大量模型请求。"""
    if schedule.kind == 'once':
        return first_due
    if schedule.kind == 'interval':
        period = schedule.interval_minutes*60
        return int(first_due+max(0,math.floor((now-first_due)/period))*period)
    current = next_due(schedule,max(first_due-1,now-8*86400),anchor)
    latest = first_due
    while current is not None and current<=now:
        latest=current;current=next_due(schedule,current,anchor)
    return latest


def message_window(definition, due, created, watermark=None):
    """执行范围绑定计划时刻，排队或休眠不会把“昨天”变成另一日期。"""
    zone=timezone(timedelta(minutes=definition.schedule.utc_offset_minutes))
    day=datetime.fromtimestamp(due,zone).replace(hour=0,minute=0,second=0,microsecond=0)
    start,end=int(day.timestamp()),int(due)
    if definition.window=='yesterday':start,end=int((day-timedelta(days=1)).timestamp()),int(day.timestamp())-1
    elif definition.window=='last_24h':start=due-86400
    elif definition.window=='last_7d':start=due-7*86400
    elif definition.window=='this_week':start=int((day-timedelta(days=day.weekday())).timestamp())
    elif definition.window=='last_week':
        monday=day-timedelta(days=day.weekday());start,end=int((monday-timedelta(days=7)).timestamp()),int(monday.timestamp())-1
    elif definition.window=='since_success':start=int(watermark)+1 if watermark is not None else int(created)
    return max(0,start),max(0,end)


def schedule_label(schedule):
    """面向用户的执行计划说明。"""
    offset=schedule.utc_offset_minutes;zone=f"UTC{'+' if offset>=0 else '-'}{abs(offset)//60:02d}:{abs(offset)%60:02d}"
    if schedule.kind=='once':text=datetime.fromtimestamp(schedule.run_at,timezone(timedelta(minutes=offset))).strftime('%Y-%m-%d %H:%M')
    elif schedule.kind=='interval':text=f'每 {schedule.interval_minutes} 分钟'
    elif schedule.kind=='weekly':text='每周'+ '、'.join('一二三四五六日'[d] for d in schedule.weekdays)+' '+schedule.time
    else:text='每天 '+schedule.time
    return text+' · '+zone
