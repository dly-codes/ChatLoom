"""预算持久化与无聊天内容的连接诊断回归。"""
import asyncio
import httpx
import pytest
from chatloom.ai.repository import Repository
from chatloom.ai.settings import budget_settings, test_connection as probe

def test_budget_defaults_validation_and_persistence(tmp_path):
    repo=Repository(tmp_path)
    assert repo.get_settings()["request_limit"]==20
    assert 'summary_concurrency' not in repo.get_settings()
    settings=repo.save_settings({"model":"example","base_url":"https://example.test/v1","request_limit":51,"token_limit":300000,"tool_limit":100,"dashboard_request_limit":120,"dashboard_token_limit":800000})
    assert settings["request_limit"]==51
    assert Repository(tmp_path).get_settings()["dashboard_token_limit"]==800000
    assert "api_key" not in settings
    assert 'summary_concurrency' not in settings
    # 已保存的旧上限与旧客户端参数不再影响调度或公开设置。
    with repo.connection() as conn:
        conn.execute("UPDATE settings SET data=json_set(data,'$.summary_concurrency',1) WHERE id=1")
    assert 'summary_concurrency' not in Repository(tmp_path).get_settings()
    saved = repo.save_settings({'model':'example','base_url':'https://example.test/v1','summary_concurrency':4})
    assert 'summary_concurrency' not in saved
    for value in [0,1.5,True,1001]:
        with pytest.raises(ValueError):budget_settings({"request_limit":value})

def test_connection_uses_unsaved_form_and_keeps_key_private(monkeypatch,tmp_path):
    repo=Repository(tmp_path)
    original=repo.get_settings()
    async def post(self,url,**kwargs):
        assert url=="https://example.test/v1/chat/completions"
        assert kwargs["json"]["model"]=="unsaved-model"
        assert kwargs["json"]["messages"]==[{"role":"user","content":"Reply OK."}]
        assert kwargs["headers"]["Authorization"]=="Bearer private-key"
        return httpx.Response(200,json={"choices":[{"message":{"content":"OK"}}]})
    monkeypatch.setattr(httpx.AsyncClient,"post",post)
    result=asyncio.run(probe(repo,{"model":"unsaved-model","base_url":"https://example.test/v1","api_key":"private-key"}))
    assert result["ok"]
    assert "private-key" not in str(result)
    assert repo.get_settings()==original

def test_connection_errors_do_not_expose_provider_body(monkeypatch,tmp_path):
    async def post(*args,**kwargs):return httpx.Response(401,text="private-key")
    monkeypatch.setattr(httpx.AsyncClient,"post",post)
    result=asyncio.run(probe(Repository(tmp_path),{"model":"x","base_url":"https://example.test/v1","api_key":"private-key"}))
    assert not result["ok"] and "401" in result["message"]
    assert "private-key" not in str(result)
