"""迁入代码、许可证副本与来源清单必须一致。"""
import hashlib,json
from pathlib import Path

def test_vendor_manifest_matches_files():
    root=Path(__file__).resolve().parents[1]
    manifest=json.loads((root/'third_party/wechatauto-replica/SOURCE.json').read_text(encoding='utf-8'))
    for file in manifest['files']:
        assert hashlib.sha256((root/file['destination']).read_bytes()).hexdigest()==file['destination_sha256']
    assert 'Apache License' in (root/'LICENSE').read_text(encoding='utf-8')
    assert (root/'third_party/wechatauto-replica/LICENSE').is_file()
    assert (root/'third_party/wechatauto-replica/local-workspace.patch').is_file()

def test_full_feature_migration_manifest_matches_files():
    root=Path(__file__).resolve().parents[1]
    manifest=json.loads((root/'third_party/functional-migration/SOURCE.json').read_text(encoding='utf-8'))
    for file in manifest['files']:
        target=root/file['destination']
        assert target.is_file(),file['destination']
        assert hashlib.sha256(target.read_bytes()).hexdigest()==file['destination_sha256'],file['destination']
    assert (root/'backend/src/chatloom/ai/skills/upstream/pm-skills/LICENSE').is_file()
    assert (root/'backend/src/chatloom/ai/skills/upstream/fabric/LICENSE').is_file()
