# 部分实现源自本地已验证项目 wechat_ai/task_runner.py、wechat_ai/service.py；ChatLoom修改：普通问答自动分段、流式事件与续跑适配，来源详见functional-migration清单。
"""大范围问答总结：独立分段提取、分层汇总及必要检查点，不累积原文模型上下文。"""
import asyncio
import json
import re
import time
from dataclasses import asdict

from pydantic_ai import Agent, ModelRetry
from pydantic_ai.exceptions import ContentFilterError, UsageLimitExceeded
from pydantic_ai.usage import UsageLimits, RunUsage

from chatloom.application.chat_reader import parse_message_content
from .agent import create_model
from .continuation import checkpoint
from .errors import public_model_error, is_timeout_error, model_error_code
from .segmentation import add_merges, entry_size, message_parts, add_boundary_context
from .parallel import RequestBudget, run_ready_nodes
from .summary_rules import stage_rules
from .tools import SKILLS
from .citations import alias_payload, restore_references

MODEL_REQUEST_TIMEOUT = 180
SEGMENT_TIMEOUT = 360


class SegmentFailure(Exception):
    """携带本节点的受控提示，防止并发校验错误串到其他节点。"""
    def __init__(self, cause, public_message=None):
        super().__init__('分段执行失败')
        self.cause = cause
        self.public_message = public_message


def load_plan(repository, run_id):
    with repository.connection() as conn:
        row = conn.execute('SELECT data FROM chat_analysis_plans WHERE run_id=?', (run_id,)).fetchone()
    return json.loads(row[0]) if row else None


async def should_segment(request, context):
    if request.skill not in ('conversation-summary', 'meeting-summary', 'knowledge-extraction', 'cross-chat-analysis'):
        return False
    if not re.search(r'总结|汇总|梳理|纪要|概览|提炼', request.question):
        return False
    if context.memory_used or context.task_actions or context.memory_time_source in ('previous', 'incremental'):
        return False
    if re.search(r'(创建|修改|暂停|恢复|删除|管理|定时).{0,12}任务', request.question):
        return False
    if any(page.get('has_more') for page in context.batch_pages.values()):
        return True
    if any(flag.get('truncated') for flag in context.read_flags.values()):
        return True
    if getattr(context, '_summary_size_checked', False):
        return False
    context._summary_size_checked = True

    def large():
        with context.lock:
            count = 0
            for user in sorted(context.allowed):
                context.check(user)
                if hasattr(context.db, 'get_message_stats'):
                    stats = context.db.get_message_stats(user, context.scope.start_time, context.scope.end_time)
                    count += stats.get('count', 0) or 0
                    if count > 500:
                        return True
        return False
    return await asyncio.to_thread(large)


async def run_segmented_chat(service, request, settings, context, cid, rid, usage, ceilings, event):
    repo = service.repository
    plan = load_plan(repo, rid)
    if plan is None:
        mode = {'meeting-summary': '优先按议题、已确认决定、行动项及未决问题组织。',
                'knowledge-extraction': '优先按可复用知识、方法、适用条件和限制组织。',
                'cross-chat-analysis': '按聊天保留背景、冲突与变化，不能把跨群相似观点当作共识。',
                'conversation-summary': '先给重点，再按主题说明背景、观点、结果和未决问题。'}[request.skill]
        instructions = '\n当前模式：' + SKILLS[request.skill] + '。' + mode + '\n范围与原文已由程序准备，直接分析输入材料，不要求用户重新提供消息。'
        rules = {kind: stage_rules(kind) + instructions for kind in ('extract', 'merge')}
        plan = {'version': 1, 'model': settings['model'], 'base_url': settings['base_url'],
                'ready': False, 'nodes': [], 'groups': [], 'rules': rules,
                'coverage_until': min(context.scope.end_time or int(context.reference_now.timestamp()),
                                      int(context.reference_now.timestamp())), 'scope': context.scope.model_dump()}
        plan['groups'] = [{'username': user, 'name': context.names.get(user, user), 'offset': 0,
            'message_count': 0, 'snapshot_done': False, 'pending': [], 'pending_size': 0}
            for user in sorted(context.allowed)]
    status = 'running'; error = None
    active_nodes = set()
    budget = RequestBudget(usage, ceilings)
    with repo.connection() as conn:
        sequence = conn.execute('SELECT COALESCE(MAX(sequence),0) FROM model_calls WHERE run_id=?', (rid,)).fetchone()[0]

    def answer():
        if status != 'completed':
            return ''
        roots = [n['answer'] for n in plan['nodes'] if n.get('root') and n.get('answer') is not None]
        if roots:
            return roots[0]
        return ''

    def publish(stage):
        done_nodes = [n for n in plan['nodes'] if n['kind'] == 'extract' and n.get('answer') is not None]
        pending = {m['id'] for n in plan['nodes'] if n['kind'] == 'extract' and n.get('answer') is None for m in n['messages']}
        processed = {m['id'] for n in done_nodes for m in n['messages']} - pending
        data = {'mode': 'segmented', 'stage': stage, 'dispatch_mode': 'budget_and_dependencies',
                'active_requests': len(active_nodes), 'reserved_tokens': budget.tokens, 'done': sum(n.get('answer') is not None for n in plan['nodes']),
                'total': len(plan['nodes']), 'snapshot_messages': sum(g['message_count'] for g in plan['groups']),
                'coverage_until': plan['coverage_until'], 'selected_chats': len(context.allowed),
                'queried_chats': sum(g['message_count'] > 0 for g in plan['groups']), 'read_messages': len(processed),
                'truncated_messages': 0, 'media_messages': sum(context.read_flags.get(key, {}).get('media', False) for key in processed),
                'note': '分段独立分析；原文数量按完成分析的消息去重统计，准备快照不等于已分析。媒体仅作占位。'}
        plan['progress'] = data
        text = answer()
        refs = [ref for key, ref in context.citations.items() if f'[W:{key}]' in text]
        with repo.connection() as conn:
            conn.execute('INSERT OR REPLACE INTO chat_analysis_plans VALUES(?,?)',
                         (rid, json.dumps(plan, ensure_ascii=False)))
        repo.progress(rid, status=status, answer=text, error=error,
                      citations=json.dumps(refs, ensure_ascii=False), usage=json.dumps(asdict(usage), default=str))
        repo.read_coverage(rid, data)
        checkpoint(repo, context, settings, ceilings)
        event('analysis_progress', {'answer': '', 'citations': [], 'coverage': data,
                                   'usage': asdict(usage), 'limits': ceilings})
        return text, refs

    def flush(group):
        if group['pending']:
            plan['nodes'].append({'id': len(plan['nodes']), 'kind': 'extract',
                'username': group['username'], 'label': group['name'], 'messages': group['pending'], 'answer': None})
        group['pending'] = []; group['pending_size'] = 0

    def prepare_node(node):
        if node['kind'] == 'extract':
            background = node.get('background', [])
            payload = {'goal': request.question, 'chat': node['label'],
                       'messages': node['messages'], 'background': background}
            allowed = {entry['id'] for entry in node['messages'] + background}
        else:
            children = [plan['nodes'][index] for index in node['deps']]
            payload = {'goal': request.question, 'sections': [{'chat': child['label'], 'analysis': child['answer']} for child in children]}
            allowed = {key for child in children for key in re.findall(r'\[W:([a-f0-9]+)\]', child['answer'])}
        model_payload, aliases = alias_payload(payload, allowed)
        prompt = json.dumps(model_payload, ensure_ascii=False, separators=(',', ':'))
        rules = plan['rules'][node['kind']] + ('\n这是最终报告，先给重点再按主题展开。' if node.get('root') else '\n这是中间证据笔记，保留引用及未决问题。')
        rules += '\nbackground仅是相邻分段背景，可能截取且不计入本段覆盖；结合原消息时间理解，不依据输入先后猜测事件顺序。不要把背景当作本段新增事实。'
        rules += '\n本次输入使用短引用编号，如 [W:r1]。只可使用本次输入中实际提供的编号，程序会还原真实消息引用。r1等仅代表消息引用，绝不是人名；不要编造长ID或跨段沿用编号。'
        return {'prompt': prompt, 'rules': rules, 'aliases': aliases, 'allowed': allowed,
                'reserve': len(prompt)+len(rules)+4000}

    def failure_priority(exc):
        cause = exc.cause if isinstance(exc, SegmentFailure) else exc
        if isinstance(cause, ContentFilterError):
            return 0
        return 2 if is_timeout_error(cause) or isinstance(cause, UsageLimitExceeded) else 1

    async def execute_node(node, prepared):
        nonlocal sequence
        if context.cancelled.is_set():
            raise asyncio.CancelledError()
        active_nodes.add(node['id'])
        local_usage = RunUsage()
        validation_failure = None
        stage = ('分段分析：' if node['kind'] == 'extract' else '分层汇总：') + node['label']
        agent = Agent(model, instructions=prepared['rules'], retries=0,
                      model_settings={'max_tokens': 4000, 'timeout': MODEL_REQUEST_TIMEOUT})
        @agent.output_validator
        def validate(text: str) -> str:
            nonlocal validation_failure
            if not text.strip():
                validation_failure = {'error_code': 'empty_output', 'message': '模型未给出非空的分段分析结果。'}
                raise ModelRetry('分析结果不能为空')
            restored, invalid = restore_references(text, prepared['aliases'], prepared['allowed'])
            if invalid:
                validation_failure = {'error_code': 'invalid_citations', 'invalid_citation_count': len(invalid),
                    'message': f'模型回答包含{len(invalid)}个不属于本段输入的消息引用，结果未采纳；已完成分段已保留。'}
                raise ModelRetry('引用必须来自当前分段或下级结果')
            return restored
        sequence += 1; started = time.monotonic(); stream = None
        record = {'sequence': sequence, 'node_id': node['id'], 'model': settings['model'], 'status': 'running',
                  'started_at': time.time(),
                  'tools': [], 'stage': stage, 'input_tokens': None, 'output_tokens': None,
                  'total_tokens': None, 'elapsed_ms': None, 'usage_reported': False}
        repo.model_call(rid, record); event('model_call', {'call': record, 'usage': asdict(usage)})
        publish(stage)
        try:
            async with agent.iter(prepared['prompt'], usage=local_usage,
                    usage_limits=UsageLimits(request_limit=1), timeout=SEGMENT_TIMEOUT) as run:
                async for graph_node in run:
                    if Agent.is_model_request_node(graph_node):
                        async with graph_node.stream(run.ctx) as stream:
                            async for item in stream:
                                if context.cancelled.is_set():
                                    raise asyncio.CancelledError()
                result = run.result
                if result is None:
                    raise ValueError('模型未返回本段分析结果')
                if result.response.finish_reason == 'content_filter':
                    raise ContentFilterError('模型服务终止生成')
                if result.response.finish_reason in ('length', 'error'):
                    raise UsageLimitExceeded('本段输出未完整返回，已完成分段保留，可继续分析。')
                node['answer'] = result.output
                node.pop('failure', None)
                record['status'] = 'completed'
        except Exception as exc:
            record['failure_type'] = type(exc).__name__
            record['error_code'] = validation_failure['error_code'] if validation_failure else model_error_code(exc)
            if validation_failure:
                record.update({key: value for key, value in validation_failure.items() if key != 'message'})
            node['failure'] = {key: record[key] for key in ('failure_type', 'error_code', 'invalid_citation_count') if key in record}
            if is_timeout_error(exc):
                record['status'] = 'timed_out'
            raise SegmentFailure(exc, validation_failure['message'] if validation_failure else None) from exc
        finally:
            record['finished_at'] = time.time()
            record['elapsed_ms'] = round((time.monotonic()-started)*1000)
            if record['status'] == 'running':
                record['status'] = 'interrupted'
            if stream is not None:
                response = stream.response; measured = response.usage
                record['finish_reason'] = response.finish_reason
                record['usage_reported'] = not measured.unmeasured_requests and (record['status'] == 'completed' or measured.total_tokens > 0)
                if record['usage_reported']:
                    record.update(input_tokens=measured.input_tokens, output_tokens=measured.output_tokens,
                        total_tokens=measured.total_tokens, reasoning_tokens=measured.output_reasoning_tokens,
                        cache_read_tokens=measured.cache_read_tokens)
            if not record['usage_reported'] and not local_usage.unmeasured_requests:
                local_usage.unmeasured_requests += 1
            usage.incr(local_usage)
            active_nodes.discard(node['id'])
            repo.model_call(rid, record); event('model_call', {'call': record, 'usage': asdict(usage)})
            publish(stage)

    try:
        publish('准备分段分析')
        if plan['model'] != settings['model'] or plan['base_url'] != settings['base_url']:
            raise ValueError('模型或 API 地址已改变，请恢复原配置后继续')
        model = service.model or create_model(settings)
        if not plan['ready']:
            for group in plan['groups']:
                if group['snapshot_done']:
                    continue
                user = group['username']; context.check(user)
                while True:
                    if context.cancelled.is_set():
                        raise asyncio.CancelledError()
                    def read():
                        with context.lock:
                            return context.db.get_messages(user, limit=500, offset=group['offset'],
                                start_time=context.scope.start_time, end_time=plan['coverage_until'])
                    rows = await asyncio.to_thread(read)
                    for row in rows:
                        item = context.present(user, row)
                        media = context.read_flags[item['citation_id']]['media']
                        text = item['content'] if media else parse_message_content(row.get('content'), row.get('type', ''))['summary']
                        context.read_flags[item['citation_id']]['truncated'] = False
                        for entry in message_parts(item['citation_id'], item['create_time'], item['sender_name'], text):
                            size = entry_size(entry)
                            if group['pending'] and (group['pending_size']+size > 18000 or len(group['pending']) >= 200):
                                flush(group)
                            group['pending'].append(entry); group['pending_size'] += size
                        group['message_count'] += 1
                    context.data_queries += 1
                    group['offset'] += len(rows)
                    if len(rows) < 500:
                        flush(group); group['snapshot_done'] = True
                    publish('准备消息快照：' + group['name'])
                    if group['snapshot_done']:
                        break
            roots = []
            for group in plan['groups']:
                children = [n['id'] for n in plan['nodes'] if n['kind'] == 'extract' and n['username'] == group['username']]
                roots.extend(add_merges(plan['nodes'], children, group['name']))
            roots = add_merges(plan['nodes'], roots, '跨聊天综合分析')
            if roots:
                plan['nodes'][roots[0]]['root'] = True
            plan['ready'] = True
            publish('消息快照已保存')
        if not plan.get('boundary_context_version'):
            add_boundary_context(plan['nodes'])
            plan['boundary_context_version'] = 1
            publish('分段边界背景已准备')
        await run_ready_nodes(plan['nodes'], budget, prepare_node, execute_node, failure_priority)
        status = 'completed'
        if not plan['nodes']:
            plan['nodes'] = [{'id': 0, 'kind': 'merge', 'root': True, 'answer': '所选聊天在指定时间范围内没有消息。'}]
    except asyncio.CancelledError:
        context.cancelled.set(); status = 'cancelled'; error = '已停止，已完成分段已保存，可以继续原分析。'
    except UsageLimitExceeded as exc:
        status = 'incomplete'; error = str(exc)
    except Exception as exc:
        cause = exc.cause if isinstance(exc, SegmentFailure) else exc
        status = 'incomplete' if is_timeout_error(cause) or isinstance(cause, UsageLimitExceeded) else 'failed'
        error = exc.public_message if isinstance(exc, SegmentFailure) and exc.public_message else public_model_error(cause) or str(cause)
    if error and settings.get('api_key'):
        error = error.replace(settings['api_key'], '[已隐藏密钥]')
    text, refs = publish('已完成' if status == 'completed' else '已停止' if status == 'cancelled' else '分析未完成')
    event({'completed': 'run_completed', 'incomplete': 'run_incomplete', 'cancelled': 'run_cancelled'}.get(status, 'run_failed'),
          {'answer': text, 'citations': refs, 'error': error, 'can_resume': status in ('incomplete', 'cancelled')})
