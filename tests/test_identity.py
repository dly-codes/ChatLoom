"""直接读取切换不能改变已建立的账号身份。"""
from chatloom.domain.identity import stable_id

def test_stable_identity_is_compatible():
    assert stable_id('demo','account')=='c173c816-4c5d-5649-b3fd-a2a9ddeb49d2'
