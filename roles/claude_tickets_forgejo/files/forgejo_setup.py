#!/usr/bin/env python3
"""Initial setup of the Forgejo of the tickets, through its API (standard library only).

  forgejo_setup.py setup --url URL --admin NAME --password-file FILE --org ORG --bot NAME
                         [--owners a,b]
      Wait for Forgejo, then make the organization, its labels, the team of the bot and the
      owners. It is idempotent: it prints "CHANGED: ..." for each thing it made or changed.
  forgejo_setup.py check-token --url URL --bot NAME
      Read a token from stdin; exit 0 if it is the token of the bot.

The labels are the ones of the runner (tix.py): their names are fixed. Labels that only
Claude sets are archived (not offered in the label picker of the web UI, but they can still
be set through the API).
"""
import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# The host reaches its Forgejo directly (the container's proxy device, or the server it installs
# over SSH): never through the proxy of the environment variables
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# name, color, exclusive, description, set only by Claude (archived)
LABELS = [
    ("status/proposed", "bfd4f2", True, "Split off by Claude: review, then set status/ready", True),
    ("status/ready", "0e8a16", True, "Claude may pick it up", False),
    ("status/in-progress", "1d76db", True, "A Claude session works on it", True),
    ("status/running", "1d76db", True, "Claude's turn: a session in a VM works on it (host runner)", True),
    ("status/blocked", "d93f0b", True, "Waiting for a human: answer, then set status/ready", True),
    ("status/review", "5319e7", True, "Done by Claude: review the branch", True),
    ("status/done", "cccccc", True, "Reviewed and merged", False),
    ("status/failed", "b60205", True, "The session ended with an error", True),
    ("heavy", "fbca04", False, "Uses VMs or large builds (limited concurrency)", False),
    ("interactive", "006b75", False, "Needs /build, Incus, test-vm or a real device: an interactive session takes it", False),
    ("model/opus", "c5def5", True, "Run with Opus", False),
    ("model/sonnet", "c5def5", True, "Run with Sonnet", False),
    ("model/haiku", "c5def5", True, "Run with Haiku (small, routine checks)", False),
    ("kind/spec", "d4c5f9", True, "Host runner: turn a rough memo into a description and questions", False),
    ("kind/proposal", "d4c5f9", True, "Host runner: options, a recommendation and its reasons", False),
]
TEAM = "claude"


class ApiError(Exception):
    def __init__(self, code, body):
        super().__init__(f"HTTP {code}: {body[:300]}")
        self.code = code


class Forgejo:
    def __init__(self, url, auth):
        self.base = url.rstrip("/") + "/api/v1"
        self.auth = auth

    def call(self, method, path, body=None, **query):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(url, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Authorization", self.auth)
        req.add_header("Content-Type", "application/json")
        try:
            with OPENER.open(req, timeout=30) as r:
                text = r.read().decode()
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, e.read().decode(errors="replace")) from None
        return json.loads(text) if text.strip() else None


def changed(*a):
    print("CHANGED:", *a, flush=True)


def wait_up(url, seconds=120):
    end = time.time() + seconds
    while True:
        try:
            with OPENER.open(url.rstrip("/") + "/api/healthz", timeout=5):
                return
        except (urllib.error.URLError, OSError):
            if time.time() > end:
                sys.exit(f"ERROR: Forgejo does not answer at {url}")
            time.sleep(2)


def setup(a):
    wait_up(a.url)
    password = open(a.password_file, encoding="utf-8").read().strip()
    auth = "Basic " + base64.b64encode(f"{a.admin}:{password}".encode()).decode()
    fj = Forgejo(a.url, auth)

    try:
        fj.call("GET", f"/orgs/{a.org}")
    except ApiError as e:
        if e.code != 404:
            raise
        fj.call("POST", "/orgs", {"username": a.org, "visibility": "private"})
        changed("organization", a.org)

    have = {l["name"]: l for l in fj.call("GET", f"/orgs/{a.org}/labels", limit=100)}
    for name, color, exclusive, desc, claude_only in LABELS:
        if name not in have:
            made = fj.call("POST", f"/orgs/{a.org}/labels",
                           {"name": name, "color": "#" + color, "exclusive": exclusive,
                            "description": desc, "is_archived": claude_only})
            # Forgejo (17) ignores is_archived when it creates a label
            if bool(made.get("is_archived")) != claude_only:
                fj.call("PATCH", f"/orgs/{a.org}/labels/{made['id']}", {"is_archived": claude_only})
            changed("label", name)
        elif bool(have[name].get("is_archived")) != claude_only:
            fj.call("PATCH", f"/orgs/{a.org}/labels/{have[name]['id']}", {"is_archived": claude_only})
            changed("label", name, "archived" if claude_only else "unarchived")

    teams = {t["name"]: t for t in fj.call("GET", f"/orgs/{a.org}/teams")}
    team = teams.get(TEAM)
    # issues: write (comments, labels); code: read only, so the bot cannot push to a branch.
    # --pulls (the runner on the host opens pull requests): pull requests: write too
    units = {"repo.code": "read", "repo.issues": "write"}
    if a.pulls == "yes":
        units["repo.pulls"] = "write"
    if not team:
        team = fj.call("POST", f"/orgs/{a.org}/teams", {
            "name": TEAM, "description": "Claude Code runner (issues only)",
            "includes_all_repositories": True, "permission": "read",
            "units": list(units), "units_map": units})
        changed("team", TEAM)
    elif (team.get("units_map") or {}).get("repo.pulls", "none") != units.get("repo.pulls", "none"):
        team = fj.call("PATCH", f"/teams/{team['id']}", {
            "name": TEAM, "includes_all_repositories": True, "permission": "read",
            "units": list(units), "units_map": units})
        changed("team", TEAM, "pull requests: " + units.get("repo.pulls", "none"))
    members = {m["login"] for m in fj.call("GET", f"/teams/{team['id']}/members") or []}
    if a.bot not in members:
        fj.call("PUT", f"/teams/{team['id']}/members/{a.bot}")
        changed("bot", a.bot, "added to team", TEAM)

    owners_team = teams.get("Owners") or next(
        t for t in fj.call("GET", f"/orgs/{a.org}/teams") if t["name"] == "Owners")
    owners = {m["login"].lower() for m in fj.call("GET", f"/teams/{owners_team['id']}/members") or []}
    for user in [u for u in a.owners.split(",") if u]:
        if user.lower() in owners:
            continue
        try:
            fj.call("PUT", f"/teams/{owners_team['id']}/members/{user}")
            changed("owner", user)
        except ApiError as e:
            if e.code != 404:
                raise
            print(f"SKIPPED: owner {user} does not exist yet (create the account, run the playbook again)",
                  flush=True)


def check_token(a):
    token = sys.stdin.read().strip()
    if not token:
        sys.exit(1)
    try:
        who = Forgejo(a.url, "token " + token).call("GET", "/user")
    except (ApiError, OSError):
        sys.exit(1)
    sys.exit(0 if who and who.get("login") == a.bot else 1)


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--url", required=True)
    s.add_argument("--admin", required=True)
    s.add_argument("--password-file", required=True)
    s.add_argument("--org", required=True)
    s.add_argument("--bot", required=True)
    s.add_argument("--owners", default="")
    s.add_argument("--pulls", choices=("yes", "no"), default="no",
                   help="the team may write pull requests (the runner on the host opens them)")
    s.set_defaults(fn=setup)
    c = sub.add_parser("check-token")
    c.add_argument("--url", required=True)
    c.add_argument("--bot", required=True)
    c.set_defaults(fn=check_token)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
