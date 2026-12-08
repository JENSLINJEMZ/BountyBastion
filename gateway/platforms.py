from __future__ import annotations

import html
import json
import os
import re
from urllib.parse import quote, urlsplit

import httpx

from scope import ScopeError

TIMEOUT = httpx.Timeout(30, connect=10)


class PlatformError(RuntimeError):
    pass


def parse_program_url(url: str) -> dict:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path.strip("/")
    if parts.scheme != "https" or parts.username or parts.password or parts.query or parts.fragment:
        raise PlatformError("program URL must be a clean HTTPS URL")
    lab_hosts = {value.strip().lower() for value in os.environ.get("LAB_TARGET_HOSTS", "").split(",") if value.strip()}
    if host in lab_hosts:
        platform, handle = "lab", host
    elif host in ("hackerone.com", "www.hackerone.com") and path:
        platform, handle = "hackerone", path.split("/")[0]
    elif host in ("bugcrowd.com", "www.bugcrowd.com") and path:
        platform, handle = "bugcrowd", path
    elif host in ("intigriti.com", "www.intigriti.com", "app.intigriti.com") and "programs/" in path:
        platform = "intigriti"
        handle = path.split("programs/", 1)[1].removesuffix("/detail")
    else:
        raise PlatformError("unsupported HackerOne, Bugcrowd, or Intigriti program URL")
    if not handle or not re.fullmatch(r"[A-Za-z0-9_.~/-]+", handle):
        raise PlatformError("invalid program handle")
    return {"program_url": url, "platform": platform, "handle": handle}


def _headers(authorization: str | None) -> dict:
    headers = {"Accept": "application/json", "User-Agent": "ScopedBugBountyAutomation/1.0"}
    if authorization and authorization.lower() != "none":
        headers["Authorization"] = authorization
    return headers


def _rule(asset: str, in_scope: bool, kind: str = "domain", instruction: str = "", **extra) -> dict:
    asset = asset.strip()
    if "/" in asset and "://" not in asset:
        kind = "cidr"
    elif "://" in asset:
        kind = "url"
    elif asset.startswith("*."):
        kind = "wildcard"
    else:
        kind = "domain"
    return {"asset": asset, "kind": kind, "in_scope": in_scope, "instruction": instruction, **extra}


def _web_rules(rules: list[dict]) -> list[dict]:
    return [r for r in rules if r["asset"] and (r["kind"] in ("domain", "url", "cidr", "wildcard") or r["asset"].startswith("*."))]


async def _json(client: httpx.AsyncClient, url: str, authorization: str | None) -> dict:
    response = await client.get(url, headers=_headers(authorization))
    if response.status_code >= 400:
        raise PlatformError(f"platform scope request failed with HTTP {response.status_code}")
    try:
        return response.json()
    except json.JSONDecodeError as exc:
        raise PlatformError("platform returned a non-JSON scope response") from exc


async def _hackerone(handle: str, authorization: str | None) -> list[dict]:
    if not authorization or authorization.lower() == "none":
        raise PlatformError("HackerOne scope requires an API credential")
    rules = []
    url = f"https://api.hackerone.com/v1/hackers/programs/{quote(handle)}/structured_scopes?page%5Bnumber%5D=1&page%5Bsize%5D=100"
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        for _ in range(50):
            document = await _json(client, url, authorization)
            for item in document.get("data", []):
                attrs = item.get("attributes", {})
                kind = str(attrs.get("asset_type", "domain")).lower()
                if kind not in ("domain", "url", "cidr", "wildcard"):
                    continue
                rules.append(_rule(
                    str(attrs.get("asset_identifier", "")),
                    bool(attrs.get("eligible_for_submission")),
                    kind,
                    str(attrs.get("instruction") or ""),
                    eligible_for_bounty=bool(attrs.get("eligible_for_bounty")),
                ))
            next_url = document.get("links", {}).get("next")
            if not next_url:
                break
            if urlsplit(next_url).hostname != "api.hackerone.com" or urlsplit(next_url).scheme != "https":
                raise PlatformError("unsafe pagination URL")
            url = next_url
        else:
            raise PlatformError("too many scope pages")
    return rules


async def _bugcrowd(program_url: str, authorization: str | None) -> list[dict]:
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        page = await client.get(program_url, headers=_headers(authorization))
        if page.status_code >= 400:
            raise PlatformError(f"Bugcrowd brief request failed with HTTP {page.status_code}")
        match = re.search(r"data-api-endpoints=(?:\"([^\"]+)\"|'([^']+)')", page.text)
        rules = []
        if match:
            endpoints = json.loads(html.unescape(match.group(1) or match.group(2)))
            path = endpoints.get("engagementBriefApi", {}).get("getBriefVersionDocument")
            if path:
                if not path.startswith("/") or path.startswith("//"):
                    raise PlatformError("unsafe Bugcrowd brief path")
                document = await _json(client, "https://bugcrowd.com" + path + ".json", authorization)
                for group in document.get("data", {}).get("scope", []):
                    for target in group.get("targets", []):
                        asset = target.get("uri") or target.get("name") or ""
                        category = str(target.get("category", "domain")).lower()
                        if category in ("website", "web", "api", "url", "domain", "ip", "cidr", "wildcard"):
                            rules.append(_rule(asset, bool(group.get("inScope")), category, str(target.get("description") or "")))
        else:
            # Older public briefs expose target_groups instead of the React endpoint map.
            document = await _json(client, program_url.rstrip("/") + "/target_groups", authorization)
            for group in document.get("groups", []):
                path = group.get("targets_url", "")
                if not path.startswith("/") or path.startswith("//"):
                    continue
                table = await _json(client, "https://bugcrowd.com" + path, authorization)
                for target in table.get("targets", []):
                    asset = target.get("uri") or target.get("name") or ""
                    category = str(target.get("category", "domain")).lower()
                    if category in ("website", "web", "api", "url", "domain", "ip", "cidr", "wildcard"):
                        rules.append(_rule(asset, bool(group.get("in_scope")), category, str(target.get("description") or "")))
        return rules


def _intigriti_handle(record: dict) -> str:
    link = str(record.get("webLinks", {}).get("detail", ""))
    path = urlsplit(link).path.strip("/").removesuffix("/detail")
    return path.split("programs/", 1)[-1]


async def _intigriti(handle: str, authorization: str | None) -> tuple[str, list[dict]]:
    if not authorization or authorization.lower() == "none":
        raise PlatformError("Intigriti scope requires an API bearer token")
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        program_id = handle if re.fullmatch(r"[0-9a-fA-F-]{36}", handle) else None
        if not program_id:
            for offset in range(0, 5000, 500):
                document = await _json(client, f"https://api.intigriti.com/external/researcher/v1/programs?limit=500&offset={offset}", authorization)
                records = document.get("records", [])
                for record in records:
                    if _intigriti_handle(record) == handle and record.get("status", {}).get("id") in (3, 4):
                        program_id = record.get("id")
                        break
                if program_id or not records or offset + len(records) >= int(document.get("maxCount", 0)):
                    break
        if not program_id:
            raise PlatformError("open Intigriti program was not found for this account")
        document = await _json(client, f"https://api.intigriti.com/external/researcher/v1/programs/{quote(program_id)}", authorization)
        rules = []
        for target in document.get("domains", {}).get("content", []):
            type_id = target.get("type", {}).get("id")
            if type_id not in (1, 4, 7):
                continue
            kind = {1: "url", 4: "cidr", 7: "wildcard"}[type_id]
            rules.append(_rule(
                str(target.get("endpoint", "")),
                target.get("tier", {}).get("id") != 5,
                kind,
                str(target.get("description") or ""),
            ))
        return program_id, rules


async def fetch_scope(program_url: str, authorization: str | None) -> tuple[dict, list[dict]]:
    parsed = parse_program_url(program_url)
    if parsed["platform"] == "lab":
        rules = [_rule(parsed["handle"], True, "domain", "User-authorized lab; exact host only; external submission disabled")]
    elif parsed["platform"] == "hackerone":
        rules = await _hackerone(parsed["handle"], authorization)
    elif parsed["platform"] == "bugcrowd":
        rules = await _bugcrowd(program_url, authorization)
    else:
        parsed["handle"], rules = await _intigriti(parsed["handle"], authorization)
    rules = _web_rules(rules)
    if not any(rule["in_scope"] for rule in rules):
        raise PlatformError("no supported in-scope web assets were returned")
    return parsed, rules


def _submission_url(run: dict) -> str:
    platform, handle = run["platform"], run["handle"]
    if platform == "hackerone":
        return "https://api.hackerone.com/v1/hackers/report_intents"
    configured = os.environ.get(f"{platform.upper()}_SUBMISSION_URL", "")
    if configured:
        return configured.format(handle=quote(handle))
    if platform == "intigriti":
        return f"https://api.intigriti.com/external/researcher/v1/programs/{quote(handle)}/submissions"
    raise PlatformError("Bugcrowd requires BUGCROWD_SUBMISSION_URL for an API enabled on your account")


def _submission_body(run: dict, report: dict) -> dict:
    submission = report["submission"]
    if run["platform"] == "hackerone":
        description = submission["description"]
        if report.get("weakness"):
            description += f"\n\nWeakness: {report['weakness']}"
        return {"data": {"type": "report-intent", "attributes": {"team_handle": run["handle"], "description": f"{submission['title']}\n\n{description}"}}}
    return {
        "title": submission["title"], "description": submission["description"],
        "asset": report["asset"], "severity": report["severity"],
        "vrt": report.get("vrt"), "weakness": report.get("weakness"),
    }


async def submit_report(run: dict, report: dict, authorization: str | None) -> str:
    if run["platform"] == "lab":
        raise PlatformError("lab runs do not support external submission")
    if not authorization or authorization.lower() == "none":
        raise PlatformError("platform submission credential is missing")
    url = _submission_url(run)
    parts = urlsplit(url)
    expected_suffix = {"hackerone": "hackerone.com", "bugcrowd": "bugcrowd.com", "intigriti": "intigriti.com"}[run["platform"]]
    hostname = parts.hostname or ""
    if parts.scheme != "https" or not (hostname == expected_suffix or hostname.endswith("." + expected_suffix)):
        raise PlatformError("unsafe platform submission URL")
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        response = await client.post(url, headers=_headers(authorization), json=_submission_body(run, report))
    if response.status_code not in (200, 201, 202):
        raise PlatformError(f"platform submission failed with HTTP {response.status_code}")
    try:
        body = response.json()
    except json.JSONDecodeError:
        body = {}
    external_id = str(body.get("data", {}).get("id") or body.get("id") or "")
    if not external_id:
        raise PlatformError("platform accepted the request but returned no report ID")
    return external_id
