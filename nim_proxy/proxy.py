#!/usr/bin/env python3
"""Internal-only NIM forward proxy; /creative/v1 raises model temperature."""
from __future__ import annotations

import http.client
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

UPSTREAM = urlsplit(os.environ.get("NIM_UPSTREAM_URL", "https://integrate.api.nvidia.com"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # Never log Authorization headers or model payloads.

    def _forward(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        prefix = "/creative/v1/" if self.path.startswith("/creative/v1/") else "/precise/v1/" if self.path.startswith("/precise/v1/") else "/v1/"
        if not self.path.startswith(prefix):
            self.send_error(404)
            return
        upstream_path = "/v1/" + self.path[len(prefix):]
        length = int(self.headers.get("Content-Length", "0"))
        if length > 2_000_000:
            self.send_error(413)
            return
        body = self.rfile.read(length)
        if self.command == "POST" and prefix != "/v1/" and body:
            try:
                document = json.loads(body)
                document["temperature"] = 0.9 if prefix == "/creative/v1/" else 0.0
                body = json.dumps(document).encode()
            except (json.JSONDecodeError, AttributeError):
                self.send_error(400)
                return
        headers = {
            key: value for key, value in self.headers.items()
            if key.lower() in ("authorization", "accept", "content-type", "user-agent")
        }
        connection_class = http.client.HTTPSConnection if UPSTREAM.scheme == "https" else http.client.HTTPConnection
        connection = connection_class(UPSTREAM.hostname, UPSTREAM.port, timeout=600)
        base_path = UPSTREAM.path.rstrip("/")
        try:
            connection.request(self.command, base_path + upstream_path, body=body, headers=headers)
            response = connection.getresponse()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in ("connection", "transfer-encoding", "content-length", "server"):
                    self.send_header(key, value)
            self.end_headers()
            while True:
                chunk = response.read(16384)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            if not self.wfile.closed:
                self.send_error(502)
        finally:
            connection.close()

    do_GET = _forward
    do_POST = _forward


if __name__ == "__main__":
    if UPSTREAM.scheme not in ("http", "https") or not UPSTREAM.hostname:
        raise SystemExit("invalid NIM_UPSTREAM_URL")
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
