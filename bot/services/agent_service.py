"""Resolve Telegram identities from CRM; fail closed on missing/unavailable CRM."""
import os
from urllib.parse import urlsplit
import httpx
from bot.services.crm_service import _phone


class AgentService:
    def __init__(self, base_url=None, api_key=None, *, transport=None):
        self.url=(base_url if base_url is not None else os.getenv("CRM_AUTH_URL","")).rstrip("/")
        self.key=api_key if api_key is not None else os.getenv("CRM_AUTH_API_KEY","")
        self.transport=transport
        if self.url:
            u=urlsplit(self.url)
            if (not u.hostname or u.username is not None or u.password is not None
                or u.path not in ("","/") or u.query or u.fragment
                or not (u.scheme=="https" or (u.scheme=="http" and u.hostname in {"crm","mock-crm","localhost","127.0.0.1"}))):
                raise ValueError("Invalid CRM_AUTH_URL")

    async def resolve(self, telegram_id: int) -> str | None:
        if not self.url or not self.key or type(telegram_id) is not int or telegram_id<=0:
            return None
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0),follow_redirects=False,
                                         trust_env=False,transport=self.transport) as client:
                response=await client.get(f"{self.url}/api/agents/by-telegram/{telegram_id}",
                                          headers={"Authorization":"Bearer "+self.key})
            if response.status_code!=200 or len(response.content)>16384:
                return None
            body=response.json()
            if isinstance(body,dict) and body.get("active") is True:
                return _phone(body.get("phone")) or None
        except (httpx.RequestError,ValueError):
            pass
        return None
