from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import tempfile
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse

import database as db
from scope import Scope, ScopeError
from tempmail import MailTm

mcp = FastMCP("scoped-bug-bounty-tools", stateless_http=True, streamable_http_path="/")
current_role: ContextVar[str | None] = ContextVar("current_role", default=None)
ROLE_TOKENS = {
    os.environ.get("MCP_TOKEN_RECON", ""): "recon",
    os.environ.get("MCP_TOKEN_WEBAPP", ""): "webapp",
    os.environ.get("MCP_TOKEN_BROWSER", ""): "browser",
    os.environ.get("MCP_TOKEN_LATERAL", ""): "lateral",
    os.environ.get("MCP_TOKEN_VALIDATOR", ""): "validator",
}
ROLE_TOKENS.pop("", None)
RATE_LIMIT = float(os.environ.get("REQUESTS_PER_SECOND", "1"))
MAX_RESULTS = int(os.environ.get("MAX_ENUM_RESULTS", "100"))
EVIDENCE_ROOT = Path("/evidence")
_rate_lock = asyncio.Lock()
_last_request: dict[str, float] = {}
# Credentials arrive from n8n's encrypted credential vault and live only here.
_credential_grants: dict[str, tuple[float, list[dict]]] = {}
mailtm = MailTm()


class MCPAuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/mcp"):
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        authorization = headers.get(b"authorization", b"").decode()
        token = authorization.removeprefix("Bearer ")
        role = ROLE_TOKENS.get(token)
        if not role:
            response = JSONResponse({"error": "unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return
        reset = current_role.set(role)
        try:
            await self.app(scope, receive, send)
        finally:
            current_role.reset(reset)


def store_credential_grant(run_id: str, accounts: list[dict]):
    _credential_grants[run_id] = (time.time() + 7200, accounts)


def revoke_credential_grant(run_id: str):
    _credential_grants.pop(run_id, None)


def has_credential_grant(run_id: str) -> bool:
    expiry, accounts = _credential_grants.get(run_id, (0, []))
    return expiry >= time.time() and len(accounts) == 2


def _account(run_id: str, index: int) -> dict:
    expiry, accounts = _credential_grants.get(run_id, (0, []))
    if expiry < time.time() or index not in (0, 1) or index >= len(accounts):
        raise ValueError("test-account grant is missing or expired; dispatch again through n8n")
    return accounts[index]


def _mask(run_id: str, text: str) -> str:
    _, accounts = _credential_grants.get(run_id, (0, []))
    for account in accounts:
        for key in ("username", "password"):
            secret = str(account.get(key, ""))
            if secret:
                text = text.replace(secret, f"[REDACTED_{key.upper()}]")
    return text


def _redact(value):
    sensitive = re.compile(r"pass|token|secret|authorization|cookie|session|api.?key", re.I)
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if sensitive.search(k) else _redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _safe_body(run_id: str, body: str) -> str:
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return _mask(run_id, body)
    return json.dumps(_redact(parsed))


def _require_run(run_id: str, allowed_roles: set[str]) -> tuple[dict, Scope]:
    role = current_role.get()
    if role not in allowed_roles:
        raise ValueError(f"role {role} cannot use this tool")
    if not re.fullmatch(r"[0-9a-f-]{36}", run_id):
        raise ValueError("invalid run ID")
    run = db.get_run(run_id)
    if not run:
        raise ValueError("unknown run")
    allowed_statuses = (
        {"validating"}
        if role == "validator"
        else {"testing", "pause_requested", "cancel_requested"}
    )
    if run["status"] not in allowed_statuses:
        raise ValueError(f"run is not in an allowed state for {role}")
    return run, Scope.load(run["scope_path"])


async def _rate_limit(role: str, host: str):
    key = f"{role}:{host}"
    async with _rate_lock:
        now = time.monotonic()
        delay = (1.0 / RATE_LIMIT) - (now - _last_request.get(key, 0))
        if delay > 0:
            await asyncio.sleep(delay)
        _last_request[key] = time.monotonic()


def _write_evidence(run_id: str, kind: str, payload: dict) -> str:
    evidence_id = str(uuid.uuid4())
    directory = EVIDENCE_ROOT / run_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{evidence_id}.json"
    temporary = directory / f".{evidence_id}.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False))
    temporary.replace(path)
    return db.save_evidence(run_id, kind, str(path), {"content_type": "application/json"})


async def _run_command(command: list[str], timeout: int = 120) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": "/tmp"},
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        raise ValueError(f"{command[0]} timed out")
    return process.returncode, stdout.decode(errors="replace")[:2_000_000], stderr.decode(errors="replace")[:4000]


@mcp.tool()
async def http_probe(run_id: str, url: str, method: str = "GET", headers: dict | None = None, body: str | None = None) -> dict:
    """Make one scoped, non-redirecting HTTP request and save its raw evidence pair."""
    _, scope_document = _require_run(run_id, {"recon", "webapp", "validator"})
    url = scope_document.check_url(url)
    method = method.upper()
    if method not in ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH"):
        raise ValueError("HTTP method is not permitted")
    if body and len(body.encode()) > 65536:
        raise ValueError("request body is too large")
    request_headers = {"User-Agent": f"ScopedBugBountyAutomation/1.0 ({os.environ.get('SECURITY_CONTACT', 'no-contact')})"}
    forbidden = {"host", "authorization", "cookie", "content-length", "connection", "transfer-encoding", "proxy-authorization"}
    for key, value in (headers or {}).items():
        if key.lower() in forbidden or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", key) or len(str(value)) > 8192:
            raise ValueError("unsafe request header")
        request_headers[key] = str(value)
    await _rate_limit(current_role.get() or "unknown", urlsplit(url).hostname or "")
    async with httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(25, connect=10)) as client:
        async with client.stream(method, url, headers=request_headers, content=body) as response:
            chunks, size, truncated = [], 0, False
            async for chunk in response.aiter_bytes():
                if size + len(chunk) > 1_000_000:
                    chunks.append(chunk[:1_000_000 - size])
                    truncated = True
                    break
                chunks.append(chunk)
                size += len(chunk)
            raw = b"".join(chunks).decode(errors="replace")
            response_headers = _redact(dict(response.headers.items()))
            evidence = {
                "request": {"method": method, "url": url, "headers": _redact(request_headers), "body": _safe_body(run_id, body or "")},
                "response": {"status": response.status_code, "headers": response_headers, "body": _safe_body(run_id, raw), "truncated": truncated},
            }
            evidence_id = _write_evidence(run_id, "http", evidence)
            return {"evidence_id": evidence_id, **evidence["response"]}


@mcp.tool()
async def subdomain_enum(run_id: str, domain: str) -> dict:
    """Run passive subfinder/amass enumeration and scoped httpx fingerprinting."""
    _, scope_document = _require_run(run_id, {"recon"})
    if "://" in domain:
        domain = urlsplit(domain).hostname or ""
    domain = domain.lower().rstrip(".").removeprefix("*.")
    scope_document.check_enumeration_domain(domain)
    if not re.fullmatch(r"[a-z0-9.-]{1,253}", domain):
        raise ValueError("invalid enumeration domain")
    await _rate_limit("recon", domain)
    commands = [
        ["subfinder", "-silent", "-d", domain, "-timeout", "20"],
        ["amass", "enum", "-passive", "-d", domain, "-timeout", "10"],
    ]
    results = await asyncio.gather(*(_run_command(command) for command in commands), return_exceptions=True)
    candidates = set()
    errors = []
    for result in results:
        if isinstance(result, Exception):
            errors.append(str(result))
            continue
        _, stdout, stderr = result
        candidates.update(line.strip().lower() for line in stdout.splitlines() if re.fullmatch(r"[A-Za-z0-9_.-]+", line.strip()))
        if stderr and not stdout:
            errors.append(stderr[-500:])
    accepted = scope_document.filter_hosts(sorted(candidates))[:MAX_RESULTS]
    probes = []
    if accepted:
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as handle:
            handle.write("\n".join(accepted))
            input_path = handle.name
        try:
            code, stdout, stderr = await _run_command([
                "httpx", "-silent", "-json", "-no-color", "-l", input_path,
                "-rate-limit", str(max(1, int(RATE_LIMIT))), "-threads", "2", "-timeout", "10",
            ])
            for line in stdout.splitlines():
                try:
                    item = json.loads(line)
                    url = scope_document.check_url(item.get("url", ""))
                except (json.JSONDecodeError, ScopeError):
                    continue
                probes.append({
                    "url": url, "status": item.get("status_code"), "server": item.get("webserver"),
                    "technologies": item.get("tech", []), "source": item.get("input", "httpx"),
                })
            if code != 0 and not probes:
                errors.append(stderr[-500:])
        finally:
            Path(input_path).unlink(missing_ok=True)
    payload = {"domain": domain, "hosts": accepted, "probes": probes, "discarded_out_of_scope": len(candidates - set(accepted))}
    evidence_id = _write_evidence(run_id, "recon", payload)
    return {"evidence_id": evidence_id, **payload, "errors": errors}


@mcp.tool()
async def browser_flow(run_id: str, url: str, account: int, actions: list[dict]) -> dict:
    """Run bounded Playwright actions. Fill actions accept credential=username/password, never secrets."""
    _, scope_document = _require_run(run_id, {"browser", "validator"})
    url = scope_document.check_url(url)
    credentials = _account(run_id, account)
    if len(actions) > 30:
        raise ValueError("too many browser actions")
    from playwright.async_api import async_playwright

    evidence_ids, action_results = [], []
    directory = EVIDENCE_ROOT / run_id
    directory.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, accept_downloads=False, service_workers="block"
            )
            # shortcut: JS-level channel blocking covers page scripts; upgrade to an egress L7 allowlist for hostile native browser features.
            await context.add_init_script(
                "Object.defineProperty(window,'WebSocket',{value:undefined});"
                "Object.defineProperty(window,'WebTransport',{value:undefined});"
                "Object.defineProperty(window,'EventSource',{value:undefined});"
            )

            async def enforce_route(route):
                request_url = route.request.url
                if request_url.startswith(("data:", "blob:", "about:")):
                    await route.continue_()
                    return
                try:
                    scope_document.check_url(request_url)
                    await _rate_limit(current_role.get() or "browser", urlsplit(request_url).hostname or "")
                    await route.continue_()
                except Exception:
                    await route.abort("blockedbyclient")

            await context.route("**/*", enforce_route)
            page = await context.new_page()
            page.set_default_timeout(12000)
            page.on("dialog", lambda dialog: asyncio.create_task(dialog.dismiss()))
            await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            for action in actions:
                kind = action.get("type")
                selector = str(action.get("selector", ""))
                if len(selector) > 1000:
                    raise ValueError("selector is too long")
                if kind == "goto":
                    await page.goto(scope_document.check_url(str(action.get("url", ""))), wait_until="domcontentloaded", timeout=25000)
                elif kind == "fill":
                    credential = action.get("credential")
                    value = credentials[credential] if credential in ("username", "password") else str(action.get("value", ""))
                    if len(value) > 8192:
                        raise ValueError("fill value is too long")
                    await page.fill(selector, value)
                elif kind == "click":
                    await page.click(selector)
                elif kind == "wait_for_selector":
                    await page.wait_for_selector(selector, timeout=12000)
                elif kind == "wait":
                    await page.wait_for_timeout(min(5000, max(0, int(action.get("milliseconds", 500)))))
                elif kind == "text":
                    text = await page.locator(selector).inner_text(timeout=5000)
                    action_results.append({"type": "text", "text": _mask(run_id, text)[:10000]})
                elif kind == "screenshot":
                    evidence_id = str(uuid.uuid4())
                    path = directory / f"{evidence_id}.png"
                    await page.screenshot(path=str(path), full_page=False)
                    evidence_id = db.save_evidence(run_id, "screenshot", str(path), {"content_type": "image/png", "url": page.url})
                    evidence_ids.append(evidence_id)
                else:
                    raise ValueError("unsupported browser action")
            final_url = _mask(run_id, scope_document.check_url(page.url))
            title = _mask(run_id, await page.title())
            evidence_id = _write_evidence(run_id, "browser", {
                "initial_url": url, "final_url": final_url, "account": account,
                "actions": [{k: v for k, v in action.items() if k != "value" or not action.get("credential")} for action in actions],
                "results": action_results, "screenshots": evidence_ids,
            })
            evidence_ids.append(evidence_id)
            return {"final_url": final_url, "title": title, "results": action_results, "evidence": evidence_ids}
        finally:
            await browser.close()


@mcp.tool()
async def tempmail_create(run_id: str) -> dict:
    """Create a disposable mail.tm inbox for an in-scope registration flow."""
    _require_run(run_id, {"webapp"})
    return await mailtm.create(run_id)


@mcp.tool()
async def tempmail_read(run_id: str, mailbox_id: str, wait_seconds: int = 0, limit: int = 5) -> dict:
    """Read recent disposable-inbox messages, optionally waiting up to 60 seconds."""
    _require_run(run_id, {"webapp"})
    messages = await mailtm.read(run_id, mailbox_id, wait_seconds, limit)
    return {"messages": messages, "count": len(messages)}
