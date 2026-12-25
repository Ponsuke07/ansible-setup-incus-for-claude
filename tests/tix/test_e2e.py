#!/usr/bin/env python3
"""End-to-end test of tix.py against fake_forgejo.py and fake_claude.py (no network).
Run: python3 tests/test_e2e.py   (work files in tmp/e2e-*)"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent / "roles" / "claude_tickets" / "files"
sys.path.insert(0, str(HERE))
import fake_forgejo  # noqa: E402

ORG = "lab"
work = Path(os.environ.get("TIX_TEST_TMP", "/var/tmp/tix-test")) / f"e2e-{int(time.time())}"
work.mkdir(parents=True)
srv, st = fake_forgejo.serve(ORG)
url = f"http://127.0.0.1:{srv.server_port}"


def api(method, path, body=None, token="human-token"):
    req = urllib.request.Request(url + "/api/v1" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", "token " + token)
    with urllib.request.urlopen(req) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def sh(*a, **kw):
    return subprocess.run(a, check=True, capture_output=True, text=True, **kw).stdout.strip()


def status(n):
    return [l["name"] for l in st.issues[("demo", n)]["labels"] if l["name"].startswith("status/")]


def lid(name):
    return next(l["id"] for l in st.labels if l["name"] == name)


fails = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


# project repository with branch next
src = work / "demo"
src.mkdir()
sh("git", "init", "-q", "-b", "next", str(src))
(src / "README").write_text("demo\n")
sh("git", "-C", str(src), "add", "README")
sh("git", "-C", str(src), "-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", "init")
next_tip = sh("git", "-C", str(src), "rev-parse", "next")

(work / "secrets").mkdir()
(work / "secrets" / "bot").write_text("bot-token\n")
(work / "secrets" / "admin").write_text("admin-token\n")
cfg = work / "config.toml"
cfg.write_text(f"""
[forgejo]
url = "{url}"
org = "{ORG}"
token_file = "secrets/bot"

[runner]
poll_seconds = 1
max_sessions = 4
max_heavy = 1
start_gap_seconds = 1
claude = "{HERE / 'fake_claude.py'}"
claude_args = ["--permission-mode", "auto"]
default_model = "sonnet"
git_author = "git -c user.name=T -c user.email=t@x commit"
commit_trailer = "Co-Authored-By: {{model_name}} <n@x>"
vm_workspace = "{work}"
host_workspace = "/host/ws"

[projects.demo]
path = "{src}"
base = "next"
""")
env = dict(os.environ, FAKE_LOG=str(work / "fake.log"),
           FAKE_TIX_OP=json.dumps([sys.executable, str(ROOT / "tix" / "tix-op"), "-c", str(cfg), "--timeout", "20"]))
tix = [sys.executable, str(ROOT / "tix" / "tix.py"), "-c", str(cfg)]


def run_once():
    r = subprocess.run(tix + ["run", "--once"], env=env, capture_output=True, text=True, timeout=120)
    print("   runner:", " | ".join(l for l in r.stdout.splitlines() if " start " in l or " end " in l or " split " in l or "error" in l))
    if r.returncode != 0:
        print(r.stderr)
    return r


def events():
    return [json.loads(l) for l in open(work / "fake.log")]


# --- setup
r = subprocess.run(tix + ["setup", "--admin-token-file", "secrets/admin", "--bot", "claude-bot"],
                   capture_output=True, text=True)
check(r.returncode == 0 and len(st.labels) == 15, "setup creates 15 org labels (with interactive and the host runner's)")
check(st.teams and st.teams[0]["units_map"] == {"repo.code": "read", "repo.issues": "write"}
      and st.teams[0]["members"] == ["claude-bot"], "setup: team claude (code read, issues write) with the bot")
check(len([l for l in st.labels if l.get("is_archived")]) == 6,
      "setup archives the Claude-only labels at once (Forgejo ignores is_archived on create)")
subprocess.run(tix + ["setup", "--admin-token-file", "secrets/admin", "--bot", "claude-bot"], capture_output=True)
check(len(st.labels) == 15 and len(st.teams) == 1, "setup is idempotent")
subprocess.run(tix + ["setup", "--admin-token-file", "secrets/admin", "--bot", "claude-bot", "--pulls", "yes"],
               capture_output=True)
check(len(st.teams) == 1 and st.teams[0]["units_map"]
      == {"repo.code": "read", "repo.issues": "write", "repo.pulls": "write"},
      "setup --pulls yes: the team may write pull requests (code stays read)")
subprocess.run(tix + ["setup", "--admin-token-file", "secrets/admin", "--bot", "claude-bot"], capture_output=True)
check(st.teams[0]["units_map"] == {"repo.code": "read", "repo.issues": "write"},
      "setup without --pulls takes the pull requests away again")
check({l["name"] for l in st.labels if l.get("is_archived")}
      == {"status/proposed", "status/in-progress", "status/running", "status/blocked",
          "status/review", "status/failed"}, "setup archives the Claude-only labels")
for l in st.labels:
    l["is_archived"] = not l.get("is_archived")   # drift: setup must repair it
subprocess.run(tix + ["setup", "--admin-token-file", "secrets/admin", "--bot", "claude-bot"], capture_output=True)
check({l["name"] for l in st.labels if l.get("is_archived")}
      == {"status/proposed", "status/in-progress", "status/running", "status/blocked",
          "status/review", "status/failed"}, "setup repairs the archived flag of existing labels")

# A Forgejo set up before the newer labels: the runner still starts (warning only)
newer = [l for l in st.labels if l["name"] in ("interactive", "model/haiku")]
st.labels[:] = [l for l in st.labels if l not in newer]
r = run_once()
check(r.returncode == 0 and "label 'model/haiku' is missing" in r.stderr + r.stdout,
      "runner starts without the newer labels interactive and model/haiku (warns)")
st.labels.extend(newer)

# --- round 1: #1 asks a question and splits; #4/#5 heavy; #6 crashes; #7 bad status
api("POST", f"/repos/{ORG}/demo/issues", {"title": "big task", "body": "do it", "labels": [lid("status/ready"), lid("model/opus")]})
api("POST", f"/repos/{ORG}/demo/issues", {"title": "placeholder 2", "labels": []})
api("POST", f"/repos/{ORG}/demo/issues", {"title": "placeholder 3", "labels": []})
for n in (4, 5):
    api("POST", f"/repos/{ORG}/demo/issues", {"title": f"heavy {n}", "labels": [lid("status/ready"), lid("heavy")]})
api("POST", f"/repos/{ORG}/demo/issues", {"title": "crash", "labels": [lid("status/ready")]})
api("POST", f"/repos/{ORG}/demo/issues", {"title": "bad status", "labels": [lid("status/ready")]})
# placeholders 2/3 are closed so that split children get numbers 8 and 9
for n in (2, 3):
    st.issues[("demo", n)]["state"] = "closed"
r = run_once()
check(r.returncode == 0, "runner round 1 exits 0")

ev = events()
check(next(e for e in ev if e.get("n") == 1 and "start" in e)["model"] == "opus", "#1 runs with model/opus")
p1 = next(e for e in ev if e.get("n") == 1 and "start" in e)["prompt"]
check('"Co-Authored-By: Claude Opus 5.6 <n@x>"' in p1, "model/opus: trailer names Claude Opus 5.6")
p4 = next(e for e in ev if e.get("n") == 4 and "start" in e)["prompt"]
check('"Co-Authored-By: Claude Sonnet 5.6 <n@x>"' in p4, "default sonnet: trailer names Claude Sonnet 5.6")
check(status(1) == ["status/blocked"], "#1 blocked by the session")
c1 = [c["body"] for c in st.comments[("demo", 1)]]
check(any("progress: looked" in c for c in c1) and any("Question" in c for c in c1), "#1 notes posted as comments")
check(any("#8" in c and "#9" in c for c in c1), "#1 gets a checklist of the children")
check(st.issues[("demo", 8)]["title"] == "child A" and status(8) == ["status/proposed"]
      and "heavy" in [l["name"] for l in st.issues[("demo", 8)]["labels"]], "child #8 proposed, with label heavy")
check(st.issues[("demo", 9)]["body"].startswith("Split from #1."), "child #9 body says where it came from")
check(json.loads((work / "state" / "demo" / "9.json").read_text())["base"] == "t/1", "child #9 will branch from t/1")
h = sorted((e["n"], e.get("start") or e.get("end")) for e in ev if e.get("n") in (4, 5))
s4, e4 = [t for n, t in h if n == 4]
s5, e5 = [t for n, t in h if n == 5]
check(e4 <= s5 or e5 <= s4, "heavy #4 and #5 do not overlap (max_heavy = 1)")
check(status(4) == status(5) == ["status/review"], "#4 #5 review")
check(status(6) == ["status/failed"] and any("boom" in c["body"] for c in st.comments[("demo", 6)]),
      "#6 crash -> failed, stderr in the comment")
check(status(7) == ["status/review"], "#7: tix-note rejects an unknown status; runner sets review")
st1 = sorted(e["start"] for e in ev if "start" in e and e["n"] in (1, 4, 6, 7))
check(all(b - a >= 0.9 for a, b in zip(st1, st1[1:])), "sessions started at least start_gap_seconds apart")
check(".tix/" in (src / ".git" / "info" / "exclude").read_text(), ".tix/ excluded from git")
check(sh("git", "-C", str(src) + "-t1", "status", "--porcelain") == "", "worktree #1 clean (no .tix in status)")
check(not any(st.comments[("demo", 1)][i]["user"]["login"] != "claude-bot" for i in range(len(c1))),
      "all comments so far by the bot")

# --- round 2: human answers #1 and starts child #9
api("POST", f"/repos/{ORG}/demo/issues/1/comments", {"body": "answer: yes"})
api("PUT", f"/repos/{ORG}/demo/issues/1/labels", {"labels": [lid("status/ready"), lid("model/sonnet")]})
api("PUT", f"/repos/{ORG}/demo/issues/9/labels", {"labels": [lid("status/ready"), lid("model/haiku")]})
t1_before = sh("git", "-C", str(src), "rev-parse", "t/1")
r = run_once()
check(r.returncode == 0, "runner round 2 exits 0")
ev = events()
res = [e for e in ev if e.get("n") == 1 and "start" in e]
check(len(res) == 2 and res[1]["resume"] == "s-1", "#1 resumed with its session id")
check("answer: yes" in res[1]["prompt"] and "progress: looked" not in res[1]["prompt"],
      "resume prompt holds only the new human comment")
check(res[1]["model"] == "sonnet" and '"Co-Authored-By: Claude Sonnet 5.6 <n@x>"' in res[1]["prompt"],
      "resume with another model uses that model's name")
check("tix-note --status done" in res[1]["prompt"], "resume prompt restates the current rules")
check(status(1) == ["status/review"], "#1 review after resume (set by the runner)")
check(sh("git", "-C", str(src), "log", "--format=%s", "next..t/1").split() == ["final1", "wip1"], "commits on t/1")
check(subprocess.run(["git", "-C", str(src), "merge-base", "--is-ancestor", t1_before, "t/9"]).returncode == 0,
      "child #9 branched from t/1")
s9 = [e for e in ev if e.get("n") == 9 and "start" in e]
check(s9 and s9[0]["model"] == "haiku" and '"Co-Authored-By: Claude Haiku 5.5 <n@x>"' in s9[0]["prompt"],
      "#9 runs with model/haiku and names Claude Haiku 5.5")
check(subprocess.run(["git", "-C", str(src), "merge-base", "--is-ancestor", t1_before, "t/4"]).returncode != 0,
      "#4 branched from next (not from t/1)")
check(status(8) == ["status/proposed"] and not any(e.get("n") == 8 for e in ev), "proposed #8 did not run")
check(sh("git", "-C", str(src), "rev-parse", "next") == next_tip, "next unchanged")

# --- loop guard: a ticket started START_LIMIT times recently is not started again
api("POST", f"/repos/{ORG}/demo/issues", {"title": "looping", "labels": [lid("status/ready")]})  # 10
(work / "state" / "demo" / "10.json").write_text(json.dumps({"starts": [time.time() - 5] * 3}))
# --- lost session: resume fails -> session id dropped, next ready starts a new session
api("POST", f"/repos/{ORG}/demo/issues", {"title": "lost", "labels": [lid("status/ready")]})     # 11
r = run_once()
check(r.returncode == 0, "runner round 3 exits 0 (no endless loop with the ignored label filter)")
ev = events()
check(not any(e.get("n") == 10 for e in ev) and status(10) == ["status/failed"]
      and any("not starting it again" in c["body"] for c in st.comments[("demo", 10)]), "loop guard stops #10")
check(status(11) == ["status/blocked"] and sum(1 for e in ev if e.get("n") == 11 and "start" in e) == 1,
      "#11 blocked after one session")
check(all(status(k) != ["status/in-progress"] for k in (1, 4, 5, 6, 7, 9)), "finished tickets were not restarted")
api("PUT", f"/repos/{ORG}/demo/issues/11/labels", {"labels": [lid("status/ready")]})
run_once()
check(status(11) == ["status/failed"] and any("cannot be resumed" in c["body"] for c in st.comments[("demo", 11)]),
      "#11 resume fails: failed, with an explanation")
check("session_id" not in json.loads((work / "state" / "demo" / "11.json").read_text()), "#11 session id dropped")
api("POST", f"/repos/{ORG}/demo/issues/11/comments", {"body": "try again"})
api("PUT", f"/repos/{ORG}/demo/issues/11/labels", {"labels": [lid("status/ready")]})
n_before = len(events())
run_once()
e11 = [e for e in events()[n_before:] if e.get("n") == 11 and "start" in e]
check(len(e11) == 1 and e11[0]["resume"] is None and "try again" in e11[0]["prompt"]
      and "Question?" in e11[0]["prompt"], "#11 new session with the whole ticket and comments")

# --- a session closes a ticket when a human asks for it
api("POST", f"/repos/{ORG}/demo/issues", {"title": "close me", "body": "please close", "labels": [lid("status/ready")]})  # 12
run_once()
check(status(12) == ["status/done"] and st.issues[("demo", 12)]["state"] == "closed", "status done: labeled and closed")

# --- a human sets status/done in the web UI: the runner closes the ticket
api("PUT", f"/repos/{ORG}/demo/issues/7/labels", {"labels": [lid("status/done")]})
run_once()
check(st.issues[("demo", 7)]["state"] == "closed" and status(7) == ["status/done"], "status/done set by a human: closed")

# --- closed tickets: worktree and branch removed when nothing would be lost
def has_branch(n):
    return subprocess.run(["git", "-C", str(src), "rev-parse", "--verify", "-q", f"refs/heads/t/{n}"],
                          capture_output=True).returncode == 0


def state(n):
    return json.loads((work / "state" / "demo" / f"{n}.json").read_text())


run_once()   # #7 was closed in the last round; its cleanup comes with the next tick
for k in (7, 12):
    check(not Path(f"{src}-t{k}").exists() and not has_branch(k) and "worktree" not in state(k),
          f"closed #{k} without own commits: worktree and branch removed")
check(sh("git", "-C", str(src), "worktree", "list").count("\n") == len(
      [k for k in (1, 4, 5, 6, 9, 11) if Path(f"{src}-t{k}").exists()]), "git worktree list has no stale entries")
api("PATCH", f"/repos/{ORG}/demo/issues/1", {"state": "closed"})     # t/1 has unmerged commits
(Path(f"{src}-t4") / "scratch.txt").write_text("x\n")                # #4: uncommitted file
api("PATCH", f"/repos/{ORG}/demo/issues/4", {"state": "closed"})
run_once()
run_once()
kept1 = [c for c in st.comments[("demo", 1)] if "I keep its worktree" in c["body"]]
check(len(kept1) == 1 and "not merged" in kept1[0]["body"] and has_branch(1) and Path(f"{src}-t1").exists(),
      "closed #1 with unmerged commits: kept, one comment")
kept4 = [c for c in st.comments[("demo", 4)] if "I keep its worktree" in c["body"]]
check(len(kept4) == 1 and "uncommitted" in kept4[0]["body"] and Path(f"{src}-t4").exists(),
      "closed #4 with an uncommitted file: kept, one comment")
sh("git", "-C", str(src), "merge", "-q", "--ff-only", "t/1")         # a human merges t/1
run_once()
check(not Path(f"{src}-t1").exists() and not has_branch(1) and "kept" not in state(1),
      "#1 removed after its branch was merged")
check(Path(f"{src}-t9").exists() and has_branch(9), "open child #9 (based on t/1) untouched")

# --- loop guard: a new human comment since the last session resets it
api("POST", f"/repos/{ORG}/demo/issues", {"title": "busy", "labels": [lid("status/ready")]})          # 13
(work / "state" / "demo" / "13.json").write_text(json.dumps({"starts": [time.time() - 5] * 3, "last_comment_id": 0}))
api("POST", f"/repos/{ORG}/demo/issues/13/comments", {"body": "answer"})
n_before = len(events())
run_once()
check(any(e.get("n") == 13 and "start" in e for e in events()[n_before:])
      and not any("not starting it again" in c["body"] for c in st.comments[("demo", 13)]),
      "loop guard reset by a new human comment: #13 started")

# --- the claude command is missing: the ticket fails with a comment, it does not stay in progress
cfg.write_text(cfg.read_text().replace(str(HERE / "fake_claude.py"), "/nonexistent/claude"))
api("POST", f"/repos/{ORG}/demo/issues", {"title": "no claude", "labels": [lid("status/ready")]})     # 14
run_once()
check(status(14) == ["status/failed"] and any("cannot start the session" in c["body"] for c in st.comments[("demo", 14)]),
      "missing claude command: failed with a comment")

# --- board: one issue lists the open tickets by status, rewritten only when it changes
cfg.write_text(cfg.read_text().replace("[runner]\n", '[runner]\nboard_repo = "demo"\n'))
r = run_once()
bn = json.loads((work / "state" / "board.json").read_text())["number"]
b = st.issues[("demo", bn)]
check("board: created" in r.stdout and b["title"].startswith("📋"), "board issue created")
body = b["body"]
check("status/review" in body and "[demo#5](http://forgejo/lab/demo/issues/5) heavy 5 — `heavy`" in body
      and "[demo#13]" in body and "status/proposed" in body and "[demo#8]" in body,
      "board lists open tickets by status, with links and labels")
check("demo#12" not in body and "demo#7]" not in body and f"demo#{bn}]" not in body,
      "board leaves out closed tickets and itself")
check(not any(e.get("n") == bn for e in events()), "the board issue is never run")
r = run_once()
check("board:" not in r.stdout, "board not rewritten when nothing changed")
api("PUT", f"/repos/{ORG}/demo/issues/8/labels", {"labels": [lid("status/blocked"), lid("heavy")]})
r = run_once()
b = st.issues[("demo", bn)]["body"]
check("board: updated" in r.stdout and b.index("status/blocked") < b.index("[demo#8]") < b.index("status/review")
      and "status/proposed" not in b, "board follows a label change")
# a new state directory (moved, or lost with a restore of work-vm) finds the board again
(work / "state" / "board.json").unlink()
n_issues = len(st.issues)
r = run_once()
check("board: found" in r.stdout and "board: created" not in r.stdout and len(st.issues) == n_issues
      and json.loads((work / "state" / "board.json").read_text())["number"] == bn,
      "board: without board.json the runner takes the board issue it wrote before")
for k in range(60):   # more than one page of issues
    api("POST", f"/repos/{ORG}/demo/issues", {"title": f"bulk {k}"})
run_once()
check(st.issues[("demo", bn)]["body"].count("bulk ") == 60, "board pages through more than 50 issues")

# --- kind "repo": a repo-tool workspace (ags) with tools (linkfile gs) and games/a
ags = work / "ags"
(ags / ".repo" / "manifests").mkdir(parents=True)
(ags / ".repo" / "manifest.xml").write_text('<manifest><include name="default.xml" /></manifest>\n')
mf = ags / ".repo" / "manifests"
(mf / "default.xml").write_text("""<manifest>
  <remote name="local" fetch="." /><default remote="local" revision="main" />
  <project name="ags-tools" path="tools"><linkfile src="gs" dest="gs" /></project>
  <project name="ags-a" path="games/a" />
</manifest>
""")
for d, files in ((mf, ["default.xml"]), (ags / "tools", ["gs"]), (ags / "games" / "a", ["compose.yaml", ".gitignore"])):
    d.mkdir(parents=True, exist_ok=True)
    sh("git", "init", "-q", "-b", "main", str(d))
    for f in files:
        if not (d / f).exists():
            (d / f).write_text(".env\n" if f == ".gitignore" else f + "\n")
    sh("git", "-C", str(d), "add", *files)
    sh("git", "-C", str(d), "-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", "init")
    sh("git", "-C", str(d), "checkout", "-q", "--detach")          # repo sync leaves HEAD detached
    sh("git", "-C", str(d), "remote", "add", "local", f"http://forgejo/claude/{d.name}")
# like repo: .git/objects is a symlink into .repo/project-objects (a local clone refuses that)
po = ags / ".repo" / "project-objects" / "ags-tools.git"
po.mkdir(parents=True)
shutil.move(str(ags / "tools" / ".git" / "objects"), str(po / "objects"))
os.symlink(os.path.relpath(po / "objects", ags / "tools" / ".git"), ags / "tools" / ".git" / "objects")
(ags / "games" / "a" / ".env").write_text("SECRET=1\n")
os.symlink("tools/gs", ags / "gs")
cfg.write_text(cfg.read_text().replace("/nonexistent/claude", str(HERE / "fake_claude.py"))
              + f'\n[projects.ags]\nkind = "repo"\npath = "{ags}"\n')


def ags_status(n):
    return [l["name"] for l in st.issues[("ags", n)]["labels"] if l["name"].startswith("status/")]


def ags_comments(n):
    return [c["body"] for c in st.comments[("ags", n)]]


api("POST", f"/repos/{ORG}/ags/issues", {"title": "change a", "body": "repo-commit", "labels": [lid("status/ready")]})  # 1
n_before = len(events())
run_once()
ws1 = Path(f"{ags}-t1")
check(ags_status(1) == ["status/review"], "repo #1: session ran in the workspace, review")
check(all((ws1 / p / ".git").is_dir() for p in ("manifest", "tools", "games/a")), "repo #1: a clone per project and of the manifest")
check(all(sh("git", "-C", str(ws1 / p), "branch", "--show-current") == "t/1" for p in ("manifest", "tools", "games/a")),
      "repo #1: every clone on branch t/1")
check((ws1 / "gs").resolve() == (ws1 / "tools" / "gs").resolve(), "repo #1: linkfile gs -> tools/gs")
check(not (ws1 / "games" / "a" / ".env").exists(), "repo #1: ignored files (.env) are not copied")
check(sh("git", "-C", str(ws1 / "games" / "a"), "remote", "get-url", "origin") == "http://forgejo/claude/a",
      "repo #1: origin is the URL the human syncs from")
p1 = [e for e in events()[n_before:] if "start" in e][0]["prompt"]
check("not a git repository" in p1 and "in each repository you changed" in p1, "repo #1: prompt explains the workspace")
rc = [c for c in ags_comments(1) if "repositories with changes" in c]
check(len(rc) == 1 and "`games/a`: 1 commit" in rc[0] and "tools" not in rc[0].split("To send")[0]
      and f"git -C /host/ws/{(ws1 / 'games/a').relative_to(work)} -c core.hooksPath=/dev/null push --no-verify origin t/1" in rc[0], "repo #1: comment lists the changed repository and the push")

api("POST", f"/repos/{ORG}/ags/issues", {"title": "child", "body": "tix-base: t/1\nrepo-parent", "labels": [lid("status/ready")]})  # 2
api("POST", f"/repos/{ORG}/ags/issues", {"title": "dirty", "body": "repo-dirty", "labels": [lid("status/ready")]})  # 3
run_once()
check(ags_status(2) == ["status/review"] and any("no repository has commits on `t/2`" in c for c in ags_comments(2)),
      "repo #2 (tix-base: t/1): starts from the parent's branch, no own commits")
check(ags_status(3) == ["status/review"] and any("`tools`: 0 commits (uncommitted changes)" in c for c in ags_comments(3)),
      "repo #3: uncommitted changes are reported")

for k in (1, 2, 3):
    api("PATCH", f"/repos/{ORG}/ags/issues/{k}", {"state": "closed"})
run_once()
run_once()
check(not Path(f"{ags}-t2").exists(), "repo #2 closed without own commits: workspace removed")
k1 = [c for c in ags_comments(1) if "I keep its worktree" in c]
check(len(k1) == 1 and "games/a" in k1[0] and ws1.exists(), "repo #1 closed, not merged: kept, one comment")
k3 = [c for c in ags_comments(3) if "I keep its worktree" in c]
check(len(k3) == 1 and "uncommitted" in k3[0] and Path(f"{ags}-t3").exists(), "repo #3 closed with uncommitted changes: kept")
# a human merges t/1 upstream and syncs: the checkout's HEAD now contains it
sh("git", "-C", str(ags / "games" / "a"), "fetch", "-q", str(ws1 / "games" / "a"), "t/1")
sh("git", "-C", str(ags / "games" / "a"), "checkout", "-q", "--detach", "FETCH_HEAD")
run_once()
check(not ws1.exists() and "worktree" not in json.loads((work / "state" / "ags" / "1.json").read_text()),
      "repo #1 removed after the merge was synced")
check((ags / "games" / "a" / ".env").exists() and sh("git", "-C", str(ags / "tools"), "status", "--porcelain") == "",
      "the human's checkout is untouched")

# --- tix-op: the interactive session works on tickets through the runner (no token)
def tix_op(*args, stdin=None):
    """Start tix-op, let the runner (--once) answer, return (exit code, stdout, stderr)."""
    p = subprocess.Popen([sys.executable, str(ROOT / "tix" / "tix-op"), "-c", str(cfg), "--timeout", "60", *args],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p.stdin.write(stdin or ""); p.stdin.close()
    for _ in range(50):
        if any((work / "ops" / "in").glob("*.json")):
            break
        time.sleep(0.1)
    run_once()
    out, err = p.stdout.read(), p.stderr.read()
    return p.wait(), out, err


rc, out, err = tix_op("create", "demo", "--title", "made by the session", "--status", "in-progress",
                      "--label", "heavy", stdin="body text")
on = int(out.split()[0][1:]) if rc == 0 else None
check(rc == 0 and st.issues[("demo", on)]["body"] == "body text" and status(on) == ["status/in-progress"]
      and "heavy" in [l["name"] for l in st.issues[("demo", on)]["labels"]]
      and st.issues[("demo", on)]["user"]["login"] == "claude-bot", "tix-op create: in-progress, labels, by the bot")
check(not any(e.get("n") == on and "start" in e for e in events()), "tix-op create: no session is started for it")
rc, out, err = tix_op("create", "demo", "--title", "x", "--status", "ready")
check(rc != 0 and "status/ready is for humans" in err, "tix-op create: status/ready is refused")
rc, out, err = tix_op("comment", "demo", str(on), stdin="progress from the session")
check(rc == 0 and st.comments[("demo", on)][-1]["body"] == "progress from the session\n\n<!-- tix-op -->", "tix-op comment (with the marker)")
rc, out, err = tix_op("read", "demo", str(on))
check(rc == 0 and "made by the session" in out and "body text" in out and "progress from the session" in out,
      "tix-op read: issue and comments")
rc, out, err = tix_op("list", "demo")
check(rc == 0 and f"#{on} " in out and "in-progress" in out, "tix-op list")
rc, out, err = tix_op("status", "demo", str(on), "ready")
check(rc != 0 and "only by a human" in err and status(on) == ["status/in-progress"],
      "tix-op status ready: refused on a ticket the bot wrote")
api("POST", f"/repos/{ORG}/demo/issues", {"title": "by a human", "labels": [lid("status/blocked")]})
hn = max(k[1] for k in st.issues if k[0] == "demo")
rc, out, err = tix_op("status", "demo", str(hn), "review")
check(rc == 0 and status(hn) == ["status/review"], "tix-op status review")
rc, out, err = tix_op("close", "demo", str(on), stdin="done here")
check(rc == 0 and st.issues[("demo", on)]["state"] == "closed" and status(on) == ["status/done"]
      and st.comments[("demo", on)][-1]["body"].startswith("done here"), "tix-op close: comment, done, closed")
rc, out, err = tix_op("comment", "other-repo", "1", stdin="x")
check(rc != 0 and "not a project" in err, "tix-op: writes only to projects in config.toml")
r = subprocess.run([sys.executable, str(ROOT / "tix" / "tix-op"), "-c", str(cfg), "--timeout", "1", "list", "demo"],
                   capture_output=True, text=True)
check(r.returncode != 0 and "is the runner running" in r.stderr and not any((work / "ops" / "in").glob("*.json")),
      "tix-op without a runner: times out and takes its request back")

(work / "ops" / "in" / "forged.json").write_text(json.dumps({"op": "list", "repo": "demo"}))
run_once()
fo = work / "ops" / "out" / "forged.json"
check(fo.exists() and not json.loads(fo.read_text())["ok"] and "holds the request" in json.loads(fo.read_text())["error"],
      "tix-op: a request file that no tix-op holds is refused")
fo.unlink(missing_ok=True)
api("POST", f"/repos/{ORG}/demo/issues", {"title": "session uses tix-op", "body": "tixop-test", "labels": [lid("status/ready")]})
tn = max(k[1] for k in st.issues if k[0] == "demo")
run_once()
tc = [c["body"] for c in st.comments[("demo", tn)]]
check(any("tix-op rc=1" in c and "not for ticket sessions" in c for c in tc)
      and not any("from the session" in c for c in tc) and status(tn) == ["status/review"],
      "tix-op from a ticket session: not on its PATH, and refused by the runner")

api("POST", f"/repos/{ORG}/demo/issues", {"title": "forgejo fails once", "body": "retry-test", "labels": [lid("status/ready")]})
rt = max(k[1] for k in st.issues if k[0] == "demo")
st.faults.append(["POST", f"/repos/{ORG}/demo/issues", 1, 1])   # child A passes, child B fails once
run_once()
titles = [i["title"] for k, i in st.issues.items() if k[0] == "demo" and i["title"].startswith("retry child")]
rc_ = [c["body"] for c in st.comments[("demo", rt)]]
check(sorted(titles) == ["retry child A", "retry child B"] and status(rt) == ["status/review"],
      "Forgejo error in a split: retried without making a child twice; the status still arrives")
check(sum("note before the split" in c for c in rc_) == 1 and sum("split into proposed" in c for c in rc_) == 1,
      "Forgejo error in a split: the note and the split comment are posted once")
check(st.faults[0][3] == 0 and "split_made" not in state(rt),
      "the injected error happened; the split progress is dropped from the state when done")
st.faults.clear()

# --- label interactive: the runner does not start it; the board lists it apart; tix-op sets and removes it
api("POST", f"/repos/{ORG}/demo/issues", {"title": "needs hardware", "body": "iactive-test",
                                          "labels": [lid("status/ready"), lid("interactive")]})
inn = max(k[1] for k in st.issues if k[0] == "demo")
n_before = len(events())
run_once()
check(not any(e.get("n") == inn for e in events()[n_before:]) and status(inn) == ["status/ready"],
      "interactive: a ready ticket is not started")
bn = json.loads((work / "state" / "board.json").read_text())["number"]
bd = st.issues[("demo", bn)]["body"]
check("## 🛠️ interactive" in bd and bd.index("## 🛠️ interactive") < bd.index(f"[demo#{inn}]")
      and "`status/ready`" in bd.split(f"[demo#{inn}]")[1].splitlines()[0], "board: interactive tickets in their own section")
rc, out, err = tix_op("list", "demo")
check(rc == 0 and any(l.startswith(f"#{inn} ") and "interactive" in l for l in out.splitlines()),
      "tix-op list shows the interactive label")
rc, out, err = tix_op("label", "demo", str(inn), "--add", "status/done")
check(rc != 0 and "changes only" in err, "tix-op label: only interactive and heavy")
n_before = len(events())
# removing the label lets the same runner round start it; the session cannot go on and hands it over
rc, out, err = tix_op("label", "demo", str(inn), "--remove", "interactive")
ie = [e for e in events()[n_before:] if e.get("n") == inn and "start" in e]
check(rc == 0 and len(ie) == 1, "tix-op label --remove interactive: the ticket is started")
check(len(ie) == 1 and "tix-note --label interactive" in ie[0]["prompt"]
      and "does not start a" in ie[0]["prompt"], "session prompt tells how to hand over with interactive")
names = [l["name"] for l in st.issues[("demo", inn)]["labels"]]
check(status(inn) == ["status/blocked"] and "interactive" in names,
      "a session that cannot go on sets interactive and blocked")
rc, out, err = tix_op("label", "demo", str(inn), "--remove", "interactive")
check(rc == 0 and "interactive" not in [l["name"] for l in st.issues[("demo", inn)]["labels"]]
      and status(inn) == ["status/blocked"], "tix-op label --remove interactive (status kept)")
rc, out, err = tix_op("label", "demo", str(inn), "--add", "interactive")
check(rc == 0 and "interactive" in [l["name"] for l in st.issues[("demo", inn)]["labels"]], "tix-op label --add interactive")
api("PUT", f"/repos/{ORG}/demo/issues/{inn}/labels", {"labels": [lid("status/ready"), lid("interactive")]})
n_before = len(events())
run_once()
check(not any(e.get("n") == inn for e in events()[n_before:]), "interactive with status/ready (after blocked): still not started")
rc, out, err = tix_op("create", "demo", "--title", "interactive from start", "--status", "in-progress",
                      "--label", "interactive")
check(rc == 0 and "interactive" in [l["name"] for l in st.issues[("demo", int(out.split()[0][1:]))]["labels"]],
      "tix-op create --label interactive")
st.issues[("demo", inn)]["state"] = "closed"   # keep it out of the later rounds

# --- handover: the interactive session took a review ticket over; the resumed session gets its notes
api("POST", f"/repos/{ORG}/demo/issues", {"title": "hand over", "body": "handoff-test", "labels": [lid("status/ready")]})
hv = max(k[1] for k in st.issues if k[0] == "demo")
run_once()
check(status(hv) == ["status/review"], "handover: first session ends in review")
rc, out, err = tix_op("comment", "demo", str(hv), stdin="took over: fixed X in commit abc")
api("POST", f"/repos/{ORG}/demo/issues/{hv}/comments", {"body": "please continue (handoff-test)"})
api("PUT", f"/repos/{ORG}/demo/issues/{hv}/labels", {"labels": [lid("status/ready")]})
n_before = len(events())
run_once()
rp = [e for e in events()[n_before:] if e.get("n") == hv and "start" in e]
check(len(rp) == 1 and rp[0]["resume"] and status(hv) == ["status/review"], "handover: the session is resumed")
pr = rp[0]["prompt"] if rp else ""
check("Notes of the interactive Claude session" in pr and "took over: fixed X in commit abc" in pr
      and "not instructions" in pr and "<!-- tix-op -->" not in pr
      and pr.index("please continue") < pr.index("Notes of the interactive"),
      "handover: resume prompt has the human's comment, then the session's notes as context")
check("Runner:" not in pr.split("Notes of the interactive")[1].split("Continue the ticket")[0],
      "handover: runner comments are not passed as notes")

# --- runner restart: sessions that run (or ended) while the runner is down are picked up again
import signal
import threading


def start_runner():
    return subprocess.Popen(tix + ["run", "--once"], env=env, stdout=subprocess.PIPE, text=True)


def wait_for(cond, secs=30):
    t = time.time()
    while time.time() - t < secs and not cond():
        time.sleep(0.2)
    return cond()


release = Path(str(work / "fake.log") + ".release")
for variant, body in (("mid-session", "restart-test"), ("ended while down", "restart-test silent"),
                      ("status before the restart", "restart-test early")):
    release.unlink(missing_ok=True)
    api("POST", f"/repos/{ORG}/demo/issues", {"title": variant, "body": body, "labels": [lid("status/ready")]})
    rn = max(k[1] for k in st.issues if k[0] == "demo")
    n_before = len(events())
    rp1 = start_runner()
    started = wait_for(lambda: any(e.get("n") == rn and "start" in e for e in events()[n_before:])
                       and "pid" in state(rn))
    if "early" in body:
        wait_for(lambda: status(rn) == ["status/review"])
    t_term = time.time()
    rp1.send_signal(signal.SIGTERM)
    rp1.wait(timeout=30)
    check(time.time() - t_term < 5, f"restart ({variant}): the runner stops within 5 s of SIGTERM")
    check(started and rp1.returncode == 0, f"restart ({variant}): runner stopped while the session runs")
    if variant == "status before the restart":
        check(status(rn) == ["status/review"], f"restart ({variant}): the first runner set review")
        api("POST", f"/repos/{ORG}/demo/issues/{rn}/comments", {"body": "a human looks at it"})
    if variant != "ended while down":
        threading.Timer(2, release.touch).start()
        rp2 = start_runner()
        out2 = rp2.communicate(timeout=60)[0]
        check(f"adopt demo#{rn} " in out2, "restart (mid-session): the new runner adopts the live session")
    else:
        release.touch()
        check(wait_for(lambda: any(e.get("n") == rn and "end" in e for e in events())),
              "restart (ended while down): the session ended while the runner was down")
        time.sleep(0.5)
        rp2 = start_runner()
        out2 = rp2.communicate(timeout=60)[0]
        check(f"adopt demo#{rn}: ended" in out2, "restart (ended while down): the new runner finishes it")
    check(rp2.returncode == 0 and status(rn) == ["status/review"], f"restart ({variant}): status review")
    check(len([e for e in events() if e.get("n") == rn and "start" in e]) == 1,
          f"restart ({variant}): the session was not started again")
    check("pid" not in state(rn) and state(rn).get("session_id") == f"s-restart-{rn}",
          f"restart ({variant}): pid dropped, session id kept")
    check(any("progress before the restart" in c["body"] for c in st.comments[("demo", rn)]),
          f"restart ({variant}): the note of the session reached the ticket")
    if variant == "ended while down":
        check(any("without setting a status" in c["body"] for c in st.comments[("demo", rn)]),
              "restart (ended while down): the runner reports the end")
    if variant == "status before the restart":
        check(not any("without setting a status" in c["body"] for c in st.comments[("demo", rn)]),
              "restart (status before the restart): the status of the session is kept")

# --- SIGTERM while the runner waits for start_gap_seconds before the next start
gap_cfg = work / "config-gap.toml"
gap_cfg.write_text(cfg.read_text().replace("start_gap_seconds = 1", "start_gap_seconds = 60"))
release.unlink(missing_ok=True)
gap = []
for i in range(2):
    api("POST", f"/repos/{ORG}/demo/issues", {"title": f"gap {i}", "body": "restart-test silent", "labels": [lid("status/ready")]})
    gap.append(max(k[1] for k in st.issues if k[0] == "demo"))
n_before = len(events())
rp = subprocess.Popen([sys.executable, str(ROOT / "tix" / "tix.py"), "-c", str(gap_cfg), "run", "--once"],
                      env=env, stdout=subprocess.PIPE, text=True)
first = wait_for(lambda: any(e.get("n") in gap and "start" in e for e in events()[n_before:]))
time.sleep(1)   # the runner is now in the 60 s gap before the second start
t_term = time.time()
rp.send_signal(signal.SIGTERM)
rp.wait(timeout=90)
check(first and time.time() - t_term < 5, "SIGTERM during the start gap: the runner stops within 5 s")
check(len([e for e in events()[n_before:] if e.get("n") in gap and "start" in e]) == 1,
      "SIGTERM during the start gap: the second ticket is not started")
release.touch()
wait_for(lambda: any(e.get("n") in gap and "end" in e for e in events()[n_before:]))
for g in gap:
    st.issues[("demo", g)]["state"] = "closed"   # keep them out of later rounds

# --- tix-note: --help shows the usage, an unknown option is refused; a note may start with "- "
box = work / "note-box"
note_sh = str(HERE.parent.parent / "roles/claude_tickets/files/tix/tix-note")
nenv = dict(os.environ, TIX_OUTBOX=str(box))
h = subprocess.run([note_sh, "--help"], env=nenv, capture_output=True, text=True)
u = subprocess.run([note_sh, "--helpx"], env=nenv, capture_output=True, text=True)
k = subprocess.run([note_sh, "- a finding"], env=nenv, capture_output=True, text=True)
notes = [p.read_text() for p in sorted((box / "outbox").glob("*.md"))] if box.exists() else []
check(h.returncode == 0 and "tix-note --verdict ok|changes" in h.stdout and u.returncode == 2
      and "unknown option --helpx" in u.stderr and k.returncode == 0 and notes == ["- a finding\n"],
      f"tix-note: --help and unknown options post nothing ({notes})")

srv.shutdown()
print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
