from __future__ import annotations

import asyncio
import secrets
import time

import httpx


class MailTmError(RuntimeError):
    pass


def members(document) -> list:
    return document if isinstance(document, list) else document.get("hydra:member", [])


def normalize_message(document: dict, body_limit: int = 20_000) -> dict:
    text = document.get("text") or document.get("html") or document.get("intro") or ""
    if isinstance(text, list):
        text = "\n".join(str(part) for part in text)
    sender = document.get("from") or {}
    return {
        "id": document.get("id"),
        "from": sender.get("address", sender.get("name", "unknown")) if isinstance(sender, dict) else str(sender),
        "subject": str(document.get("subject", ""))[:1000],
        "date": document.get("createdAt") or document.get("date"),
        "body": str(text)[:body_limit],
        "truncated": len(str(text)) > body_limit,
        "attachments": [
            {"filename": item.get("filename"), "content_type": item.get("contentType"), "size": item.get("size")}
            for item in document.get("attachments", [])
        ],
    }


class MailTm:
    def __init__(self):
        self._client = httpx.AsyncClient(
            base_url="https://api.mail.tm",
            headers={"Accept": "application/json", "User-Agent": "ScopedBugBountyAutomation/1.0"},
            timeout=httpx.Timeout(30, connect=10),
            follow_redirects=False,
        )
        self._mailboxes: dict[str, dict] = {}
        self._domain = None
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        async with self._lock:
            delay = 1.0 - (time.monotonic() - self._last_request)
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                response = await self._client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                self._last_request = time.monotonic()
                raise MailTmError("temporary-mail provider is unavailable") from exc
            self._last_request = time.monotonic()
        if response.status_code >= 400:
            raise MailTmError(f"temporary-mail provider returned HTTP {response.status_code}")
        return response

    async def close(self):
        await self._client.aclose()

    async def create(self, run_id: str) -> dict:
        if not self._domain:
            response = await self._request("GET", "/domains")
            domains = [item["domain"] for item in members(response.json()) if item.get("isActive")]
            if not domains:
                raise MailTmError("temporary-mail provider has no active domains")
            self._domain = domains[0]
        address = f"{secrets.token_hex(8)}@{self._domain}"
        password = secrets.token_urlsafe(24)
        await self._request("POST", "/accounts", json={"address": address, "password": password})
        response = await self._request("POST", "/token", json={"address": address, "password": password})
        token = response.json()["token"]
        mailbox_id = secrets.token_hex(12)
        self._mailboxes[f"{run_id}:{mailbox_id}"] = {
            "address": address, "password": password, "token": token, "expires": time.time() + 86400,
        }
        return {"mailbox_id": mailbox_id, "address": address, "expires_in_seconds": 86400}

    def _mailbox(self, run_id: str, mailbox_id: str) -> dict:
        mailbox = self._mailboxes.get(f"{run_id}:{mailbox_id}")
        if not mailbox or mailbox["expires"] < time.time():
            raise MailTmError("mailbox is unknown or expired")
        return mailbox

    async def read(self, run_id: str, mailbox_id: str, wait_seconds: int = 0, limit: int = 5) -> list[dict]:
        mailbox = self._mailbox(run_id, mailbox_id)
        wait_seconds = min(60, max(0, wait_seconds))
        limit = min(10, max(1, limit))
        deadline = time.monotonic() + wait_seconds
        headers = {"Authorization": f"Bearer {mailbox['token']}"}
        while True:
            response = await self._request("GET", "/messages", headers=headers)
            summaries = members(response.json())
            if summaries or time.monotonic() >= deadline:
                break
            await asyncio.sleep(2)
        messages = []
        for summary in summaries[:limit]:
            response = await self._request("GET", f"/messages/{summary['id']}", headers=headers)
            messages.append(normalize_message(response.json()))
        return messages
