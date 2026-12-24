"""常见相对时间在本地换算，禁止模型用页面历史范围替代当前日期。"""
import re
from datetime import datetime, timedelta


def number(text):
    if text.isdigit():
        return int(text)
    digits = {char: index for index, char in enumerate('零一二三四五六七八九')}
    digits.update({'两': 2, '〇': 0})
    total = current = 0
    for char in text:
        if char in digits:
            current = digits[char]
        else:
            total += (current or 1) * {'十': 10, '百': 100, '千': 1000}[char]
            current = 0
    return total + current


def relative_range(expression, now):
    """近N天包含今天的自然日；明确的小时数按滚动时长。其他表述仍交给原流程。"""
    expression = expression.strip()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if expression in ('今天', '今日', '昨天', '昨日', '前天'):
        days = {'今天': 0, '今日': 0, '昨天': 1, '昨日': 1, '前天': 2}[expression]
        start = today - timedelta(days=days)
        end = start + timedelta(days=1) - timedelta(seconds=1)
    elif expression in ('昨天和今天', '昨天到今天', '昨天至今天'):
        start = today - timedelta(days=1)
        end = today + timedelta(days=1) - timedelta(seconds=1)
    else:
        match = re.fullmatch(r'(?:最近|近|过去)([0-9零〇一二两三四五六七八九十百千]+)(天|日|小时)', expression)
        if not match:
            return None
        count = number(match[1])
        if not 1 <= count <= 3650:
            raise ValueError('相对时间数量必须在1至3650之间')
        if match[2] == '小时':
            start = now - timedelta(hours=count)
            end = now
        else:
            start = today - timedelta(days=count-1)
            end = today + timedelta(days=1) - timedelta(seconds=1)
    return int(start.timestamp()), int(end.timestamp())


def original_clock(run):
    """续跑使用原轮次记录的本地日期，不因跨日继续而移动消息范围。"""
    for call in run['calls']:
        if call['tool'] == 'get_analysis_scope' and call['result'].get('local_time'):
            return datetime.fromisoformat(call['result']['local_time'])
    return datetime.fromtimestamp(run['created']).astimezone()
