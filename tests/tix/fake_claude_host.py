#!/usr/bin/env python3
"""Stand-in for `claude -p --output-format json` in a ticket VM of tix_host.py (tests only).
Reads the prompt on stdin; behaves by the ticket number in it; logs to $FAKE_LOG."""
import json
import os
import re
import subprocess
import sys
import time

prompt = sys.stdin.read()
args = sys.argv[1:]
n = int(re.search(r"ticket #(\d+) ", prompt)[1])
role = "review" if prompt.startswith("You are reviewing") else "work"
log = open(os.environ["FAKE_LOG"], "a")
log.write(json.dumps({"n": n, "role": role, "model": args[args.index("--model") + 1], "args": args, "prompt": prompt,
                      "env": {k: os.environ.get(k) for k in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
                                                             "CLAUDE_CODE_OAUTH_TOKEN", "https_proxy", "TIX_CACHE")},
                      "files": sorted(os.listdir("."))}) + "\n")
log.flush()


def git(*a):
    return subprocess.run(["git", *a], check=True, capture_output=True, text=True).stdout


def note(*a, stdin=None):
    subprocess.run(["tix-note", *a], input=stdin, text=True, check=True)


def commit(name):
    open(name, "w").write(name + "\n")
    git("add", name)
    git("-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", name)


def done():
    print(json.dumps({"type": "result", "result": "ok", "is_error": False}))
    sys.exit(0)


if role == "review":                # ok, unless the ticket asks for changes until "fixed" exists
    stubborn = "review-stubborn-test" in prompt
    if ("review-changes-test" in prompt and not os.path.exists("fixed")) or stubborn:
        note("- fixed is missing: add it")
        note("--verdict", "changes")
    elif "cache-test" in prompt:      # the review reads the cache too
        cache = os.getcwd().rsplit("/home/dev", 1)[0] + os.environ["TIX_CACHE"]
        note("review dep: " + " ".join(open(os.path.join(cache, "dep.txt")).read().split()))
        note("--verdict", "ok")
    else:
        note("looks fine; checked: " + ("diff seen" if "+++ b/" in prompt else "no diff"))
        note("--verdict", "ok")
    done()
if "review-changes-test" in prompt or "review-stubborn-test" in prompt:
    if "asked for changes" in prompt:
        commit("fixed")
        note("result: added fixed")
    else:
        commit("work")
        note("halfway: started")
        note("result: did the work")
    note("--status", "review")
    done()
if "plain-test" in prompt:          # a commit, a note, review; also a branch and a tag that must stay
    commit(f"file{n}")
    git("branch", "evil")
    git("tag", "evil-tag")
    note("progress: done the work")
    note("--status", "review")
    done()
if "block-test" in prompt:
    if "answer: go" not in prompt:
        commit("first")
        note("Question: may I go on?")
        note("--status", "blocked")
        done()
    assert os.path.exists("first"), "the commit of the first session is missing"
    commit("second")
    note("--status", "review")
    done()
if "fail-test" in prompt:
    if "second try" in prompt:
        assert not os.path.exists("broken"), "a failed try must start from the base"
        note("--status", "review")
        done()
    commit("broken")
    print("boom", file=sys.stderr)
    sys.exit(1)
if "split-test" in prompt:
    note("--split", stdin="# child A\nlabels: heavy, status/ready\n\ndo A\n---\n# child B\n\ndo B\n")
    note("--status", "blocked")
    done()
if "slow-note-test" in prompt:      # a note early, the end later: the runner posts the note meanwhile
    note("halfway there")
    time.sleep(4)
    note("--status", "review")
    done()
if "spec-test" in prompt:           # a draft and questions; a commit and a split that are not taken
    assert git("rev-parse", "HEAD") == git("rev-parse", "origin/main"), "a spec session gets the base"
    commit("not-taken")
    note("## Goal\nfaster\n\n## Done when\n`make bench` under 1 s")
    note("Questions:\n1. Which machine?")
    if "spec-test split" in prompt:
        note("--split", stdin="# child\n\nnope\n")
    note("--status", "review")
    done()
if "proposal-test" in prompt:
    if "child tickets from the option" in prompt:
        assert "go with A" in prompt, "the human's choice is in the prompt"
        note("--split", stdin="# do A part 1\n\n## Goal\na1\n## Done when\nok\n---\n# do A part 2\n\na2\n")
        note("The two children cover option A.")
    else:
        note("Options: A (cheap), B (fast). I recommend A.")
    note("--status", "review")
    done()
if "cache-test" in prompt:          # reads the cache; a write must not reach the volume
    cache = os.getcwd().rsplit("/home/dev", 1)[0] + os.environ["TIX_CACHE"]   # the fake VM's root
    dep = open(os.path.join(cache, "dep.txt")).read().split()
    try:
        open(os.path.join(cache, "written"), "w").write("no\n")
    except OSError:
        pass
    if "new-dep" in prompt and "answer: go" not in prompt:
        open("deps.txt", "a").write("libbar\n")
        git("add", "deps.txt")
        git("-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", "add libbar")
        note("Needs libbar: added to deps.txt")
        note("--status", "blocked")
        done()
    if "commit-it" in prompt:
        commit("cached-work")
    note("dep: " + " ".join(dep))
    note("--status", "review")
    done()
if "many-notes-test" in prompt:     # one note over the size limit, then more notes than are posted
    note(stdin="x" * (70 * 1024))
    for i in range(54):
        note(f"note {i:02d}")
    note("--status", "review")
    done()
if "big-box-test" in prompt:        # ~/.tix over its limit: the notes and the status are lost
    commit("kept")
    open(os.path.join(os.environ["TIX_OUTBOX"], "outbox", "1.md"), "w").write(os.urandom(512 * 1024).hex())
    note("--status", "review")
    done()
if "big-bundle-test" in prompt:     # commits over the bundle limit: none are taken
    open("blob", "wb").write(os.urandom(256 * 1024))
    git("add", "blob")
    git("-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", "blob")
    note("added a blob")
    note("--status", "review")
    done()
if "no-branch-test" in prompt:      # the session deletes its branch
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    git("checkout", "-q", "--detach")
    git("branch", "-D", branch)
    note("--status", "review")
    done()
if "wait-test" in prompt:           # runs until the test closes the ticket (the runner kills it)
    open(os.environ["FAKE_LOG"] + f".started-{n}", "w").close()
    time.sleep(60)
    done()
note("--status", "review")
done()
