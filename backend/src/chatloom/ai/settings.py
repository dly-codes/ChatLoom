"""模型预算与连接诊断；诊断不会读取微信或修改配置。"""
import time
from urllib.parse import urlparse
import httpx

BUDGETS = {
    "request_limit": (20, 1, 1000),
    "token_limit": (120000, 1000, 10000000),
    "tool_limit": (40, 1, 5000),
    "dashboard_request_limit": (80, 1, 1000),
    "dashboard_token_limit": (400000, 1000, 10000000),
}

def budget_settings(data):
    result = {}
    for name, (default, minimum, maximum) in BUDGETS.items():
        value = data.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f"{name} 必须是 {minimum} 至 {maximum} 的整数")
        result[name] = value
    return result

async def test_connection(repository, params):
    # 留空沿用已保存密钥，但不会将密钥返回页面或输出服务商错误正文。
    settings = repository.get_settings(reveal=True)
    model = str(params.get("model", "")).strip()
    url = str(params.get("base_url", "")).strip().rstrip("/")
    parsed = urlparse(url)
    if not model or parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("请填写模型名称和有效的 API 根地址")
    key = str(params.get("api_key", "")).strip() or ("" if params.get("clear_key") else settings.get("api_key", ""))
    if not key:
        raise ValueError("请填写 API Key；本地服务可填写其要求的占位值")
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            response = await client.post(url + "/chat/completions", headers={"Authorization": "Bearer " + key},
                json={"model": model, "messages": [{"role": "user", "content": "Reply OK."}], "max_tokens": 16, "stream": False})
        if response.status_code >= 300:
            code = response.status_code
            hint = {401: "密钥无效或未授权", 403: "无访问权限", 404: "检查 API 地址或模型名称", 429: "服务限流或余额不足"}.get(code, "服务未接受测试请求")
            return {"ok": False, "message": f"HTTP {code}：{hint}"}
        data = response.json()
        if not isinstance(data, dict) or not data.get("choices"):
            return {"ok": False, "message": "接口已响应，但不是有效的 Chat Completions 结果"}
        return {"ok": True, "message": "连接成功，模型接口已响应（未验证工具调用或流式能力）", "elapsed_ms": round((time.monotonic()-started)*1000)}
    except httpx.TimeoutException:
        return {"ok": False, "message": "连接超时，请检查地址、代理或网络"}
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "message": "连接失败或响应格式无效，请检查 API 地址与网络"}
