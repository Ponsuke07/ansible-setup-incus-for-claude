#!/usr/bin/env python3
"""Test mirror-to-forgejo.sh against a fake Forgejo: the repository API plus real git
smart HTTP (git http-backend), with the same auth checks. Run: python3 tests/test_mirror.py"""
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent / "roles" / "claude_tickets_mirror" / "files"
work = Path(os.environ.get("TIX_TEST_TMP", "/var/tmp/tix-test")) / f"mirror-{int(time.time())}"
srvroot = work / "forgejo"
srvroot.mkdir(parents=True)
TOKEN, USER, ORG = "tok123", "yamaned", "claude"
seen_auth = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else b""
        path, _, query = self.path.partition("?")
        if path.startswith("/api/v1/"):
            if self.headers.get("Authorization") != "token " + TOKEN:
                return self.send(401)
            m = re.fullmatch(rf"/api/v1/repos/{ORG}/([\w.-]+)", path)
            if m and self.command == "GET":
                return self.send(200 if (srvroot / ORG / f"{m[1]}.git").exists() else 404, b"{}")
            if path == f"/api/v1/orgs/{ORG}/repos" and self.command == "POST":
                name = json.loads(data)["name"]
                subprocess.run(["git", "init", "-q", "--bare", str(srvroot / ORG / f"{name}.git")], check=True)
                subprocess.run(["git", "-C", str(srvroot / ORG / f"{name}.git"), "config", "http.receivepack", "true"], check=True)
                return self.send(201, b"{}")
            return self.send(404)
        # git smart HTTP: Basic auth with user:token, as Forgejo accepts
        auth = self.headers.get("Authorization", "")
        seen_auth.append(auth)
        if auth != "Basic " + base64.b64encode(f"{USER}:{TOKEN}".encode()).decode():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        env = dict(os.environ, GIT_PROJECT_ROOT=str(srvroot), GIT_HTTP_EXPORT_ALL="1", PATH_INFO=path,
                   QUERY_STRING=query, REQUEST_METHOD=self.command, REMOTE_USER=USER,
                   CONTENT_TYPE=self.headers.get("Content-Type", ""), CONTENT_LENGTH=str(len(data)))
        out = subprocess.run(["git", "http-backend"], input=data, env=env, capture_output=True).stdout
        head, _, body = out.partition(b"\r\n\r\n")
        status = 200
        hdrs = []
        for line in head.split(b"\r\n"):
            k, _, v = line.decode().partition(":")
            if k.lower() == "status":
                status = int(v.split()[0])
            elif k:
                hdrs.append((k, v.strip()))
        self.send_response(status)
        for k, v in hdrs:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = handle_any


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}"
fails = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def g(repo, *a):
    return sh("git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@x", *a)


def remote_refs(name):
    out = subprocess.run(["git", "-C", str(srvroot / ORG / f"{name}.git"), "for-each-ref", "--format=%(refname)"],
                         capture_output=True, text=True).stdout.split()
    return sorted(out)


# local repositories: a normal one, a bare one (as on ajco), a directory that is not git
a = work / "ws" / "proj-a"
a.mkdir(parents=True)
g(a, "init", "-q", "-b", "main")
(a / "f").write_text("1\n")
g(a, "add", "f")
g(a, "commit", "-qm", "one")
g(a, "branch", "next")
g(a, "branch", "t/12")
g(a, "tag", "v1")
bare = work / "git-local" / "ajco-game-server-tools.git"
sh("git", "clone", "-q", "--bare", str(a), str(bare))
notgit = work / "ws" / "plain"
notgit.mkdir()
(work / "token").write_text(TOKEN + "\n")
conf = work / "mirror.conf"


def write_conf(auto, repos):
    conf.write_text(f"""FORGEJO_URL={url}
FORGEJO_ORG={ORG}
FORGEJO_USER={USER}
TOKEN_FILE={work}/token
AUTO_CREATE={auto}
REPOS=()
{repos}
""")


def mirror(*extra, home=None):
    env = dict(os.environ)
    if home:
        env["HOME"] = str(home)
        env.pop("GIT_CONFIG_GLOBAL", None)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy"):
        env.pop(k, None)
    return subprocess.run(["bash", str(ROOT / "mirror-to-forgejo.sh"), "-c", str(conf), *extra],
                          capture_output=True, text=True, env=env)


# 1. AUTO_CREATE=0: missing repository is skipped, exit 1
write_conf(0, f'REPOS+=("proj-a {a}")')
r = mirror()
check(r.returncode == 1 and "does not exist" in r.stderr and not (srvroot / ORG).exists(),
      "missing repo is reported, nothing created (AUTO_CREATE=0)")

# 2. AUTO_CREATE=1 with the ajco-style glob block and a non-git entry
write_conf(1, f'''REPOS+=("proj-a {a}")
REPOS+=("plain {notgit}")
for p in {work}/git-local/ajco-game-server-*.git; do REPOS+=("$(basename "$p" .git) $p"); done''')
r = mirror("-n")
check(r.returncode == 1 and "plain" in r.stderr and not (srvroot / ORG).exists(), "dry run creates and pushes nothing")
r = mirror()
print(r.stdout + r.stderr)
check("created claude/proj-a" in r.stdout and "created claude/ajco-game-server-tools" in r.stdout,
      "repositories created, including the one from the glob")
check(r.returncode == 1 and "skip plain: " in r.stderr and "created claude/plain" not in r.stdout,
      "directory that is not a repository (here: inside one) is skipped (exit 1)")
want = ["refs/heads/main", "refs/heads/next", "refs/heads/t/12", "refs/tags/v1"]
check(remote_refs("proj-a") == want, "proj-a: all branches and tags mirrored")
check(remote_refs("ajco-game-server-tools") == want, "bare repo mirrored the same way")
check(sh("git", "-C", str(srvroot / ORG / "proj-a.git"), "rev-parse", "main") == g(a, "rev-parse", "main"), "same commit")

# 3. changes: new commit, rewritten branch, deleted branch
(a / "f").write_text("2\n")
g(a, "commit", "-qam", "two")
g(a, "branch", "-D", "t/12")
g(a, "checkout", "-q", "next")
g(a, "commit", "-q", "--amend", "-m", "rewritten")
g(a, "checkout", "-q", "main")
write_conf(1, f'REPOS+=("proj-a {a}")')
r = mirror()
print(r.stdout + r.stderr)
check(r.returncode == 0, "second run exits 0")
check(remote_refs("proj-a") == ["refs/heads/main", "refs/heads/next", "refs/tags/v1"], "deleted branch is pruned")
check(sh("git", "-C", str(srvroot / ORG / "proj-a.git"), "rev-parse", "next") == g(a, "rev-parse", "next"),
      "rewritten branch is force-updated")
r = mirror()
check(r.returncode == 0 and "(0 refs changed)" in r.stdout, "third run: nothing to push")

# 3b. a pushInsteadOf in ~/.gitconfig for the Forgejo URL (as the host has for ajco) is ignored
home = work / "home"
home.mkdir()
(home / ".gitconfig").write_text(f'[url "{work}/nowhere/"]\n\tpushInsteadOf = {url}/{ORG}/\n')
(a / "f").write_text("3\n")
g(a, "commit", "-qam", "three")
r = mirror(home=home)
print(r.stdout + r.stderr)
check(r.returncode == 0 and sh("git", "-C", str(srvroot / ORG / "proj-a.git"), "rev-parse", "main")
      == g(a, "rev-parse", "main") and not (work / "nowhere").exists(),
      "pushInsteadOf in ~/.gitconfig does not redirect the mirror")

# 3c. the repository may be changed by work-vm: its hooks and its config run nothing on the host
marker = work / "hook-ran"
for hook in ("pre-push", "reference-transaction", "post-checkout"):
    h = a / ".git" / "hooks" / hook
    h.write_text(f"#!/bin/sh\necho {hook} >> {marker}\n")
    h.chmod(0o755)
g(a, "config", f"url.{work}/elsewhere/.insteadOf", f"{url}/")
g(a, "config", f"url.{work}/elsewhere/.pushInsteadOf", f"{url}/")
g(a, "config", "core.hooksPath", str(a / ".git" / "hooks"))
(a / "f").write_text("4\n")
g(a, "commit", "-qam", "four", "--no-verify")
marker.unlink(missing_ok=True)
r = mirror()
print(r.stdout + r.stderr)
check(r.returncode == 0 and not marker.exists() and not (work / "elsewhere").exists()
      and sh("git", "-C", str(srvroot / ORG / "proj-a.git"), "rev-parse", "main") == g(a, "rev-parse", "main"),
      "hooks and url.*.insteadOf of the repository are not used")
check((conf.parent / "cache" / "proj-a.git" / "HEAD").exists(), "the copy is in cache/ next to the config")

# 4. the token is not left in the repository config, and git sent Basic auth
check(TOKEN not in (a / ".git" / "config").read_text(), "token not written to .git/config")
check(all(x.startswith("Basic ") for x in seen_auth if x), "git authenticates with Basic user:token")

# 5. wrong token: clear failure
(work / "token").write_text("bad\n")
r = mirror()
check(r.returncode == 1 and "HTTP 401" in r.stderr, "wrong token: fails with HTTP 401")

srv.shutdown()
print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
