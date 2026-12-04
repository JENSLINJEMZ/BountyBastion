#!/usr/bin/env python3
"""Create a local secret-bearing .env without overwriting an existing one."""
from pathlib import Path
import os
import secrets

root = Path(__file__).resolve().parent.parent
source = root / ".env.example"
target = root / ".env"
if target.exists():
    raise SystemExit(".env already exists; refusing to overwrite it")
lines = []
for line in source.read_text().splitlines():
    key, separator, value = line.partition("=")
    if separator and value == "generate":
        line = key + "=" + secrets.token_hex(32)
    lines.append(line)
fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as handle:
    handle.write("\n".join(lines) + "\n")
(root / "runtime" / "scope").mkdir(parents=True, exist_ok=True)
print("Created .env (mode 0600). Add the seven NVIDIA keys, Telegram chat ID, and security contact.")
