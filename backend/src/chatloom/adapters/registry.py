"""显式适配器注册表，未知版本不自动降级。"""
from chatloom.domain.models import SourceError

def adapter(provider):
    if provider=='demo':
        from .demo import DemoSource
        return DemoSource()
    if provider=='wechat':
        from .wechat.v4.adapter import WeChatV4Source
        return WeChatV4Source()
    raise SourceError('未知数据源适配器')
