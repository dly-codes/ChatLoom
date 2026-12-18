# 来源：本地已验证项目 wechat_ai/balance.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""查询服务商提供的账号余额，不根据 Token 推算可用资金。"""

import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

import httpx2


async def query_balance(settings, transport=None):
    """目前支持 DeepSeek 官方接口，兼容代理和其他服务不猜测余额地址。"""
    parsed = urlparse(settings.get("base_url", ""))
    if parsed.scheme != "https" or parsed.hostname != "api.deepseek.com" or parsed.port not in (None, 443):
        return {"supported": False, "message": "当前仅支持 DeepSeek 官方 API 余额查询。其他服务商或中转服务请到对应控制台查看，不会将中转密钥发送给 DeepSeek。"}
    if not settings.get("api_key"):
        raise ValueError("请先保存当前服务的 API Key")
    try:
        async with httpx2.AsyncClient(timeout=12, follow_redirects=False, transport=transport) as client:
            response = await client.get("https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {settings['api_key']}", "Accept": "application/json"})
        if response.status_code in (401, 403):
            raise ValueError("余额查询被拒绝，请检查已保存的 API Key 及其权限")
        if response.status_code == 429:
            raise ValueError("余额查询过于频繁，请稍后重试")
        if response.status_code != 200:
            raise ValueError(f"余额服务暂不可用（HTTP {response.status_code}），请稍后重试")
        try:
            data = response.json()
        except ValueError as exc:
            raise ValueError("服务商返回的余额信息无法解析，请稍后重试") from exc
        balances = []
        for item in data["balance_infos"]:
            def amount(name):
                value = Decimal(str(item[name]))
                if not value.is_finite():
                    raise ValueError("余额金额无效")
                return format(value, "f")
            balances.append({"currency": str(item["currency"]), "total_balance": amount("total_balance"),
                             "granted_balance": amount("granted_balance"), "topped_up_balance": amount("topped_up_balance")})
        return {"supported": True, "provider": "DeepSeek", "is_available": bool(data["is_available"]),
                "balances": balances, "queried_at": time.time(), "message": "服务商账户余额；同一账户下的其他 API Key 消耗也可能影响余额。"}
    except httpx2.TimeoutException as exc:
        raise ValueError("余额查询超时，请检查网络后重试") from exc
    except httpx2.HTTPError as exc:
        raise ValueError("余额查询连接失败，请检查网络或代理设置") from exc
    except (KeyError, TypeError, InvalidOperation) as exc:
        raise ValueError("服务商返回的余额数据格式不受支持") from exc
