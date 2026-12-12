import httpx
import pytest
from bot.services.agent_service import AgentService
from bot.services.crm_service import CRMService


@pytest.mark.asyncio
async def test_live_binding_and_revocation():
    replies=[httpx.Response(200,json={"phone":"+7 (999) 123-45-67","active":True}),
             httpx.Response(404)]
    def handle(request):
        assert request.url.path=="/api/agents/by-telegram/12345"
        assert request.headers["Authorization"]=="Bearer test-key"
        return replies.pop(0)
    service=AgentService("http://crm:8000","test-key",transport=httpx.MockTransport(handle))
    assert await service.resolve(12345)=="79991234567"
    assert await service.resolve(12345) is None


@pytest.mark.asyncio
async def test_binding_fails_closed():
    def handle(request):
        raise httpx.ConnectError("unavailable")
    service=AgentService("http://crm:8000","test-key",transport=httpx.MockTransport(handle))
    assert await service.resolve(12345) is None
    with pytest.raises(ValueError):
        AgentService("http://external.example","test-key")


def test_external_never_uses_local_key(monkeypatch):
    monkeypatch.setenv("CRM_LOCAL_API_KEY","local-secret")
    monkeypatch.delenv("CRM_API_KEY",raising=False)
    assert CRMService("https://crm.example/public/client/add-note")._api_key==""
    assert CRMService("http://crm:8000/public/client/add-note")._api_key=="local-secret"
