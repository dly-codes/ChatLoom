"""分段模型仅使用本段短引用，返回后严格还原为真实消息身份。"""
import re

REFERENCE = re.compile(r'\[W:([^\]\r\n]*)\]', re.IGNORECASE)


def alias_payload(payload, allowed):
    aliases = {f'r{index+1}': key for index, key in enumerate(sorted(allowed))}
    reverse = {key: alias for alias, key in aliases.items()}
    result = dict(payload)
    for field in ('messages', 'background'):
        if field in payload:
            result[field] = [{**entry, 'id': reverse[entry['id']]} for entry in payload[field]]
    if 'sections' in payload:
        result['sections'] = [{**section, 'analysis': REFERENCE.sub(
            lambda match: '[W:' + reverse[match[1]] + ']' if match[1] in reverse else match[0],
            section['analysis'])} for section in payload['sections']]
    return result, aliases


def restore_references(text, aliases, allowed):
    """只做确定性映射，不猜测错别ID，也不静默删除未知引用。"""
    invalid = set()
    def replace(match):
        token = match[1].strip().lower()
        key = aliases.get(token, token)
        if key not in allowed:
            invalid.add(token)
            return match[0]
        return '[W:' + key + ']'
    return REFERENCE.sub(replace, text), invalid
