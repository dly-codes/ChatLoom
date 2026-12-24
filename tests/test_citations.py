"""短引用映射只改变模型输入，不改变持久化身份或放宽范围。"""
from chatloom.ai.citations import alias_payload, restore_references


A = 'aaaaaaaaaaaaaaaa'
B = 'bbbbbbbbbbbbbbbb'


def test_extract_aliases_restore_to_real_sources_without_mutation():
    payload = {'messages': [{'id': B, 'text': '人工材料乙'}, {'id': A, 'text': '人工材料甲'}]}
    local, aliases = alias_payload(payload, {A, B})
    assert [entry['id'] for entry in local['messages']] == ['r2', 'r1']
    assert payload['messages'][0]['id'] == B
    restored, invalid = restore_references('结论[W:r2]及[W:R1]。', aliases, {A, B})
    assert restored == f'结论[W:{B}]及[W:{A}]。' and not invalid


def test_merge_aliases_and_unknown_references_are_strict():
    payload = {'sections': [{'analysis': f'人工结论[W:{A}]'}]}
    local, aliases = alias_payload(payload, {A})
    assert local['sections'][0]['analysis'] == '人工结论[W:r1]'
    restored, invalid = restore_references(f'结论[W:r1][W:r2][W:{B}][W:unknown]', aliases, {A})
    assert f'[W:{A}]' in restored
    assert invalid == {'r2', B, 'unknown'}
    assert '[W:r2]' in restored


def test_alias_namespace_is_local_to_each_segment():
    _, first = alias_payload({'messages': [{'id': A}]}, {A})
    _, second = alias_payload({'messages': [{'id': B}]}, {B})
    assert restore_references('[W:r1]', first, {A}) == (f'[W:{A}]', set())
    assert restore_references('[W:r1]', second, {B}) == (f'[W:{B}]', set())
