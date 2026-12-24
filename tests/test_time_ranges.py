"""相对时间以本地日期为准，不受页面历史时间或模型错误日期影响。"""
from datetime import datetime

import pytest

from chatloom.ai.models import AnalysisScope, AskRequest
from chatloom.ai.repository import Repository
from chatloom.ai.tools import ToolContext
from chatloom.ai.time_ranges import relative_range
from chatloom.ai.continuation import prepare


@pytest.mark.parametrize('expression,now,start,end', [
    ('近两天', '2026-12-23T14:36:00+08:00', '2026-12-22T00:00:00+08:00', '2026-12-23T23:59:59+08:00'),
    ('最近2天', '2026-12-23T14:36:00+08:00', '2026-12-22T00:00:00+08:00', '2026-12-23T23:59:59+08:00'),
    ('近48小时', '2026-12-23T14:36:00+08:00', '2026-12-21T14:36:00+08:00', '2026-12-23T14:36:00+08:00'),
    ('今天', '2026-12-23T14:36:00+08:00', '2026-12-23T00:00:00+08:00', '2026-12-23T23:59:59+08:00'),
    ('昨天', '2026-12-01T00:01:00+08:00', '2026-11-30T00:00:00+08:00', '2026-11-30T23:59:59+08:00'),
    ('近两天', '2027-01-01T00:01:00+08:00', '2026-12-31T00:00:00+08:00', '2027-01-01T23:59:59+08:00'),
    ('近两天', '2028-03-01T14:36:00+08:00', '2028-02-29T00:00:00+08:00', '2028-03-01T23:59:59+08:00'),
    ('最近十天', '2026-12-23T14:36:00+08:00', '2026-12-14T00:00:00+08:00', '2026-12-23T23:59:59+08:00'),
])
def test_relative_range(expression, now, start, end):
    assert relative_range(expression, datetime.fromisoformat(now)) == (
        int(datetime.fromisoformat(start).timestamp()), int(datetime.fromisoformat(end).timestamp()))


class Reader:
    def get_sessions(self, limit=-1):
        return [{'username': 'test-group'}]

    def get_nickname(self, user):
        return '测试群'


def test_local_date_overrides_model_and_page_dates(tmp_path):
    repo = Repository(tmp_path)
    page = AnalysisScope(account='fixture', session_usernames=['test-group'],
                         start_time=100, end_time=200)
    now = datetime.fromisoformat('2026-12-23T14:36:00+08:00')
    ctx = ToolContext(Reader(), page, repo, 'test-run', lambda *args: None,
                      question='总结近两天的对话', reference_now=now)
    result = ctx.select_time('user', '近两天', '2026-12-17T00:00:00', '2026-12-18T23:59:59')
    assert (ctx.scope.start_time, ctx.scope.end_time) == relative_range('近两天', now)
    assert result['resolution'] == 'local_relative'
    assert result['reference_end_time'] == 200
    assert ctx.scope.end_time > page.end_time
    with pytest.raises(ValueError, match='不能在读取过程中改变'):
        ctx.select_time('reference')


def test_explicit_dates_and_untrusted_expressions_keep_existing_rules(tmp_path):
    repo = Repository(tmp_path)
    page = AnalysisScope(account='fixture', session_usernames=['test-group'])
    now = datetime.fromisoformat('2026-12-23T14:36:00+08:00')
    ctx = ToolContext(Reader(), page, repo, 'explicit-run', lambda *args: None,
                      question='总结2026-12-17至2026-12-18', reference_now=now)
    ctx.select_time('user', '2026-12-17至2026-12-18', '2026-12-17T00:00:00+08:00', '2026-12-18T23:59:59+08:00')
    assert ctx.scope.end_time == int(datetime.fromisoformat('2026-12-18T23:59:59+08:00').timestamp())
    ctx = ToolContext(Reader(), page, repo, 'untrusted-run', lambda *args: None,
                      question='总结所选消息', reference_now=now)
    with pytest.raises(ValueError, match='逐字引用当前用户问题'):
        ctx.select_time('user', '近两天')


def test_legacy_wrong_range_cannot_resume(tmp_path):
    repo = Repository(tmp_path)
    scope = AnalysisScope(account='fixture', session_usernames=['test-group'])
    cid, rid = repo.start_run(AskRequest(question='总结近两天的对话', scope=scope), 'test')
    repo.tool_call(rid, 'get_analysis_scope', {}, {'local_time': '2026-12-23T14:36:00+08:00'})
    repo.time_range(rid, {'source': 'user', 'user_expression': '近两天',
        'start_time': int(datetime.fromisoformat('2026-12-17T00:00:00+08:00').timestamp()),
        'end_time': int(datetime.fromisoformat('2026-12-18T23:59:59+08:00').timestamp())})
    repo.progress(rid, status='incomplete')
    with pytest.raises(ValueError, match='不能沿用错误范围'):
        prepare(repo, {'account': 'fixture', 'run_id': rid, 'scope': scope.model_dump()},
                {'model': 'test'})
