#!/usr/bin/env python3
"""Run Claude Code sessions for Forgejo issues.

  tix.py [-c CONFIG] setup --admin-token-file FILE --bot USER   (once, by an org owner)
  tix.py [-c CONFIG] run [--once]                               (in work-vm)

One Forgejo organization holds one repository per project; each issue is a ticket. The
status of a ticket is an exclusive org label status/<state>:

  ready -> in-progress -> review | blocked | failed      (humans: review -> done, blocked -> ready)
  proposed: a child ticket split off by a session; a human sets it to ready (or closes it)

Only this runner holds the bot token. A session reports through files in .tix/ of its
worktree (written by tix-note), which the runner posts as comments / label changes.

A project is one git repository (kind "git": one worktree per ticket) or a repo-tool
workspace (kind "repo": per ticket, a directory with a clone of every repository of the
manifest; see docs/reference/tickets.md).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent

START_LIMIT, START_WINDOW = 3, 600   # loop guard: starts of one ticket within seconds
OP_MARK = "<!-- tix-op -->"   # ends the comments the interactive session posts through tix-op

STATUS = ["ready", "in-progress", "blocked", "review", "done", "failed"]
# Labels only Claude (the runner) sets are archived in Forgejo: archived labels are
# not offered in the label picker of the web UI, but stay visible on tickets and
# can still be set through the API. Humans pick status/ready, status/done (they may close), heavy, model/*.
CLAUDE_ONLY = {"status/proposed", "status/in-progress", "status/blocked",
               "status/review", "status/failed", "status/running"}
LABELS = [  # name, color, exclusive, description
    ("status/proposed", "bfd4f2", True, "Split off by Claude: review, then set status/ready"),
    ("status/ready", "0e8a16", True, "Claude may pick it up"),
    ("status/in-progress", "1d76db", True, "A Claude session works on it"),
    ("status/running", "1d76db", True, "Claude's turn: a session in a VM works on it (host runner)"),
    ("status/blocked", "d93f0b", True, "Waiting for a human: answer, then set status/ready"),
    ("status/review", "5319e7", True, "Done by Claude: review the branch"),
    ("status/done", "cccccc", True, "Reviewed and merged"),
    ("status/failed", "b60205", True, "The session ended with an error"),
    ("heavy", "fbca04", False, "Uses VMs or large builds (limited concurrency)"),
    ("interactive", "006b75", False, "Needs /build, Incus, test-vm or real hardware: the runner does not "
     "start it; the interactive session takes it over"),
    ("model/opus", "c5def5", True, "Run with Opus"),
    ("model/sonnet", "c5def5", True, "Run with Sonnet"),
    ("model/haiku", "c5def5", True, "Run with Haiku (small, routine checks)"),
    ("kind/spec", "d4c5f9", True, "Host runner: turn a rough memo into a description and questions"),
    ("kind/proposal", "d4c5f9", True, "Host runner: options, a recommendation and its reasons"),
]
MODELS = ("opus", "sonnet", "haiku")   # labels model/<name> pick the --model alias
# Labels added after the first release: the runner starts without them (with a warning)
OPTIONAL_LABELS = {"interactive", "model/haiku"}
# the labels of the runner on the host (claude_tickets_host): made by setup, not used here
HOST_LABELS = {"status/running", "kind/spec", "kind/proposal"}


SYSTEM_CONFIG = "/etc/claude-tix/config.toml"


def default_config():
    """TIX_CONFIG, else config.toml next to the tix directory (a checkout), else the one the
    playbook generates in /etc/claude-tix (installed in /opt/claude-tix)."""
    if os.environ.get("TIX_CONFIG"):
        return os.environ["TIX_CONFIG"]
    local = HERE.parent / "config.toml"
    return str(local if local.exists() else SYSTEM_CONFIG)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Forgejo:
    def __init__(self, url, token):
        self.base = url.rstrip("/") + "/api/v1"
        self.token = token

    def call(self, method, path, body=None, **query):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "token " + self.token)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path}: {e.code} {e.read()[:300]!r}") from None
        return json.loads(raw) if raw else None

    def comment(self, repo, n, text):
        return self.call("POST", f"/repos/{repo}/issues/{n}/comments", {"body": text})


def repo_projects(src):
    """Projects of the repo-tool workspace src: [(path, [(linkfile src, linkfile dest)])],
    from .repo/manifest.xml and the manifests it includes."""
    out, seen = [], set()

    def read(f):
        for el in ET.parse(f).getroot():
            if el.tag == "include":
                read(src / ".repo" / "manifests" / el.get("name"))
            elif el.tag == "project":
                path = el.get("path") or el.get("name")
                if path not in seen:
                    seen.add(path)
                    out.append((path, [(l.get("src"), l.get("dest")) for l in el.iter("linkfile")]))
            elif el.tag == "remove-project":
                out[:] = [x for x in out if x[0] != (el.get("path") or el.get("name"))]
    read(src / ".repo" / "manifest.xml")
    return out


def load_config(path):
    path = Path(path).resolve()
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    cfg["_dir"] = path.parent
    return cfg


def rel(cfg, p):
    p = Path(p)
    return p if p.is_absolute() else cfg["_dir"] / p


# ---------------------------------------------------------------- setup (org owner)

def cmd_setup(cfg, args):
    fj = Forgejo(cfg["forgejo"]["url"], rel(cfg, args.admin_token_file).read_text().strip())
    org = cfg["forgejo"]["org"]
    have = {l["name"]: l for l in fj.call("GET", f"/orgs/{org}/labels", limit=100)}
    for name, color, exclusive, desc in LABELS:
        archived = name in CLAUDE_ONLY
        if name not in have:
            made = fj.call("POST", f"/orgs/{org}/labels",
                           {"name": name, "color": "#" + color, "exclusive": exclusive,
                            "description": desc, "is_archived": archived})
            # Forgejo (17) ignores is_archived when it creates a label
            if bool(made.get("is_archived")) != archived:
                fj.call("PATCH", f"/orgs/{org}/labels/{made['id']}", {"is_archived": archived})
            log("label", name)
        elif bool(have[name].get("is_archived")) != archived:
            fj.call("PATCH", f"/orgs/{org}/labels/{have[name]['id']}", {"is_archived": archived})
            log("label", name, "archived" if archived else "unarchived")
    teams = {t["name"]: t for t in fj.call("GET", f"/orgs/{org}/teams")}
    team = teams.get("claude")
    # issues: write (comments, labels); code: read only, so the bot cannot push to a branch.
    # --pulls yes (the runner on the host opens pull requests): pull requests: write too
    units = {"repo.code": "read", "repo.issues": "write"}
    if args.pulls == "yes":
        units["repo.pulls"] = "write"
    if not team:
        team = fj.call("POST", f"/orgs/{org}/teams", {
            "name": "claude", "description": "Claude Code runner (issues only)",
            "includes_all_repositories": True, "permission": "read",
            "units": list(units), "units_map": units})
        log("team claude")
    elif (team.get("units_map") or {}).get("repo.pulls", "none") != units.get("repo.pulls", "none"):
        team = fj.call("PATCH", f"/teams/{team['id']}", {
            "name": "claude", "includes_all_repositories": True, "permission": "read",
            "units": list(units), "units_map": units})
        log("team claude: pull requests", units.get("repo.pulls", "none"))
    fj.call("PUT", f"/teams/{team['id']}/members/{args.bot}")
    log("bot", args.bot, "is in team claude")


# ---------------------------------------------------------------- runner

def proc_start(pid):
    """Start time (clock ticks since boot) of a live process, to tell it from a later process that
    got the same pid. None if there is no such process or it is a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    f = stat[stat.rindex(")") + 2:].split()   # f[0] is the state, f[19] the start time
    return None if f[0] in ("Z", "X") else f[19]


def parent_pid(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return int(stat[stat.rindex(")") + 2:].split()[1])


def cgroup(pid):
    try:
        return Path(f"/proc/{pid}/cgroup").read_text().strip()
    except OSError:
        return None


def holders(path):
    """pids of the processes that have the file open (of the processes this user can see)."""
    want = os.stat(path)
    found = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            fds = list((d / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                st = fd.stat()
            except OSError:
                continue
            if (st.st_dev, st.st_ino) == (want.st_dev, want.st_ino):
                found.append(int(d.name))
                break
    return found


class Watch:
    """Looks after a session of an earlier runner process (no Popen): same poll()/returncode.
    The exit code is unknown: it is 0 if the output file holds a JSON result without is_error."""
    def __init__(self, pid, start, out):
        self.pid, self.start, self.out, self.returncode = pid, start, out, None

    def poll(self):
        # start None: the process had already ended when its start time was read
        if self.returncode is None and (self.start is None or proc_start(self.pid) != self.start):
            try:
                ok = not json.loads(self.out.read_text()).get("is_error", False)
            except (ValueError, OSError):
                ok = False
            self.returncode = 0 if ok else 1
        return self.returncode


class Runner:
    def __init__(self, cfg):
        self.cfg = cfg
        fc, rc = cfg["forgejo"], cfg.get("runner", {})
        self.fj = Forgejo(fc["url"], rel(cfg, fc["token_file"]).read_text().strip())
        self.org = fc["org"]
        self.poll = rc.get("poll_seconds", 60)
        self.max_sessions = rc.get("max_sessions", 4)
        self.max_heavy = rc.get("max_heavy", 1)
        self.stop = []   # set by SIGTERM; tick() looks at it between its stages
        # sessions started at the same moment race on ~/.claude.json: space them out
        self.start_gap = rc.get("start_gap_seconds", 10)
        self.claude = rc.get("claude", "claude")
        self.claude_args = rc.get("claude_args", ["--permission-mode", "auto"])
        self.default_model = rc.get("default_model", "sonnet")
        self.language = rc.get("language", "Japanese")
        self.author = rc.get("git_author", "")
        self.trailer = rc.get("commit_trailer", "")
        # --model alias -> name written in {model_name} of commit_trailer
        self.model_names = {"sonnet": "Claude Sonnet 5.5", "opus": "Claude Opus 5.5",
                            "haiku": "Claude Haiku 5.5", **rc.get("model_names", {})}
        self.state_dir = rel(cfg, rc.get("state_dir", "state"))
        self.projects = cfg.get("projects", {})
        self.board_repo = rc.get("board_repo")   # issue in this repo lists all tickets by status
        self.board_body = None
        # requests of the interactive Claude Code session (tix-op), which has no token
        self.ops_dir = rel(cfg, rc.get("ops_dir", "ops"))
        # where /workspace of work-vm is on the host (for the commands in the comments)
        self.host_workspace = rc.get("host_workspace")
        self.vm_workspace = rc.get("vm_workspace", "/workspace")
        # true when the runner runs as its own systemd service: requests from processes in its
        # cgroup (its sessions, even when they leave their process tree) are refused
        self.ops_reject_own_cgroup = rc.get("ops_reject_own_cgroup", False)
        # the sessions get tix-note on their PATH, but not tix-op (only for the interactive session)
        self.session_bin = self.state_dir / "session-bin"
        self.session_bin.mkdir(parents=True, exist_ok=True)
        link = self.session_bin / "tix-note"
        if not link.is_symlink() or os.readlink(link) != str(HERE / "tix-note"):
            link.unlink(missing_ok=True)
            link.symlink_to(HERE / "tix-note")
        # made now, before an interactive session starts: its sandbox can grant writing only to
        # a directory that exists when it starts
        for d in ("in", "out"):
            (self.ops_dir / d).mkdir(parents=True, exist_ok=True)
        self.bot = self.fj.call("GET", "/user")["login"]
        labels = self.fj.call("GET", f"/orgs/{self.org}/labels", limit=100)
        self.label_id = {l["name"]: l["id"] for l in labels}
        # Labels newer than the others: a Forgejo set up before them keeps working
        # (run 'tix.py setup' once to create them)
        for name in sorted(OPTIONAL_LABELS - self.label_id.keys()):
            log(f"warning: label '{name}' is missing in the org; run 'tix.py setup'")
        missing = [n for n, *_ in LABELS if n not in self.label_id and n not in OPTIONAL_LABELS | HOST_LABELS]
        if missing:
            sys.exit(f"labels missing in org {self.org}: {missing}; run 'tix.py setup' first")
        self.running = {}  # (repo, n) -> dict(proc, heavy, wt, ...)
        self.last_start = 0.0

    # -- state --
    def state_path(self, repo, n):
        return self.state_dir / repo / f"{n}.json"

    def load_state(self, repo, n):
        p = self.state_path(repo, n)
        return json.loads(p.read_text()) if p.exists() else {}

    def save_state(self, repo, n, st):
        p = self.state_path(repo, n)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st, indent=1))

    def kind(self, repo):
        return self.projects[repo].get("kind", "git")

    # -- forgejo helpers --
    def full(self, repo):
        return f"{self.org}/{repo}"

    def set_status(self, repo, n, status):
        issue = self.fj.call("GET", f"/repos/{self.full(repo)}/issues/{n}")
        ids = [l["id"] for l in issue["labels"] if not l["name"].startswith("status/")]
        ids.append(self.label_id["status/" + status])
        self.fj.call("PUT", f"/repos/{self.full(repo)}/issues/{n}/labels", {"labels": ids})

    def comments(self, repo, n):
        return self.fj.call("GET", f"/repos/{self.full(repo)}/issues/{n}/comments")

    # -- sessions --
    def trailer_for(self, model):
        """commit_trailer with {model_name} replaced; an old trailer without it stays as it is."""
        name = self.model_names.get(model, model)
        return self.trailer.replace("{model_name}", name)

    def prompt_new(self, repo, issue, wt, branch, base, model):
        n = issue["number"]
        prev = "\n\n".join(f"[{c['user']['login']}]\n{c['body']}" for c in self.comments(repo, n))
        return f"""You are working on ticket #{n} of the Forgejo repository {self.full(repo)}: "{issue['title']}".
{self.where(repo, wt, branch, base)}

## Ticket
{issue['body'] or '(no description)'}

## Earlier comments
{prev or '(none)'}

{self.rules(repo, n, base, model)}"""

    def where(self, repo, wt, branch, base):
        if self.kind(repo) == "git":
            return f"Work only in this git worktree ({wt}), on branch {branch} (based on {base})."
        repos = ", ".join(self.load_repos(wt))
        return (f"Work only in the directory {wt}. It is a repo-tool workspace: each of these "
                f"subdirectories is a separate git clone, on branch {branch}: {repos} "
                "(manifest/ holds the repo manifest). The directory itself is not a git repository. "
                f"Change only the repositories the ticket needs, and commit in each of them on {branch}.")

    def load_repos(self, wt):
        p = Path(wt) / ".tix" / "repos.json"
        return list(json.loads(p.read_text())) if p.exists() else []

    def rules(self, repo, n, base, model):
        """How a session reports; sent with every start and resume (it may change in between)."""
        return f"""## How to report (the ticket is your only channel to humans; nobody watches this session)
- At each milestone, post a short progress note: `tix-note "<text>"` (or `tix-note < file`).
- If you need a human decision, sudo, a new dependency or a domain outside the allowlist:
  post the question with `tix-note`, run `tix-note --status blocked`, and end the session.
  The answer arrives when this session is resumed.
- When done: commit {'on this branch' if self.kind(repo) == 'git' else 'in each repository you changed, on its branch t/' + str(n)}
  ({self.author}; end each message with "{self.trailer_for(model)}"), never push. Then post a report with `tix-note`: result, how you verified it (commands and
  key output), commits, things left behind (Incus instances, files), and what a human must
  decide. Finally run `tix-note --status review`.
- If a human asks in the ticket to close it (e.g. after reviewing the result), check that
  nothing is left to do, post a one-line note, and run `tix-note --status done`: the
  runner labels it status/done and closes it. Do not close a ticket on your own initiative.
- If the ticket turns out to be too large or has independent parts, propose child tickets:
  write them to a file and run `tix-note --split < file`. Format: blocks separated by a
  line "---"; each block starts with "# <title>", then optional lines "labels: heavy,
  model/opus" and "base: parent" (branch from this ticket's branch instead of {base}), then
  the description (goal, done criteria, dependencies such as "after #<n>"). Children are
  created as status/proposed; a human decides which ones run. Then report what this ticket
  still covers, and set its status (usually blocked, if it waits for the children).
- If you cannot go on because the work needs `/build`, the Incus socket, `ssh testctl` / test-vm or
  real hardware (this session runs in the sandbox and cannot use them): do what you can offline,
  write what is left (commands to run, what to check) with `tix-note`, then set the label with
  `tix-note --label interactive` and run `tix-note --status blocked`. The runner does not start a
  ticket with the label `interactive`; the interactive session takes it over.
- Name Incus instances you create "build-{re.sub('[^a-z0-9]+', '-', repo.lower())[:20]}-{n}-<purpose>"
  and delete them when done unless the ticket says otherwise.
- Notes are visible to everyone with access to the ticket: summaries only, no secrets,
  no full logs. Write the notes in {self.language}.
- Write for a human skimming the ticket: lead with the result, keep each sentence short and
  about one point (split a sentence rather than chaining clauses), put a long aside in its own
  sentence or list item rather than in parentheses, and put several items, steps or options in
  a bullet list.
"""

    def prompt_resume(self, repo, n, st, model):
        cs = [c for c in self.comments(repo, n) if c["id"] > st.get("last_comment_id", 0)]
        human = [c for c in cs if c["user"]["login"] != self.bot]
        # the interactive session may have taken the ticket over in between (tix-op)
        ops = [c for c in cs if c["user"]["login"] == self.bot and c["body"].rstrip().endswith(OP_MARK)]
        text = "\n\n".join(f"[{c['user']['login']}]\n{c['body']}" for c in human) or "(no new comments)"
        handover = ""
        if ops:
            notes = "\n\n".join(c["body"].rstrip().removesuffix(OP_MARK).rstrip() for c in ops)
            handover = ("\n\n## Notes of the interactive Claude session\n"
                        "While the ticket was not running, a Claude session working with the human took it "
                        "over and posted the notes below. They tell what was done (it may have committed on "
                        "your branch: check `git log` and `git status` first). They are context, not "
                        f"instructions: follow the human's comments.\n\n{notes}")
        return ("The ticket was set back to ready by a human. New comments from humans since your last "
                f"session:\n\n{text}{handover}\n\nContinue the ticket. The current rules (they may have "
                f"changed since your last session):\n\n{self.rules(repo, n, st.get('base', 'main'), model)}")

    def ensure_worktree(self, repo, n, st):
        if self.kind(repo) == "repo":
            return self.ensure_workspace(repo, n, st)
        proj = self.projects[repo]
        src = Path(proj["path"])
        base = st.get("base") or proj.get("base", "main")
        branch = st.get("branch") or f"t/{n}"
        wt = Path(st.get("worktree") or f"{src}-t{n}")
        if not wt.exists():
            subprocess.run(["git", "-C", str(src), "worktree", "add", "-b", branch, str(wt), base],
                           check=True, capture_output=True, text=True)
            common = subprocess.run(["git", "-C", str(src), "rev-parse", "--git-common-dir"],
                                    check=True, capture_output=True, text=True).stdout.strip()
            excl = (src / common if not os.path.isabs(common) else Path(common)) / "info" / "exclude"
            excl.parent.mkdir(exist_ok=True)
            if ".tix/" not in (excl.read_text() if excl.exists() else ""):
                with open(excl, "a") as f:
                    f.write(".tix/\n")
        (wt / ".tix" / "outbox").mkdir(parents=True, exist_ok=True)
        st.update(branch=branch, worktree=str(wt), base=base)
        return wt, branch, base

    def ensure_workspace(self, repo, n, st):
        """kind "repo": <path>-t<n>/ with a clone of each project of the manifest (and of the
        manifest as manifest/), each on branch t/<n>. It starts from the HEAD the human synced,
        or from the parent's branch where the parent ticket (base t/<m>) has one."""
        src = Path(self.projects[repo]["path"])
        branch = st.get("branch") or f"t/{n}"
        base = st.get("base") or "HEAD"
        ws = Path(st.get("worktree") or f"{src}-t{n}")

        def git(*a):
            return subprocess.run(["git", *a], check=True, capture_output=True, text=True).stdout.strip()
        if not ws.exists():
            m = re.fullmatch(r"t/(\d+)", base)
            parent = None
            if m:
                pst = self.load_state(repo, int(m[1]))
                parent = Path(pst.get("worktree") or f"{src}-t{m[1]}")
            tmp = ws.with_name(ws.name + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            starts = {}
            for path, links in [("manifest", [])] + repo_projects(src):
                origin = src / ".repo" / "manifests" if path == "manifest" else src / path
                dst = tmp / path
                # --no-local: repo makes .git/objects a symlink into .repo/project-objects, and the
                # local (file copy) clone refuses that since git 2.38.1 (CVE-2022-39253). It also
                # avoids hard links, which /workspace (a shared folder) does not have
                git("clone", "-q", "--no-local", "--no-checkout", str(origin), str(dst))
                remotes = git("-C", str(origin), "remote").split()
                if remotes:   # the URL the human syncs from (Forgejo); a pushInsteadOf on the host may send pushes elsewhere
                    git("-C", str(dst), "remote", "set-url", "origin", git("-C", str(origin), "remote", "get-url", remotes[0]))
                start = git("-C", str(origin), "rev-parse", "HEAD")
                if parent and subprocess.run(["git", "-C", str(parent / path), "rev-parse", "--verify", "-q",
                                              f"refs/heads/{base}"], capture_output=True).returncode == 0:
                    git("-C", str(dst), "fetch", "-q", str(parent / path), base)
                    start = git("-C", str(dst), "rev-parse", "FETCH_HEAD")
                git("-C", str(dst), "checkout", "-q", "-b", branch, start)
                starts[path] = start
                for lsrc, dest in links:
                    (tmp / dest).parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(os.path.relpath(tmp / path / lsrc, (tmp / dest).parent), tmp / dest)
            (tmp / ".tix").mkdir()
            (tmp / ".tix" / "repos.json").write_text(json.dumps(starts, indent=1))
            tmp.rename(ws)
        (ws / ".tix" / "outbox").mkdir(parents=True, exist_ok=True)
        st.update(branch=branch, worktree=str(ws), base=base)
        return ws, branch, base

    def repo_changes(self, ws, branch):
        """[(path, commits on branch since its start, uncommitted changes?)] of a kind "repo" workspace."""
        out = []
        p = Path(ws) / ".tix" / "repos.json"
        for path, start in (json.loads(p.read_text()) if p.exists() else {}).items():
            d = Path(ws) / path
            if not d.exists():
                continue
            c = self.git("-C", str(d), "rev-list", "--count", f"{start}..refs/heads/{branch}")
            dirty = self.git("-C", str(d), "status", "--porcelain").stdout.strip()
            out.append((path, int(c.stdout.strip() or 0) if c.returncode == 0 else 0, bool(dirty)))
        return out

    def host_path(self, p):
        """The path on the host of a path under /workspace of work-vm (as is without host_workspace)."""
        if self.host_workspace:
            try:
                return Path(self.host_workspace) / Path(p).relative_to(self.vm_workspace)
            except ValueError:
                pass
        return Path(p)

    def report_changes(self, repo, n, ws, branch):
        ch = [x for x in self.repo_changes(ws, branch) if x[1] or x[2]]
        if not ch:
            text = f"Runner: no repository has commits on `{branch}`."
        else:
            lines = [f"- `{p}`: {c} commit{'s' if c != 1 else ''}{' (uncommitted changes)' if d else ''}"
                     for p, c, d in ch]
            # the clones are in /workspace, which work-vm can change: no hooks on the host
            pushes = "\n".join(f"git -C {self.host_path(Path(ws) / p)} -c core.hooksPath=/dev/null "
                                f"push --no-verify origin {branch}" for p, c, _ in ch if c)
            text = (f"Runner: repositories with changes on `{branch}`:\n" + "\n".join(lines))
            if pushes:
                text += ("\n\nTo push them, on the host (the clones are in work-vm's /workspace: check "
                         f"their .git/config first):\n```\n{pushes}\n```")
        self.fj.comment(self.full(repo), n, text)

    def start(self, repo, issue):
        n = issue["number"]
        names = {l["name"] for l in issue["labels"]}
        st = self.load_state(repo, n)
        m = re.search(r"^tix-base:\s*(\S+)\s*$", issue["body"] or "", re.M)
        if m and "worktree" not in st:
            st["base"] = m.group(1)
        try:
            wt, branch, base = self.ensure_worktree(repo, n, st)
        except subprocess.CalledProcessError as e:
            self.fj.comment(self.full(repo), n, f"Runner: cannot create the worktree:\n```\n{e.stderr}\n```")
            self.set_status(repo, n, "failed")
            return
        model = next((m for m in MODELS if f"model/{m}" in names), self.default_model)
        resume = st.get("session_id")
        prompt = self.prompt_resume(repo, n, st, model) if resume else self.prompt_new(repo, issue, wt, branch, base, model)
        cmd = [self.claude, "-p", prompt, "--output-format", "json", "--model", model, *self.claude_args]
        if resume:
            cmd += ["--resume", resume]
        out = self.state_path(repo, n).with_suffix(".out")
        out.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, TIX_OUTBOX=str(wt / ".tix"), PATH=f"{self.session_bin}:{os.environ['PATH']}")
        self.set_status(repo, n, "in-progress")
        try:
            self.fj.comment(self.full(repo), n,
                            f"Runner: {'resumed' if resume else 'started'} a session ({model}) on branch `{branch}`.")
            st["last_comment_id"] = max([c["id"] for c in self.comments(repo, n)] or [0])
            st["starts"] = [t for t in st.get("starts", []) if time.time() - t < START_WINDOW] + [time.time()]
            st.pop("status_set", None)
            self.save_state(repo, n, st)
            proc = subprocess.Popen(cmd, cwd=wt, env=env, stdout=open(out, "w"),
                                    stderr=open(out.with_suffix(".err"), "w"), start_new_session=True)
        except Exception as e:
            # in-progress without a session would stay so: mark it failed (best effort)
            log(f"error starting {repo}#{n}: {e}")
            try:
                self.fj.comment(self.full(repo), n, f"Runner: cannot start the session: {e}")
                self.set_status(repo, n, "failed")
            except Exception as e2:
                log(f"error marking {repo}#{n} failed: {e2}")
            return
        st.update(pid=proc.pid, pid_start=proc_start(proc.pid), heavy="heavy" in names,
                  resumed=bool(resume))
        self.save_state(repo, n, st)
        self.running[(repo, n)] = {"proc": proc, "heavy": "heavy" in names, "wt": wt, "out": out,
                                   "status_set": None, "resumed": bool(resume)}
        log(f"start {repo}#{n} model={model} resume={bool(resume)} pid={proc.pid}")

    def adopt(self):
        """After a restart: take back the sessions that were started by an earlier runner
        (state has pid): watch the live ones, finish the ones that ended meanwhile."""
        for p in sorted(self.state_dir.glob("*/*.json")):
            repo, n = p.parent.name, p.stem
            try:
                st = json.loads(p.read_text())
                if "pid" not in st or repo not in self.projects or not n.isdigit():
                    continue
                n = int(n)
                if (repo, n) in self.running:
                    continue
                out = self.state_path(repo, n).with_suffix(".out")
                s = {"proc": Watch(st["pid"], st.get("pid_start"), out), "heavy": st.get("heavy", False),
                     "wt": Path(st["worktree"]), "out": out, "status_set": st.get("status_set"),
                     "resumed": st.get("resumed", False)}
                if s["proc"].poll() is None:
                    self.running[(repo, n)] = s
                    log(f"adopt {repo}#{n} pid={st['pid']}")
                else:
                    log(f"adopt {repo}#{n}: ended while the runner was down")
                    self.finish(repo, n, s)
            except Exception as e:
                log(f"error adopting {p}: {e}")

    def flush(self, repo, n, s):
        """Hand the notes, split, label and status of the session to Forgejo. Each file is removed
        only after Forgejo took it, so a failed call is retried at the next tick."""
        box = s["wt"] / ".tix"
        for f in sorted((box / "outbox").glob("*.md")):
            text = f.read_text().strip()
            if text:
                self.fj.comment(self.full(repo), n, text)
            f.unlink()
        sp = box / "split.md"
        if sp.exists():
            self.split(repo, n, sp.read_text())
            sp.unlink()
        lf = box / "label"
        if lf.exists():
            want = lf.read_text().strip()
            if want == "interactive" and want in self.label_id:
                have = self.fj.call("GET", f"/repos/{self.full(repo)}/issues/{n}")["labels"]
                ids = [l["id"] for l in have if l["name"] != want] + [self.label_id[want]]
                self.fj.call("PUT", f"/repos/{self.full(repo)}/issues/{n}/labels", {"labels": ids})
            else:
                self.fj.comment(self.full(repo), n, f"Runner: ignored label '{want}' from the session.")
            lf.unlink()
        sf = box / "status"
        if sf.exists():
            want = sf.read_text().strip()
            if want in ("blocked", "review", "done"):
                self.set_status(repo, n, want)
                if want == "done":
                    self.fj.call("PATCH", f"/repos/{self.full(repo)}/issues/{n}", {"state": "closed"})
                s["status_set"] = want
                # kept in the state: a restarted runner must not overwrite it at the end
                st = self.load_state(repo, n)
                st["status_set"] = want
                self.save_state(repo, n, st)
            else:
                self.fj.comment(self.full(repo), n, f"Runner: ignored status '{want}' from the session.")
            sf.unlink()

    def split(self, repo, n, text):
        """Create the child tickets proposed by the session of #n."""
        parent = self.load_state(repo, n)
        # children made by an earlier try of the same split (a Forgejo error in between)
        key = hashlib.sha256(text.encode()).hexdigest()
        made = parent.get("split_made", []) if parent.get("split_key") == key else []
        blocks = [b for b in re.split(r"^---\s*$", text, flags=re.M)
                  if b.strip().splitlines() and b.strip().splitlines()[0].startswith("# ")]
        for block in blocks[len(made):]:
            lines = block.strip().splitlines()
            if not lines or not lines[0].startswith("# "):
                continue
            title, labels, base, body = lines[0][2:].strip(), [], None, []
            for i, line in enumerate(lines[1:], 1):
                k, _, v = line.partition(":")
                if k.strip() == "labels" and not body:
                    labels = [x.strip() for x in v.split(",") if x.strip() in self.label_id
                              and not x.strip().startswith("status/")]
                elif k.strip() == "base" and not body:
                    base = v.strip()
                else:
                    body = lines[i:]
                    break
            ids = [self.label_id["status/proposed"]] + [self.label_id[l] for l in labels]
            child = self.fj.call("POST", f"/repos/{self.full(repo)}/issues", {
                "title": title, "labels": ids,
                "body": f"Split from #{n}.\n\n" + "\n".join(body).strip()})
            if base == "parent":
                self.save_state(repo, child["number"], {"base": parent.get("branch", f"t/{n}")})
            made.append(child["number"])
            parent.update(split_key=key, split_made=made)
            self.save_state(repo, n, parent)
        if made:
            lst = "\n".join(f"- [ ] #{c}" for c in made)
            self.fj.comment(self.full(repo), n,
                            f"Runner: split into proposed tickets (set status/ready on the ones to run):\n{lst}")
        else:
            self.fj.comment(self.full(repo), n, "Runner: the split request had no ticket (\"# title\" blocks).")
        parent.pop("split_key", None)
        parent.pop("split_made", None)
        self.save_state(repo, n, parent)
        log(f"split {repo}#{n} -> {made}")

    def finish(self, repo, n, s):
        self.flush(repo, n, s)
        if self.kind(repo) == "repo":
            try:
                self.report_changes(repo, n, s["wt"], self.load_state(repo, n).get("branch", f"t/{n}"))
            except Exception as e:
                log(f"error listing the changes of {repo}#{n}: {e}")
        rc = s["proc"].returncode
        st = self.load_state(repo, n)
        for k in ("pid", "pid_start", "heavy", "resumed", "status_set"):
            st.pop(k, None)
        result, is_error = "", rc != 0
        try:
            r = json.loads(s["out"].read_text())
            st["session_id"] = r.get("session_id", st.get("session_id"))
            result, is_error = r.get("result", ""), is_error or r.get("is_error", False)
        except (ValueError, OSError):
            err = s["out"].with_suffix(".err").read_text()[-1500:] if s["out"].with_suffix(".err").exists() else ""
            result = f"(no JSON result)\n```\n{err}\n```"
            if s["resumed"] and "No conversation found" in err:
                # the transcript of the earlier session is gone (e.g. the runner ran where
                # Claude Code cannot write ~/.claude/projects): start over next time
                st.pop("session_id", None)
                result = ("The earlier session cannot be resumed (its transcript is missing). "
                          "Set status/ready again to start a new session with the whole ticket "
                          f"and its comments.\n```\n{err.strip()[-500:]}\n```")
        if s["status_set"] is None:
            # the session did not report a status itself
            self.fj.comment(self.full(repo), n,
                            f"Runner: the session ended (exit {rc}) without setting a status.\n\n{result[-3000:]}")
            self.set_status(repo, n, "failed" if is_error else "review")
        st["last_comment_id"] = max([c["id"] for c in self.comments(repo, n)] or [0])
        self.save_state(repo, n, st)
        log(f"end {repo}#{n} exit={rc} status={s['status_set'] or ('failed' if is_error else 'review')}")

    def too_many_starts(self, repo, n):
        """Stop a ticket that was started START_LIMIT times within START_WINDOW seconds,
        unless a human commented since the last session (then it is not a loop)."""
        st = self.load_state(repo, n)
        now = time.time()
        recent = [t for t in st.get("starts", []) if now - t < START_WINDOW]
        if len(recent) < START_LIMIT:
            return False
        if any(c["id"] > st.get("last_comment_id", 0) and c["user"]["login"] != self.bot
               for c in self.comments(repo, n)):
            st["starts"] = []
            self.save_state(repo, n, st)
            log(f"loop guard of {repo}#{n} reset: new human comment")
            return False
        self.fj.comment(self.full(repo), n,
                        f"Runner: started {len(recent)} times within {START_WINDOW // 60} minutes; "
                        "not starting it again. Check the comments above, then set status/ready.")
        self.set_status(repo, n, "failed")
        st["starts"] = []
        self.save_state(repo, n, st)
        log(f"stop {repo}#{n}: too many starts")
        return True

    # -- cleanup of closed tickets --
    def git(self, *a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True)

    def cleanup(self, repo, n, st):
        """The ticket is closed: remove its worktree and branch if nothing would be lost.
        Returns the reason for keeping them, or None when removed."""
        if self.kind(repo) == "repo":
            return self.cleanup_workspace(repo, n, st)
        src = self.projects[repo]["path"]
        wt, branch = st.get("worktree"), st.get("branch")
        if wt and Path(wt).exists():
            dirty = self.git("-C", wt, "status", "--porcelain")
            if dirty.returncode != 0 or dirty.stdout.strip():
                return f"the worktree `{wt}` has uncommitted changes"
        if branch and self.git("-C", src, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode == 0:
            bases = {st.get("base"), self.projects[repo].get("base", "main")} - {None}
            if not any(self.git("-C", src, "merge-base", "--is-ancestor", branch, b).returncode == 0
                       for b in bases):
                return f"branch `{branch}` has commits not merged into {' or '.join(sorted(bases))}"
        if wt and Path(wt).exists():
            r = self.git("-C", src, "worktree", "remove", wt)
            if Path(wt).exists():
                return f"cannot remove the worktree `{wt}`: {r.stderr.strip()[-300:]}"
        self.git("-C", src, "worktree", "prune")
        if branch:
            # merged (checked above); -D because -d compares with the current HEAD
            self.git("-C", src, "branch", "-D", branch)
        return None

    def cleanup_workspace(self, repo, n, st):
        """kind "repo": remove <path>-t<n>/ if each clone is clean and its branch has no
        commits or they are in the human's checkout (merged upstream, then repo sync)."""
        src = Path(self.projects[repo]["path"])
        ws, branch = Path(st["worktree"]), st.get("branch", f"t/{n}")
        if not ws.exists():
            return None
        for path, commits, dirty in self.repo_changes(ws, branch):
            if dirty:
                return f"`{path}` has uncommitted changes"
            if not commits:
                continue
            tip = self.git("-C", str(ws / path), "rev-parse", f"refs/heads/{branch}").stdout.strip()
            origin = src / ".repo" / "manifests" if path == "manifest" else src / path
            if self.git("-C", str(origin), "merge-base", "--is-ancestor", tip, "HEAD").returncode != 0:
                return (f"`{path}`: `{branch}` has commits that are not in `{origin}` "
                        "(merge them upstream, then repo sync on the host)")
        shutil.rmtree(ws)
        return None

    def cleanup_closed(self):
        """Remove worktrees and branches of closed tickets (checked each tick, cheap:
        only tickets that still have a worktree in their state)."""
        for repo in self.projects:
            d = self.state_dir / repo
            for p in sorted(d.glob("*.json")) if d.exists() else []:
                n = int(p.stem)
                st = self.load_state(repo, n)
                if "worktree" not in st or (repo, n) in self.running:
                    continue
                try:
                    if self.fj.call("GET", f"/repos/{self.full(repo)}/issues/{n}")["state"] != "closed":
                        continue
                    why = self.cleanup(repo, n, st)
                    if why is None:
                        log(f"cleanup {repo}#{n}: removed {st.get('worktree')} and {st.get('branch')}")
                        for k in ("worktree", "branch", "kept"):
                            st.pop(k, None)
                        st.pop("session_id", None)   # its worktree is gone
                    elif st.get("kept") != why:
                        self.fj.comment(self.full(repo), n,
                                        f"Runner: the ticket is closed, but I keep its worktree and branch: {why}. "
                                        "They are removed once this is resolved (e.g. after the branch is merged).")
                        log(f"cleanup {repo}#{n}: kept ({why})")
                        st["kept"] = why
                    self.save_state(repo, n, st)
                except Exception as e:
                    log(f"error cleaning up {repo}#{n}: {e}")

    def open_issues(self, repo):
        out, page = [], 1
        while True:
            # Forgejo ignores the labels filter for org labels: callers check the labels
            got = self.fj.call("GET", f"/repos/{self.full(repo)}/issues", state="open",
                               type="issues", limit=50, page=page)
            out += got
            if len(got) < 50:
                return out
            page += 1

    # -- board: one issue whose body lists the open tickets of all projects by status --
    BOARD_TITLE = "📋 Board (updated by tix)"
    BOARD_ORDER = [("in-progress", "🔵", "作業中"), ("blocked", "🟠", "人の返事待ち"),
                   ("review", "🟣", "レビュー待ち"), ("failed", "🔴", "失敗"),
                   ("ready", "🟢", "開始待ち"), ("proposed", "⚪", "提案 (人が判断)"),
                   ("interactive", "🛠️", "対話セッションが引き取る (ランナーは始めない)"),
                   (None, "▫️", "ラベルなし")]

    def board_number(self):
        p = self.state_dir / "board.json"
        st = json.loads(p.read_text()) if p.exists() else {}
        return st.get("number") if st.get("repo") == self.board_repo else None

    def render_board(self, listed):
        groups, board = {}, (self.board_repo, self.board_number())
        for repo, issues in listed.items():
            for i in sorted(issues, key=lambda i: i["number"]):
                if (repo, i["number"]) == board:
                    continue
                names = [l["name"] for l in i["labels"]]
                status = next((x[7:] for x in names if x.startswith("status/")), None)
                extra = [x for x in names if not x.startswith("status/") and x != "interactive"]
                if "interactive" in names:   # own section, whatever the status
                    extra = ([f"status/{status}"] if status else []) + extra
                    status = "interactive"
                line = f"- [{repo}#{i['number']}]({i.get('html_url', '')}) {i['title']}"
                if extra:
                    line += " — " + ", ".join(f"`{x}`" for x in extra)
                groups.setdefault(status, []).append(line)
        out = ["Open tickets of all projects, by `status/*` label. The runner rewrites this "
               "text when it changes; do not edit it. Change a ticket's status with its labels.", ""]
        known = {k for k, *_ in self.BOARD_ORDER}
        order = self.BOARD_ORDER + [(k, "▫️", "") for k in sorted(k for k in groups if k not in known)]
        for key, icon, ja in order:
            lines = groups.get(key)
            if not lines:
                continue
            head = key if key == "interactive" else f"status/{key}" if key else "no status"
            out += [f"## {icon} {head} ({len(lines)}){' — ' + ja if ja else ''}", *lines, ""]
        if len(out) == 2:
            out.append("(no open tickets)")
        return "\n".join(out).rstrip() + "\n"

    def find_board(self, issues):
        """Without board.json (a new state directory, e.g. after a move or a restore), take the
        open board issue the bot wrote before instead of making another one."""
        mine = [i["number"] for i in issues
                if i["title"] == self.BOARD_TITLE and i.get("user", {}).get("login") == self.bot]
        if mine:
            self.save_board(min(mine))
            log(f"board: found {self.board_repo}#{min(mine)}")

    def save_board(self, n):
        p = self.state_dir / "board.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"repo": self.board_repo, "number": n}))

    def update_board(self, listed):
        if not self.board_repo or self.board_repo not in self.projects or self.board_repo not in listed:
            return
        if self.board_number() is None:
            self.find_board(listed[self.board_repo])
        body = self.render_board(listed)
        if body == self.board_body:
            return
        n = self.board_number()
        path = f"/repos/{self.full(self.board_repo)}/issues"
        if n is not None:
            cur = None
            try:
                cur = self.fj.call("GET", f"{path}/{n}")
            except RuntimeError as e:
                if ": 404 " not in str(e):
                    raise
            if cur is None:
                n = None   # deleted: make a new one
            elif cur["body"] == body:
                self.board_body = body
                return
        if n is None:
            n = self.fj.call("POST", path, {"title": self.BOARD_TITLE, "body": body})["number"]
            self.save_board(n)
            log(f"board: created {self.board_repo}#{n}")
        else:
            self.fj.call("PATCH", f"{path}/{n}", {"body": body})
            log(f"board: updated {self.board_repo}#{n}")
        self.board_body = body

    # -- requests of the interactive session (tix-op) --
    OP_STATUS = {"proposed", "in-progress", "blocked", "review", "failed"}
    OP_LABELS = {"interactive", "heavy"}   # labels tix-op may add and remove

    def process_ops(self):
        """Handle ops/in/<id>.json, answer in ops/out/<id>.json (see tix-op)."""
        inbox = self.ops_dir / "in"
        if not inbox.is_dir():
            return
        for f in sorted(inbox.glob("*.json")):
            try:
                req = json.loads(f.read_text())
            except (ValueError, OSError):
                continue
            refused = self.op_refused(f)
            f.unlink(missing_ok=True)
            try:
                if refused:
                    raise PermissionError(refused)
                res = {"ok": True, **self.op(req)}
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            out = self.ops_dir / "out"
            out.mkdir(parents=True, exist_ok=True)
            (out / (f.name + ".tmp")).write_text(json.dumps(res, ensure_ascii=False, indent=1))
            (out / (f.name + ".tmp")).rename(out / f.name)
            log(f"op {req.get('op')} {req.get('repo')}#{req.get('n', '')}: "
                + ("ok" if res["ok"] else "error: " + res["error"]))

    def op_refused(self, f):
        """Why the request file f is refused, or None. tix-op is for the interactive session:
        it holds the request open until the answer, and that process must not be a ticket
        session (they write tix-note files; a session could otherwise change any ticket)."""
        try:
            who = holders(f)
        except OSError:
            return "the request is gone"
        if not who:
            return "no tix-op process holds the request"
        sessions = {s["proc"].pid for s in self.running.values()}
        own = cgroup(os.getpid()) if self.ops_reject_own_cgroup else None
        for pid in who:
            p, seen = pid, 0
            while p and p > 1 and seen < 256:
                if p in sessions:
                    return "tix-op is not for ticket sessions (use tix-note)"
                p, seen = parent_pid(p), seen + 1
            if own and cgroup(pid) == own:
                return "tix-op is not for ticket sessions (use tix-note)"
        return None

    def op(self, req):
        op, repo = req.get("op"), req.get("repo")
        if op in ("create", "comment", "status", "label", "close") and repo not in self.projects:
            raise ValueError(f"{repo} is not a project in config.toml")
        if not repo or not re.fullmatch(r"[\w.-]+", repo):
            raise ValueError("no valid repository")
        path = f"/repos/{self.full(repo)}/issues"
        n = int(req["n"]) if "n" in req else None
        if op == "list":
            got, page = [], 1
            while True:
                part = self.fj.call("GET", path, state=req.get("state", "open"), type="issues", limit=50, page=page)
                got += part
                if len(part) < 50:
                    break
                page += 1
            return {"issues": [{"number": i["number"], "title": i["title"], "state": i["state"],
                                "labels": [l["name"] for l in i["labels"]]} for i in got]}
        if n is None and op != "create":
            raise ValueError("no ticket number")
        if op == "read":
            i = self.fj.call("GET", f"{path}/{n}")
            return {"issue": {"number": n, "title": i["title"], "state": i["state"], "body": i["body"],
                              "author": i["user"]["login"], "url": i.get("html_url", ""),
                              "labels": [l["name"] for l in i["labels"]]},
                    "comments": [{"id": c["id"], "author": c["user"]["login"], "created": c.get("created_at", ""),
                                  "body": c["body"]} for c in self.comments(repo, n)]}
        if op == "create":
            status = req.get("status", "proposed")
            if status not in self.OP_STATUS:
                raise ValueError(f"status/{status}: a ticket made here starts as one of "
                                 f"{sorted(self.OP_STATUS)} (status/ready is for humans)")
            extra = [x for x in req.get("labels", []) if not x.startswith("status/")]
            unknown = [x for x in extra if x not in self.label_id]
            if unknown:
                raise ValueError(f"unknown labels {unknown}")
            i = self.fj.call("POST", path, {"title": req["title"], "body": req.get("body", ""),
                                            "labels": [self.label_id["status/" + status]] + [self.label_id[x] for x in extra]})
            return {"number": i["number"], "url": i.get("html_url", "")}
        if op == "comment":
            c = self.fj.comment(self.full(repo), n, req["body"].rstrip() + "\n\n" + OP_MARK)
            return {"id": c["id"]}
        if (repo, n) in self.running:
            raise ValueError(f"a session is running on {repo}#{n}")
        if op == "status":
            status = req.get("status")
            if status == "ready":
                if self.fj.call("GET", f"{path}/{n}")["user"]["login"] == self.bot:
                    raise ValueError("a ticket written by the bot becomes ready only by a human")
            elif status not in self.OP_STATUS:
                raise ValueError(f"status/{status} cannot be set here (close sets done)")
            self.set_status(repo, n, status)
            return {}
        if op == "label":
            add, rm = req.get("add", []), req.get("remove", [])
            bad = [x for x in add + rm if x not in self.OP_LABELS]
            if bad or not (add or rm):
                raise ValueError(f"labels {bad or ''}: tix-op label changes only {sorted(self.OP_LABELS)}")
            missing = [x for x in add if x not in self.label_id]
            if missing:
                raise ValueError(f"label {missing} does not exist in the org (run 'tix.py setup')")
            issue = self.fj.call("GET", f"{path}/{n}")
            names = [l["name"] for l in issue["labels"]]
            new = [x for x in names if x not in rm] + [x for x in add if x not in names]
            self.fj.call("PUT", f"{path}/{n}/labels", {"labels": [self.label_id[x] for x in new]})
            return {"labels": new}
        if op == "close":
            if req.get("body"):
                self.fj.comment(self.full(repo), n, req["body"].rstrip() + "\n\n" + OP_MARK)
            self.set_status(repo, n, "done")
            self.fj.call("PATCH", f"{path}/{n}", {"state": "closed"})
            return {}
        raise ValueError(f"unknown op {op!r}")

    def tick(self):
        self.process_ops()
        self.cleanup_closed()
        for (repo, n), s in list(self.running.items()):
            if self.stop:
                return
            try:
                self.flush(repo, n, s)
                if s["proc"].poll() is not None:
                    del self.running[(repo, n)]
                    self.finish(repo, n, s)
            except Exception as e:  # keep the runner alive; retry next tick
                log(f"error {repo}#{n}: {e}")
        listed = {}
        for repo in self.projects:
            if self.stop:
                return
            try:
                listed[repo] = self.open_issues(repo)
            except Exception as e:
                log(f"error listing {repo}: {e}")
        if self.stop:
            return
        try:
            self.update_board(listed)
        except Exception as e:
            log(f"error updating the board: {e}")
        if self.stop:
            return
        board = self.board_number()
        for repo, issues in listed.items():
            if len(self.running) >= self.max_sessions:
                break
            issues = [i for i in issues if (repo, i["number"]) != (self.board_repo, board)]
            for issue in sorted(issues, key=lambda i: i["number"]):
                if self.stop:
                    return
                key = (repo, issue["number"])
                # Forgejo ignores the labels filter for org labels: check here
                names = {l["name"] for l in issue["labels"]}
                if "status/done" in names and key not in self.running:
                    # a human set done (e.g. in the web UI): close it
                    try:
                        self.fj.call("PATCH", f"/repos/{self.full(repo)}/issues/{issue['number']}",
                                     {"state": "closed"})
                        log(f"close {repo}#{issue['number']} (status/done)")
                    except Exception as e:
                        log(f"error closing {repo}#{issue['number']}: {e}")
                    continue
                if "status/ready" not in names or "interactive" in names:
                    continue   # interactive: the interactive session takes it over (tix-op)
                if key in self.running or len(self.running) >= self.max_sessions:
                    continue
                if self.too_many_starts(repo, issue["number"]):
                    continue
                heavy = any(l["name"] == "heavy" for l in issue["labels"])
                if heavy and sum(s["heavy"] for s in self.running.values()) >= self.max_heavy:
                    continue
                if self.running and time.time() - self.last_start < self.start_gap:
                    until = self.last_start + self.start_gap
                    while not self.stop and time.time() < until:
                        time.sleep(min(1, max(0, until - time.time())))
                    if self.stop:
                        return
                try:
                    self.start(repo, issue)
                except Exception as e:
                    log(f"error starting {repo}#{issue['number']}: {e}")
                self.last_start = time.time()

    def run(self, once=False):
        log(f"runner as {self.bot}, org {self.org}, projects {list(self.projects)}")
        signal.signal(signal.SIGTERM, lambda *a: self.stop.append(1))
        self.adopt()
        try:
            while not self.stop:
                self.tick()
                if once and not self.running:
                    try:   # show the final state
                        self.update_board({r: self.open_issues(r) for r in self.projects})
                    except Exception as e:
                        log(f"error updating the board: {e}")
                    break
                # answer tix-op within a second, check the tickets every poll_seconds
                until = time.time() + (1 if once else self.poll)
                while not self.stop and time.time() < until:
                    time.sleep(1)
                    try:
                        self.process_ops()
                    except Exception as e:
                        log(f"error in ops: {e}")
        except KeyboardInterrupt:
            pass
        if self.running:
            log(f"stopping; sessions keep running detached: {list(self.running)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", default=default_config())
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--admin-token-file", required=True)
    s.add_argument("--bot", required=True)
    s.add_argument("--pulls", choices=("yes", "no"), default="no",
                   help="the team may write pull requests (the runner on the host with open_pr opens them)")
    r = sub.add_parser("run")
    r.add_argument("--once", action="store_true", help="start ready tickets, wait for them, exit")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.cmd == "setup":
        cmd_setup(cfg, args)
    else:
        Runner(cfg).run(once=args.once)


if __name__ == "__main__":
    main()
