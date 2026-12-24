# 来源：本地已验证项目 wechat_ai/task_runner.py；ChatLoom修改：抽取共用拆分及汇总计划，保留原功能，来源详见functional-migration清单。
"""问答与自动任务共用的消息拆分和分层汇总计划。"""
import json


def message_parts(citation_id, sent_at, sender, text):
    for start in range(0, max(1, len(text)), 4000):
        yield {'id': citation_id, 'time': sent_at, 'sender': sender,
               'text': text[start:start+4000], 'part': start//4000+1}


def entry_size(entry):
    return len(json.dumps(entry, ensure_ascii=False, separators=(',', ':'), default=str))


def add_merges(nodes, children, label):
    """每个汇总节点最多接收三份下级结果，防止最终层重新塞入全部原文。"""
    while len(children) > 1:
        following = []
        for index in range(0, len(children), 3):
            deps = children[index:index+3]
            if len(deps) == 1:
                following.extend(deps)
                continue
            node = {'id': len(nodes), 'kind': 'merge', 'username': '',
                    'label': label, 'deps': deps, 'answer': None}
            nodes.append(node); following.append(node['id'])
        children = following
    return children


def add_boundary_context(nodes, max_entries=5, max_chars=2000):
    """相邻分段仅提供少量背景，独立标记且不计入本段消息覆盖。"""
    groups = {}
    for node in nodes:
        if node['kind'] == 'extract':
            groups.setdefault(node['username'], []).append(node)
    for parts in groups.values():
        for index, node in enumerate(parts):
            if node.get('answer') is not None:
                continue
            own = {(entry['id'], entry.get('part', 1)) for entry in node['messages']}
            before = list(reversed(parts[index-1]['messages'])) if index else []
            after = list(parts[index+1]['messages']) if index+1 < len(parts) else []
            candidates = []
            for offset in range(max(len(before), len(after))):
                for side in (before, after):
                    if offset < len(side):
                        candidates.append(side[offset])
            background = []; chars = 0; seen = set(own)
            for entry in candidates:
                key = (entry['id'], entry.get('part', 1))
                if key in seen:
                    continue
                if len(background) >= max_entries or chars >= max_chars:
                    break
                text = entry['text'][:max_chars-chars]
                background.append({**entry, 'text': text, 'context_only': True,
                                   'context_truncated': len(text) < len(entry['text'])})
                chars += len(text); seen.add(key)
            node['background'] = background
