"""Authoritative URL scope checks. This module has no network or framework dependencies."""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")


class ScopeError(ValueError):
    pass


def _host(value: str) -> str:
    try:
        value = value.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise ScopeError("invalid internationalized hostname") from exc
    if not _HOST.fullmatch(value):
        raise ScopeError("invalid hostname")
    return value


def _safe_path(path: str) -> str:
    decoded = unquote(path or "/")
    if "\x00" in decoded or "\\" in decoded:
        raise ScopeError("unsafe URL path")
    if any(part in (".", "..") for part in decoded.split("/")):
        raise ScopeError("path traversal is not allowed")
    return decoded


@dataclass(frozen=True)
class Rule:
    asset: str
    kind: str = "domain"
    in_scope: bool = True
    instruction: str = ""

    @classmethod
    def from_dict(cls, value: dict) -> "Rule":
        asset = str(value.get("asset", "")).strip()
        if not asset:
            raise ScopeError("empty scope asset")
        return cls(
            asset=asset,
            kind=str(value.get("kind", value.get("asset_type", "domain"))).lower(),
            in_scope=bool(value.get("in_scope", True)),
            instruction=str(value.get("instruction", "")),
        )


class Scope:
    def __init__(self, rules: list[Rule | dict]):
        self.rules = [r if isinstance(r, Rule) else Rule.from_dict(r) for r in rules]
        if not any(r.in_scope for r in self.rules):
            raise ScopeError("scope has no testable in-scope assets")

    @classmethod
    def load(cls, path: str | Path) -> "Scope":
        document = json.loads(Path(path).read_text())
        if document.get("schema_version") != 1:
            raise ScopeError("unsupported scope schema")
        return cls(document["rules"])

    def _matches(self, rule: Rule, parts, host: str, port: int, path: str) -> bool:
        asset = rule.asset.strip()
        if rule.kind == "cidr" or "/" in asset and "://" not in asset:
            try:
                return ipaddress.ip_address(host) in ipaddress.ip_network(asset, strict=False)
            except ValueError:
                return False

        wildcard = asset.startswith("*.")
        scheme = None
        path_prefix = None
        explicit_port = None
        if "://" in asset:
            target = urlsplit(asset)
            if target.scheme not in ("http", "https") or target.username or target.password:
                return False
            scheme = target.scheme
            path_prefix = _safe_path(target.path)
            try:
                explicit_port = target.port
            except ValueError:
                return False
            asset = target.hostname or ""
        elif asset.count(":") == 1:
            # A domain or wildcard rule may explicitly permit one non-standard web port.
            asset, raw_port = asset.rsplit(":", 1)
            if raw_port.isdigit():
                explicit_port = int(raw_port)
                wildcard = asset.startswith("*.")

        asset = asset.lstrip(".")
        try:
            base = _host(asset[2:] if asset.startswith("*.") else asset)
        except ScopeError:
            return False
        host_matches = host.endswith("." + base) and host != base if wildcard else host == base
        if not host_matches:
            return False
        if scheme and parts.scheme != scheme:
            return False
        if explicit_port is not None and port != explicit_port:
            return False
        if explicit_port is None and port not in (80, 443):
            return False
        if path_prefix and path_prefix != "/" and not path.startswith(path_prefix.rstrip("/") + "/") and path != path_prefix.rstrip("/"):
            return False
        return True

    def check_url(self, url: str) -> str:
        if not isinstance(url, str) or len(url) > 4096:
            raise ScopeError("invalid URL")
        try:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ScopeError("only HTTP(S) URLs are allowed")
            if parts.username or parts.password or parts.fragment:
                raise ScopeError("URL credentials and fragments are not allowed")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            if not 1 <= port <= 65535:
                raise ScopeError("invalid port")
            try:
                host = ipaddress.ip_address(parts.hostname).compressed
            except ValueError:
                host = _host(parts.hostname)
            path = _safe_path(parts.path)
        except ValueError as exc:
            raise ScopeError("invalid URL") from exc

        matching = [r for r in self.rules if self._matches(r, parts, host, port, path)]
        if any(not r.in_scope for r in matching):
            raise ScopeError("explicitly out of scope")
        if not any(r.in_scope for r in matching):
            raise ScopeError("outside the authoritative scope")
        netloc = f"[{host}]" if ":" in host else host
        if parts.port is not None:
            netloc += f":{port}"
        return urlunsplit((parts.scheme, netloc, path, parts.query, ""))

    def check_asset(self, asset: str) -> str:
        if "://" in asset:
            return self.check_url(asset)
        return self.check_url("https://" + asset + "/")

    def check_enumeration_domain(self, domain: str) -> str:
        """Allow passive enumeration seeds for wildcard scopes, not HTTP access to their apex."""
        domain = _host(domain.lower().rstrip(".").removeprefix("*."))
        for rule in self.rules:
            if not rule.in_scope or rule.kind == "cidr" or "://" in rule.asset:
                continue
            asset = rule.asset.split(":", 1)[0]
            if asset == "*." + domain or asset == domain:
                return domain
        raise ScopeError("enumeration seed is not backed by an in-scope domain or wildcard")

    def check_workstream_asset(self, asset: str) -> str:
        """Workstreams may name wildcard seeds; every testing tool still requires check_url/check_asset."""
        try:
            return self.check_asset(asset)
        except ScopeError:
            raw = asset.removeprefix("*.").rstrip("/")
            for rule in self.rules:
                if rule.in_scope and rule.asset == "*." + raw:
                    return asset
            return self.check_enumeration_domain(raw)

    def filter_hosts(self, values: list[str]) -> list[str]:
        accepted = []
        for value in values:
            try:
                self.check_asset(value)
                accepted.append(value)
            except ScopeError:
                continue
        return accepted
