#!/usr/bin/env python3
"""Stand-in for `claude -p ... --output-format json` (tests only). Behavior by ticket number
(from the worktree name <project>-t<N>), recorded in $FAKE_LOG."""
import json
import os
import re
import subprocess
import sys
import time

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
resume = args[args.index("--resume") + 1] if "--resume" in args else None
n = int(re.search(r"-t(\d+)$", os.getcwd())[1])
log = open(os.environ["FAKE_LOG"], "a")
log.write(json.dumps({"n": n, "start": time.time(), "resume": resume,
                      "model": args[args.index("--model") + 1], "prompt": prompt}) + "\n")
log.flush()


def note(*a, stdin=None):
    subprocess.run(["tix-note", *a], input=stdin, text=True, check=True)


def commit(name):
    open(name, "w").write(name + "\n")
    subprocess.run(["git", "add", name], check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", name], check=True)


def done(result="ok", sid=None):
    log.write(json.dumps({"n": n, "end": time.time()}) + "\n")
    print(json.dumps({"type": "result", "session_id": sid or f"s-{n}", "result": result, "is_error": False}))
    sys.exit(0)


if not os.path.exists(".git"):    # kind "repo": a directory of clones
    assert "not a git repository" in prompt and "games/a" in prompt, prompt
    if "repo-commit" in prompt:
        os.chdir("games/a")
        commit("a1")
        os.chdir("../..")
    if "repo-parent" in prompt:
        assert os.path.exists("games/a/a1"), "parent's commit missing"
    if "repo-dirty" in prompt:
        open("tools/scratch.txt", "w").write("x\n")
    note("--status", "review")
    done()
if "retry-test" in prompt:        # the test makes Forgejo fail the second child ticket once
    note("note before the split")
    note("--split", stdin="# retry child A\n\ndo A\n---\n# retry child B\n\ndo B\n")
    note("--status", "review")
    done()
if "tixop-test" in prompt:        # a session must not use tix-op (only tix-note)
    import shutil
    assert shutil.which("tix-note") and not shutil.which("tix-op"), os.environ["PATH"]
    r = subprocess.run(json.loads(os.environ["FAKE_TIX_OP"]) + ["comment", "demo", str(n)],
                       input="from the session", capture_output=True, text=True)
    note(f"tix-op rc={r.returncode} {r.stderr.strip()}")
    note("--status", "review")
    done()
if "restart-test" in prompt:      # runs until the test creates $FAKE_LOG.release
    note("progress before the restart")
    if "early" in prompt:         # the status is set before the runner restarts
        note("--status", "review")
    while not os.path.exists(os.environ["FAKE_LOG"] + ".release"):
        time.sleep(0.2)
    if "silent" not in prompt and "early" not in prompt:
        note("--status", "review")
    done(sid=f"s-restart-{n}")
if "iactive-test" in prompt:      # cannot go on: needs hardware
    note("needs real hardware; commands to run: ...")
    note("--label", "interactive")
    note("--status", "blocked")
    done(sid=f"s-iactive-{n}")
if "handoff-test" in prompt:
    note("--status", "review")
    done(sid=f"s-handoff-{n}")
if n == 1 and not resume:
    note("progress: looked at the code")
    commit("wip1")
    note("--split", stdin="# child A\nlabels: heavy\n\ndo A\n---\n# child B\nbase: parent\n\ndo B after #1\n")
    note("Question: may I use X?")
    note("--status", "blocked")
    done("asked")
if n == 1 and resume:
    assert "answer: yes" in prompt, prompt
    commit("final1")
    note("report: done")
    done("finished")             # no status: the runner sets review
if n in (8, 9):
    assert "Split from #1" in prompt
    note("--status", "review")
    done()
if n in (4, 5):                  # heavy: must not overlap
    time.sleep(2)
    note("--status", "review")
    done()
if n == 6:
    print("boom", file=sys.stderr)
    sys.exit(1)                  # no JSON: the runner sets failed
if n == 11 and not resume:
    note("Question?")
    note("--status", "blocked")
    done(sid="lost-11")
if n == 11 and resume:
    print("No conversation found with session ID: " + resume, file=sys.stderr)
    sys.exit(1)
if n == 12:                       # a human asked to close it
    assert "please close" in prompt
    note("nothing left to do; closing")
    note("--status", "done")
    done()
if n == 7:
    rc = subprocess.run(["tix-note", "--status", "bogus"]).returncode  # not a status
    assert rc == 2, rc
    done()
