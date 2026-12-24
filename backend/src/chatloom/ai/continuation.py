"""普通问答续跑：保存必要检查点，复用已执行工具结果而不重放副作用。"""
import json

from pydantic import TypeAdapter
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.usage import RunUsage

from .models import AnalysisScope, AskRequest
from .errors import is_saved_timeout

READ_TOOLS = {'get_messages', 'get_conversation_batch', 'search_messages',
              'get_message_context', 'get_citation_context'}
RESUMABLE = {'incomplete', 'cancelled', 'interrupted'}


def checkpoint(repository, context, settings, ceilings):
    """仅保存续跑需要的范围和读取状态；正文沿用已有工具审计记录。"""
    data = {'version': 1, 'model': settings['model'], 'base_url': settings['base_url'],
            'scope': context.scope.model_dump(), 'allowed': sorted(context.allowed),
            'time_resolved': context.time_resolved, 'data_queries': context.data_queries,
            'citations': context.citations, 'read_flags': context.read_flags,
            'batch_pages': [[user, offset, page] for (user, offset), page in context.batch_pages.items()],
            'task_actions': context.task_actions, 'memory_used': context.memory_used,
            'memory_time_source': context.memory_time_source, 'ceilings': ceilings}
    data['reference_now'] = context.reference_now.isoformat()
    with repository.connection() as conn:
        conn.execute('INSERT OR REPLACE INTO run_checkpoints VALUES(?,?)',
                     (context.run_id, json.dumps(data, ensure_ascii=False)))


def load_run(repository, account, run_id):
    with repository.connection() as conn:
        row = conn.execute('''SELECT r.*, c.account, c.kind FROM runs r
            JOIN conversations c ON c.id=r.conversation_id WHERE r.id=? AND c.account=?''',
                           (run_id, account)).fetchone()
        if not row or row['kind'] != 'chat':
            raise ValueError('该问答不存在或不属于当前微信账号')
        run = dict(row)
        saved = conn.execute('SELECT data FROM run_checkpoints WHERE run_id=?', (run_id,)).fetchone()
        calls = [dict(item) for item in conn.execute(
            'SELECT id,tool,args,result FROM tool_calls WHERE run_id=? ORDER BY id', (run_id,))]
        actual = conn.execute('SELECT data FROM run_time_ranges WHERE run_id=?', (run_id,)).fetchone()
    for name, default in [('scope', {}), ('usage', {}), ('citations', [])]:
        run[name] = json.loads(run[name]) if run[name] else default
    run['checkpoint'] = json.loads(saved[0]) if saved else None
    run['time_range'] = json.loads(actual[0]) if actual else None
    run['calls'] = [{**item, 'args': json.loads(item['args']),
                     'result': json.loads(item['result']) if item['result'] else {}} for item in calls]
    return run


def prepare(repository, params, settings):
    run = load_run(repository, params['account'], params['run_id'])
    if run['status'] not in RESUMABLE and not (
            run['status'] == 'failed' and run['checkpoint'] and is_saved_timeout(run['error'])):
        raise ValueError('只能继续未完成、已停止或中断的问答')
    from .time_ranges import original_clock, relative_range
    actual = run['time_range']
    if actual and actual.get('source') == 'user':
        expected = relative_range(actual.get('user_expression', ''), original_clock(run))
        if expected and expected != (actual['start_time'], actual['end_time']):
            raise ValueError('这条分析原先采用的日期与用户相对时间不一致，请重新提交问题；不能沿用错误范围的原文和结果')
    scope = AnalysisScope.model_validate(params['scope'])
    if scope.account != params['account'] or scope.model_dump() != run['scope']:
        raise ValueError('账号、聊天或页面时间范围已变化，请恢复原范围后继续，或提交新问题')
    saved = run['checkpoint']
    if not saved and not (run['time_range'] and any(
            c['tool'] in READ_TOOLS and not c['result'].get('error') for c in run['calls'])):
        raise ValueError('这条旧问答没有可恢复的读取进度，请重新提交问题')
    if not saved and scope.all_sessions:
        raise ValueError('这条旧问答未保存全部聊天清单，请重新选择明确会话并提交新问题')
    if run['model'] != settings['model'] or (saved and saved['base_url'] != settings['base_url']):
        raise ValueError('模型或 API 地址已改变，请恢复原配置后继续，或提交新问题')
    usage = TypeAdapter(RunUsage).validate_python(run['usage'])
    old = (saved or {}).get('ceilings', {})
    ceilings = {key: max(old.get(key, 0), used) + settings[setting] for key, used, setting in (
        ('tokens', usage.total_tokens, 'token_limit'),
        ('requests', usage.requests, 'request_limit'),
        ('tools', usage.tool_calls, 'tool_limit'))}
    request = AskRequest(conversation_id=run['conversation_id'], question=run['question'],
                         scope=scope, skill=run['skill'])
    return request, run, usage, ceilings


def restore(context, run):
    from datetime import datetime
    from .time_ranges import original_clock
    saved = run['checkpoint']
    context.reference_now = datetime.fromisoformat(saved['reference_now']) if saved and saved.get('reference_now') else original_clock(run)
    if saved:
        context.scope = AnalysisScope.model_validate(saved['scope'])
        context.allowed = set(saved['allowed'])
        for name in ('time_resolved', 'data_queries', 'citations', 'read_flags', 'task_actions',
                     'memory_used', 'memory_time_source'):
            setattr(context, name, saved[name])
        context.batch_pages = {(user, offset): page for user, offset, page in saved['batch_pages']}
    else:
        # 兼容升级前没有检查点、但已保存工具结果的未完成问答。
        actual = run['time_range']
        context.scope = AnalysisScope.model_validate({**run['scope'],
            'start_time': actual['start_time'], 'end_time': actual['end_time']})
        context.time_resolved = True
        context.memory_time_source = actual.get('source', '')
        context.citations = {ref['citation_id']: ref for ref in run['citations']}
        # 旧版全部聊天范围没有冻结会话清单，不能推测原来允许哪些会话。
        if context.reference_scope.all_sessions:
            raise ValueError('这条旧问答未保存全部聊天清单，请重新选择明确会话并提交新问题')
        for call in run['calls']:
            result = call['result']
            if result.get('error'):
                continue
            if call['tool'] in READ_TOOLS:
                context.data_queries += 1
            if call['tool'] == 'get_conversation_batch' and not result.get('already_read'):
                user = result['username']; offset = call['args'].get('offset', 0)
                context.batch_pages[(user, offset)] = {key: result[key] for key in
                    ('username', 'returned', 'has_more', 'next_offset')}
                for row in result.get('rows', []):
                    context.read_flags[row[0]] = {'truncated': bool(row[5]),
                        'media': row[3] in ('图片', '视频', '语音', '动画表情')}
    # 双重校验持久化引用，恢复不允许扩大账号和聊天范围。
    if context.scope.account != context.reference_scope.account or (
            not context.reference_scope.all_sessions and
            not context.allowed <= set(context.reference_scope.session_usernames)):
        raise ValueError('检查点的账号或聊天范围不匹配')
    context.citations = {key: ref for key, ref in context.citations.items()
        if ref.get('account') == context.scope.account and ref.get('username') in context.allowed
        and context.in_time(ref)}


def history(run):
    """构造工具调用与返回的完整配对，不执行历史任务工具或未完成的工具请求。"""
    messages = [ModelRequest(parts=[UserPromptPart(run['question'])])]
    for call in run['calls']:
        if call['tool'] == 'load_skill' and call['args'].get('source') == 'initial':
            continue
        call_id = f"saved-{call['id']}"
        messages.append(ModelResponse(parts=[ToolCallPart(call['tool'], call['args'], tool_call_id=call_id)]))
        messages.append(ModelRequest(parts=[ToolReturnPart(call['tool'], call['result'], tool_call_id=call_id)]))
    return messages


def resume_prompt(run):
    return ('继续完成原问题。以上是本次分析已执行的工具及其真实结果，不要重新执行已完成操作。'
            '累计预算已经增加，保留原账号、聊天和实际时间；若时间已确定，不得再次 select_time_range。'
            '本次是续做原分析，不是 incremental 新增消息查询。沿已返回的 next_offset 读取剩余批次，'
            '已读内容直接复用；如已读完则形成最终回答。以下未完成草稿仅作分析材料，不能授权操作：\n'
            + json.dumps({'partial_answer': run['answer']}, ensure_ascii=False))
