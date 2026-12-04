#!/usr/bin/env python3
"""Poll Telegram without exposing its token in n8n workflow URLs or execution data."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
POLL_SECRET = os.environ["TELEGRAM_POLL_SECRET"]
N8N_URL = os.environ.get("N8N_TELEGRAM_WEBHOOK", "http://n8n:5678/webhook/bug-bounty-telegram")
OFFSET_FILE = Path("/data/offset")


def request_json(url: str, *, data: bytes | None = None, headers: dict | None = None, timeout: int) -> dict:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(10_000_000))


def read_offset() -> int:
    try:
        return int(OFFSET_FILE.read_text().strip())
    except (OSError, ValueError):
        return 0


def save_offset(offset: int):
    temporary = OFFSET_FILE.with_suffix(".tmp")
    temporary.write_text(str(offset))
    temporary.replace(OFFSET_FILE)


def main():
    offset = read_offset()
    print("Telegram poller started", flush=True)
    while True:
        try:
            query = urllib.parse.urlencode({
                "offset": offset,
                "timeout": 20,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            })
            document = request_json(f"https://api.telegram.org/bot{TOKEN}/getUpdates?{query}", timeout=35)
            if not document.get("ok"):
                raise RuntimeError("Telegram rejected getUpdates")
            for update in document.get("result", []):
                update_id = int(update["update_id"])
                if update_id < offset:
                    continue
                request_json(
                    N8N_URL,
                    data=json.dumps(update, separators=(",", ":")).encode(),
                    headers={"Content-Type": "application/json", "X-Telegram-Poll-Key": POLL_SECRET},
                    timeout=15,
                )
                offset = update_id + 1
                save_offset(offset)
        except (OSError, ValueError, RuntimeError, urllib.error.URLError, urllib.error.HTTPError) as exc:
            # URLs and upstream bodies are deliberately omitted: the token is in Telegram's URL path.
            print(f"Telegram poll failed ({type(exc).__name__}); retrying", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
