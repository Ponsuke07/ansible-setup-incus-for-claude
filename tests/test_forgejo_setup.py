#!/usr/bin/env python3
"""Offline test of roles/claude_tickets_forgejo/files/forgejo_setup.py against a small fake of
the Forgejo API (standard library only): the first run makes everything, the second run
changes nothing, owners that do not exist yet are skipped, and check-token tells the token
of the bot from others.

Usage: python3 -I tests/test_forgejo_setup.py  (from the repository root)
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "roles/claude_tickets_forgejo/files/forgejo_setup.py"
ADMIN, PASSWORD, BOT, ORG = "admin", "secret", "bot", "claude"
TOKEN = "good-token"


class Fake(BaseHTTPRequestHandler):
    orgs, labels, teams, members = set(), {}, {}, {}
    users = {"alice"}

    def log_message(self, *a):
        pass

    def reply(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        path = self.path.split("?")[0]
        path = path if path == "/api/healthz" else path.removeprefix("/api/v1")
        auth = self.headers.get("Authorization", "")
        if path == "/api/healthz":
            return self.reply(200, {"status": "pass"})
        if path == "/user":
            return self.reply(200, {"login": BOT}) if auth == f"token {TOKEN}" else self.reply(401, {})
        want = "Basic " + base64.b64encode(f"{ADMIN}:{PASSWORD}".encode()).decode()
        if auth != want:
            return self.reply(401, {})
        p, m = path.strip("/").split("/"), self.command
        if p[0] == "orgs" and len(p) == 1 and m == "POST":
            self.orgs.add(body["username"])
            self.teams.setdefault(body["username"], {"Owners": {"id": 1, "name": "Owners"}})
            self.members[1] = set()
            return self.reply(201, {})
        if p[0] == "orgs" and p[1] not in self.orgs:
            return self.reply(404, {})
        if p == ["orgs", ORG]:
            return self.reply(200, {})
        if p[:3] == ["orgs", ORG, "labels"]:
            if m == "GET":
                return self.reply(200, list(self.labels.values()))
            if m == "POST":
                # as Forgejo 17: is_archived is ignored on create (only PATCH sets it)
                body.update(id=len(self.labels) + 1, is_archived=False)
                self.labels[body["name"]] = body
                return self.reply(201, body)
            for l in self.labels.values():
                if str(l["id"]) == p[3]:
                    l.update(body)
            return self.reply(200, {})
        if p[:3] == ["orgs", ORG, "teams"]:
            if m == "GET":
                return self.reply(200, list(self.teams[ORG].values()))
            t = {"id": 10, "name": body["name"], "units_map": body["units_map"], "permission": body["permission"]}
            self.teams[ORG][t["name"]] = t
            self.members[10] = set()
            return self.reply(201, t)
        if p[0] == "teams" and len(p) == 2 and self.command == "PATCH":
            t = next(t for t in self.teams[ORG].values() if t["id"] == int(p[1]))
            t.update(units_map=body["units_map"], permission=body["permission"])
            return self.reply(200, t)
        if p[0] == "teams":
            tid = int(p[1])
            if p[2] == "members" and len(p) == 3:
                return self.reply(200, [{"login": u} for u in sorted(self.members[tid])])
            user = p[3]
            if user not in self.users and user != BOT:
                return self.reply(404, {})
            self.members[tid].add(user)
            return self.reply(204)
        return self.reply(404, {})

    do_GET = do_POST = do_PUT = do_PATCH = handle_any


def run(*args, stdin=None):
    # A proxy in the environment (as on a host behind a corporate proxy) must not be used
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "http_proxy", "https_proxy")}
    env.update(http_proxy="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], input=stdin,
                          capture_output=True, text=True, env=env, timeout=60)


def main():
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    with tempfile.TemporaryDirectory() as d:
        pw = Path(d, "pw")
        pw.write_text(PASSWORD + "\n")
        setup = ["setup", "--url", url, "--admin", ADMIN, "--password-file", str(pw),
                 "--org", ORG, "--bot", BOT, "--owners", "alice,bob"]
        r = run(*setup)
        assert r.returncode == 0, r.stderr
        assert "CHANGED: organization claude" in r.stdout and "CHANGED: team claude" in r.stdout, r.stdout
        assert "CHANGED: owner alice" in r.stdout and "SKIPPED: owner bob" in r.stdout, r.stdout
        assert set(Fake.labels) >= {"interactive", "heavy", "status/ready", "model/opus"}, Fake.labels
        assert Fake.labels["status/in-progress"]["is_archived"] and not Fake.labels["status/ready"]["is_archived"]
        assert Fake.labels["status/review"]["exclusive"] and not Fake.labels["interactive"]["exclusive"]
        assert Fake.teams[ORG]["claude"]["units_map"] == {"repo.code": "read", "repo.issues": "write"}
        assert BOT in Fake.members[10] and "alice" in Fake.members[1]
        r = run(*setup)
        assert r.returncode == 0, r.stderr
        assert "CHANGED" not in r.stdout, "second run is not idempotent: " + r.stdout
        # --pulls: the team may write pull requests (runner on the host); without it, not any more
        r = run(*setup, "--pulls", "yes")
        assert r.returncode == 0 and "CHANGED: team claude" in r.stdout, r.stdout + r.stderr
        assert Fake.teams[ORG]["claude"]["units_map"]["repo.pulls"] == "write"
        assert "CHANGED" not in run(*setup, "--pulls", "yes").stdout
        r = run(*setup)
        assert "CHANGED: team claude" in r.stdout and "repo.pulls" not in Fake.teams[ORG]["claude"]["units_map"]
        # a wrong password fails
        pw.write_text("wrong")
        assert run(*setup).returncode != 0
        assert run("check-token", "--url", url, "--bot", BOT, stdin=TOKEN + "\n").returncode == 0
        assert run("check-token", "--url", url, "--bot", BOT, stdin="other").returncode == 1
        assert run("check-token", "--url", url, "--bot", BOT, stdin="").returncode == 1
    # the labels are the ones the runner knows (tix.py setup makes the same for an external Forgejo)
    roles = Path(__file__).resolve().parent.parent / "roles"
    ns = {}
    for f in ("claude_tickets_forgejo/files/forgejo_setup.py", "claude_tickets/files/tix/tix.py"):
        src = (roles / f).read_text()
        start = src.index("\nLABELS = [")
        exec(src[start:src.index("\n]\n", start) + 3], ns)
        if "CLAUDE_ONLY = " in src:
            exec(src[src.index("CLAUDE_ONLY = "):src.index("}", src.index("CLAUDE_ONLY = ")) + 1], ns)
        ns[f] = ns["LABELS"]
    fj = {(n, x[-1]) for n, *x in ns["claude_tickets_forgejo/files/forgejo_setup.py"]}
    tix = {(n, n in ns["CLAUDE_ONLY"]) for n, *_ in ns["claude_tickets/files/tix/tix.py"]}
    assert fj == tix, f"labels differ from tix.py: {fj ^ tix}"
    print("test_forgejo_setup: OK")


if __name__ == "__main__":
    main()
