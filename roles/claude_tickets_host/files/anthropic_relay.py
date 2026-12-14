#!/usr/bin/env python3
"""Relay to the Anthropic API that adds the credential, so that the VMs of the tickets hold none.

  anthropic_relay.py --listen 10.10.160.1:8889 --allow 10.10.160.0/24 \
      --token-credential anthropic-token [--proxy http://proxy:3128] [--cafile FILE]

The sessions in the VMs set ANTHROPIC_BASE_URL to this relay and a dummy ANTHROPIC_AUTH_TOKEN.
The relay accepts only /v1/... from the allowed network, drops the credential headers of the
request, and sends it to https://api.anthropic.com with the token of `claude setup-token`
(Authorization: Bearer, plus the anthropic-beta flag of OAuth). The token is read from
$CREDENTIALS_DIRECTORY (systemd LoadCredential) or from --token-file; it never reaches the VM.
Each response is streamed back as it arrives (server-sent events) and the connection closed.
"""
import argparse
import base64
import http.client
import ipaddress
import os
import ssl
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "content-length"}
DROP = HOP | {"authorization", "x-api-key"}
OAUTH_BETA = "oauth-2025-04-20"
MAX_BODY = 64 * 1024 * 1024


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def make_handler(a, token, ctx):
    up = urllib.parse.urlsplit(a.upstream)
    proxy = urllib.parse.urlsplit(a.proxy) if a.proxy else None
    allow = [ipaddress.ip_network(n) for n in a.allow]

    def connect():
        port = up.port or 443
        if proxy:
            c = http.client.HTTPSConnection(proxy.hostname, proxy.port or 3128, timeout=600, context=ctx)
            hdr = {}
            if proxy.username:
                cred = f"{urllib.parse.unquote(proxy.username)}:{urllib.parse.unquote(proxy.password or '')}"
                hdr["Proxy-Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
            c.set_tunnel(up.hostname, port, headers=hdr)
            return c
        return http.client.HTTPSConnection(up.hostname, port, timeout=600, context=ctx)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"   # one request per connection; responses end with the close

        def log_message(self, *x):
            pass

        def fail(self, code, msg):
            body = ('{"type":"error","error":{"type":"relay_error","message":"%s"}}' % msg).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def body(self):
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                out = b""
                while True:
                    size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                    if size == 0:
                        self.rfile.readline()
                        return out
                    out += self.rfile.read(size)
                    self.rfile.readline()
                    if len(out) > MAX_BODY:
                        raise ValueError("body too large")
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("body too large")
            return self.rfile.read(n) if n else None

        def relay(self):
            client = ipaddress.ip_address(self.client_address[0])
            if not any(client in n for n in allow):
                return self.fail(403, "client not allowed")
            if not self.path.startswith("/v1/"):
                return self.fail(404, "only /v1/ is relayed")
            try:
                data = self.body()
            except ValueError as e:
                return self.fail(413, str(e))
            headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP}
            headers["Authorization"] = "Bearer " + token
            beta = [b.strip() for b in headers.pop("anthropic-beta", "").split(",") if b.strip()]
            for k in [k for k in headers if k.lower() == "anthropic-beta"]:
                beta += [b.strip() for b in headers.pop(k).split(",") if b.strip()]
            if OAUTH_BETA not in beta:
                beta.append(OAUTH_BETA)
            headers["anthropic-beta"] = ",".join(beta)
            if data is not None:
                headers["Content-Length"] = str(len(data))
            try:
                c = connect()
                c.request(self.command, self.path, body=data, headers=headers)
                r = c.getresponse()
            except OSError as e:
                log(f"{self.client_address[0]} {self.command} {self.path} upstream error: {e}")
                return self.fail(502, "upstream not reachable")
            self.send_response(r.status, r.reason)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    chunk = r.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                c.close()
            log(f"{self.client_address[0]} {self.command} {self.path.split('?')[0]} {r.status}")

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = relay

    return H


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen", required=True, help="address:port")
    ap.add_argument("--allow", action="append", required=True, help="client network (CIDR), repeatable")
    ap.add_argument("--upstream", default="https://api.anthropic.com")
    ap.add_argument("--proxy", default=os.environ.get("RELAY_PROXY", ""), help="upstream HTTP proxy")
    ap.add_argument("--cafile", default="", help="CA bundle for the upstream TLS (default: the system's)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--token-credential", help="name of the systemd credential that holds the token")
    g.add_argument("--token-file")
    a = ap.parse_args()
    if a.token_credential:
        src = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / a.token_credential
    else:
        src = Path(a.token_file)
    token = src.read_text().strip()
    if not token:
        sys.exit(f"the token in {src} is empty")
    ctx = ssl.create_default_context(cafile=a.cafile or None)
    host, _, port = a.listen.rpartition(":")
    srv = ThreadingHTTPServer((host, int(port)), make_handler(a, token, ctx))
    srv.daemon_threads = True
    log(f"relay on {a.listen} for {', '.join(a.allow)} to {a.upstream}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
