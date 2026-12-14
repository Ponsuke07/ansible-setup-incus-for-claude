#!/usr/bin/env python3
"""Test of roles/claude_tickets_host/files/anthropic_relay.py against a local HTTPS stand-in
for the Anthropic API (self-signed certificate; needs openssl). No network.
Run: python3 tests/tix/test_relay.py"""
import http.client
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RELAY = Path(__file__).resolve().parents[2] / "roles" / "claude_tickets_host" / "files" / "anthropic_relay.py"
TOKEN = "sk-ant-oat01-test-token"
fails = []
seen = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for i in range(3):
            self.wfile.write(f"data: {i}\n\n".encode())
            self.wfile.flush()
        self.close_connection = True


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


tmp = Path(tempfile.mkdtemp(prefix="tix-relay-"))
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                "-addext", "subjectAltName=DNS:localhost", "-keyout", str(tmp / "key.pem"), "-out", str(tmp / "cert.pem")],
               check=True, capture_output=True)
up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(tmp / "cert.pem", tmp / "key.pem")
up.socket = ctx.wrap_socket(up.socket, server_side=True)
threading.Thread(target=up.serve_forever, daemon=True).start()
(tmp / "token").write_text(TOKEN + "\n")


def relay(allow):
    port = free_port()
    p = subprocess.Popen([sys.executable, "-I", str(RELAY), "--listen", f"127.0.0.1:{port}", "--allow", allow,
                          "--upstream", f"https://localhost:{up.server_port}", "--cafile", str(tmp / "cert.pem"),
                          "--token-file", str(tmp / "token")], stderr=subprocess.PIPE, text=True)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return p, port
        except OSError:
            time.sleep(0.1)
    raise SystemExit("the relay did not start")


def call(port, path, headers=None, body=b"{}"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", path, body=body, headers=headers or {})
    r = c.getresponse()
    return r.status, r.read()


p, port = relay("127.0.0.0/8")
try:
    status, data = call(port, "/v1/messages?beta=true", {
        "Authorization": "Bearer via-relay", "x-api-key": "junk", "anthropic-beta": "foo-2025",
        "Content-Type": "application/json", "anthropic-version": "2023-06-01"}, json.dumps({"x": 1}).encode())
    check(status == 200 and data == b"data: 0\n\ndata: 1\n\ndata: 2\n\n", "the answer is streamed back")
    h = seen[-1]["headers"]
    check(h.get("authorization") == "Bearer " + TOKEN, "upstream gets the token of the host")
    check("x-api-key" not in h, "the client's x-api-key is dropped")
    check(h.get("anthropic-beta") == "foo-2025,oauth-2025-04-20", "the OAuth beta is added to the client's")
    check(h.get("anthropic-version") == "2023-06-01" and seen[-1]["body"] == b'{"x": 1}', "other headers and body kept")
    check(seen[-1]["path"] == "/v1/messages?beta=true", "path and query kept")
    n = len(seen)
    check(call(port, "/admin")[0] == 404 and len(seen) == n, "only /v1/ is relayed")
finally:
    p.terminate()
    err = p.communicate()[1]
check(TOKEN not in err, "the token is not logged")

p, port = relay("10.0.0.0/8")
try:
    n = len(seen)
    check(call(port, "/v1/messages")[0] == 403 and len(seen) == n, "a client outside --allow is refused")
finally:
    p.terminate()
    p.communicate()

print()
if fails:
    print(f"{len(fails)} FAILED:", *fails, sep="\n  ")
    sys.exit(1)
print("all ok")
