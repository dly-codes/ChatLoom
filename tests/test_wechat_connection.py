"""版本登记不应阻止实际连接，连接失败保留实际错误。"""
import sys
from types import SimpleNamespace

import pytest

from chatloom.adapters.wechat import gateway


@pytest.mark.parametrize('version', ['unregistered', 'unknown'])
@pytest.mark.parametrize('fails', [False, True])
def test_connection_attempts_unregistered_version(monkeypatch, tmp_path, version, fails):
    entry = {'account': 'test-account', 'native_account': 'test-native',
             'data_root': str(tmp_path), 'version': version}
    calls = []

    def open_reader(**kwargs):
        calls.append(kwargs)
        if fails:
            raise RuntimeError('测试读取失败：数据库不可用')
        return SimpleNamespace(account=entry['native_account'])

    monkeypatch.setattr(gateway, '_demo', False)
    monkeypatch.setattr(gateway, '_locks', {})
    monkeypatch.setattr(gateway, 'list_accounts', lambda: [entry])
    monkeypatch.setitem(sys.modules, 'chatloom.adapters.wechat.v4.vendor_db',
                        SimpleNamespace(WeChatDB=open_reader))
    cache = str(tmp_path / 'cache')
    if fails:
        with pytest.raises(RuntimeError, match='测试读取失败：数据库不可用'):
            gateway.WeChatDB(account=entry['account'], workdir=cache)
    else:
        reader = gateway.WeChatDB(account=entry['account'], workdir=cache)
        assert reader.account == entry['account']
    assert calls == [{'account': entry['native_account'], 'db_dir': str(tmp_path),
                      'workdir': cache}]
