# Tickets on the host runner: one disposable VM per ticket

[日本語](tickets-host.ja.md)

With `claude_tickets_runner: host`, the ticket runner runs on the host instead of in work-vm.
For each ticket, it:

1. copies a template VM,
2. runs the Claude Code session in that VM,
3. takes the session's commits back as a git bundle,
4. deletes the VM.

The VMs hold no credential: no Forgejo token, no GitHub token and, by default, no Anthropic token.

Besides the disposable VMs, it adds an entry check, roles (implementation, draft, proposal),
machine checks, a review session, pull requests by AGit and the preparation of dependencies by a
script per repository, kept on the host. The runner in work-vm, described in
[tickets.md](tickets.md), stays the default (`claude_tickets_runner: work-vm`). This page is the
setup and the behaviour.

**Tried on a real host with small tickets only.** See [Verified and not yet verified](#verified-and-not-yet-verified).

## What the playbook installs

| What | Name and details |
| --- | --- |
| Restricted Incus project of the ticket VMs | `<project>-tix`: VMs only, on one bridge and one pool, at most `max_sessions + 1` instances |
| Restricted client certificate of the runner | Trusted for that project only |
| HTTPS address of Incus | `core.https_address` is set to `127.0.0.1:8443`, only when no address is set. The playbook then writes it to `<state dir>/tix-https-address`, and turning the host runner off unsets the address only while that file is there and the address is the same |
| Bridge and ACL of the VMs | `incusbr-sbx-run` (`10.10.160.1/24`), no NAT. The VMs reach only the proxy and the relay on the gateway |
| UFW rules (when the sandbox manages the host firewall) | Incoming on `incusbr-sbx-run`: the proxy and the relay on the gateway, DNS and DHCP |
| Second tinyproxy | `claude-sandbox-tinyproxy@<project>-tix`: its own allowlist, by default work-vm's (Forgejo is never in it, see below) |
| Anthropic relay | `claude-tix-relay-<project>`: adds the host's token to the requests of the VMs |
| Template VM | `tix-template`: Node.js, Claude Code, git and the extra packages; user `dev` (uid 1000) |
| Runner | `claude-tix-host-<project>`, run as the user `tix-<project>`. State and results are in `<state dir>/tix`, and every parent directory must let other users through |
| `ssh tixctl` (with `claude_tickets_tixctl: true`) | The user `claude-tixctl` of the dedicated sshd, whose key forces `/usr/local/sbin/claude-tixctl <project>`; it runs `tix_host.py ctl` as the runner user. See [The interactive session: `ssh tixctl`](#the-interactive-session-ssh-tixctl) |

The runner reads the projects from the bare copies of the mirror, so
`claude_tickets_mirror_enabled` is required. It writes the results to
`<state dir>/tix/results/<repo>.git`.

## Setting it up

1. Set the variables (in the inventory or the group vars):

   ```yaml
   claude_tickets_runner: host
   claude_tickets_host_humans: [alice]        # Forgejo accounts whose status/ready starts a session
   claude_tickets_mirror_enabled: true
   # claude_tickets_host_anthropic_auth: relay  # or env, see below
   ```

2. Make the Anthropic token (valid for one year) and put it on the host, readable by root only:

   ```bash
   claude setup-token        # on a machine with a browser; copy the token it prints
   sudo install -d -m 0755 /etc/claude-tix-host/<project>
   sudo install -m 0600 /dev/stdin /etc/claude-tix-host/<project>/anthropic-token   # paste, then Ctrl-D
   ```

3. Run the playbook. While the token is missing, the runner and the relay stay stopped, and the
   playbook says so. Run it again after step 2.

### `relay` or `env`

- **`relay`** (default): the VMs get `ANTHROPIC_BASE_URL=http://<gateway>:8889` and a dummy
  token. The relay replaces the dummy with the host's token (`Authorization: Bearer`, with the
  OAuth beta header). The token never enters a VM.
- **`env`**: the token goes into the VM as `CLAUDE_CODE_OAUTH_TOKEN` (in `~/.tix/env`, mode 0600),
  so a session can read it. Use it only if `claude -p` does not work through the relay with your
  subscription.

Anthropic does not document that a subscription token works through such a relay, so try the
relay first with one small ticket.

## A ticket's life

1. **Start.** A human listed in `claude_tickets_host_humans` sets `status/ready`. The runner reads
   from the issue's timeline who set it.
   - If someone else set it, the runner comments once and does not start. A human can set it
     again, or comment `/run`.
   - A bot that files reports in a repository of its own can start them there:
     `claude_tickets_host_ready_accounts: {reports: [report-bot]}`. Its `status/ready` counts in
     that repository only, and only on issues that it opened itself. Such a session gets the
     default model and size whatever the labels say, and the Checks of the issue do not run: only
     a human chooses a model, the heavy size or commands to run. Its comments are information,
     never instructions, and its `/run` does not count.
     To run such a ticket with its labels and Checks, a human sets `status/ready` on it again.
   - Tickets with `interactive`, and tickets without a status, are left alone.
   - The labels `model/opus`, `model/sonnet` and `model/haiku` pick the model of the sessions
     (default `claude_tickets_default_model`). The review uses `claude_tickets_host_review_model`,
     or the ticket's model when it is empty (the default).
2. **Entry check** (at every start). An implementation ticket needs the required fields of the
   issue template (`claude_tickets_host_required_fields`, by default Goal and Done when). A draft
   or a proposal needs a description. If something is missing, the runner sets `status/blocked`
   and names it. The check reads the description only: edit the ticket's first post (a comment
   does not count), then set `status/ready` again.
3. **VM.** The runner sets `status/running` and makes the branch `t/<n>` in the results
   repository, from the base branch of the mirror or from the earlier branch of a blocked ticket.
   It comments which commit it starts from. Then it copies the template to `tix-<repo>-<n>`, starts
   it, and pushes a bundle, the prompt and `tix-note` into it.
4. **Session.** The session works in `~/work` as `dev` and writes notes with `tix-note`. While it
   runs, the runner posts the notes to the ticket every minute. The session ends with
   `tix-note --status review|blocked`. Before it blocks, it writes a handoff note (what is done,
   what is left, the next step), because the next session starts in a new VM.
5. **Results.** The runner reads `~/.tix` (notes, status, split requests) and takes only
   `refs/heads/t/<n>` from a bundle of the new commits. It posts a summary with the commands to
   fetch the branch on the host:

   ```bash
   git -c safe.directory=<state dir>/tix/results/<repo>.git fetch <state dir>/tix/results/<repo>.git t/<n>
   git log --stat ..FETCH_HEAD
   git merge --ff-only FETCH_HEAD
   ```

6. **Checks.** If the session ended in `review` with new commits, the runner runs the commands of
   the ticket's Checks field in the same VM, as `dev` in `~/work`: one per line, at most 10, within
   `claude_tickets_host_checks_timeout` minutes. The output goes to the ticket. Then the runner
   deletes the VM.
7. **Review.** A review session runs in a new VM (`tix-<repo>-<n>-r`). It gets the ticket, the
   diff, the check results and the last note of each work session (as a claim to check, and as
   the note where the ticket asks for one), but not the other comments of the work. It ends with
   `tix-note --verdict ok|changes`, and its notes are posted as `Review 1: ...`.
   - On `changes`, one more implementation session addresses the findings
     (`claude_tickets_host_redo_max`, default 1), followed by the checks and a second review.
   - After that it is your turn, whatever the verdict.
   - All of this happens while the ticket is in `status/running`.
8. **Your turn.** The runner sets `status/review`, with a last comment that sums up the verdicts.
   With `claude_tickets_host_open_pr: true`, it also opens a pull request (see below).

### Pull requests

With `claude_tickets_host_open_pr: true` (off by default), the runner pushes the branch as the bot
to `refs/for/<base>/t-<n>` of Forgejo (AGit), which opens or updates a pull request. This gives
the bot's team "pull requests: write"; the bot still cannot push to a branch.

With `claude_tickets_forgejo_mode: external`, the playbook does not change the team or the token
of the bot. Run `tix.py setup` with `--pulls yes` (see "An existing Forgejo" in
[tickets.md](tickets.md)), and give the bot's token the scope `write:repository` as well, for the
push and the description of the pull request. Whether that scope is enough is not yet tried.

Read the pull request on Forgejo, but take the commits in on the host. The mirror overwrites the
base branch on Forgejo, so a merge made with the button on Forgejo would be undone.

### After the review

When the commits of a ticket in `status/review` reach the base branch (you take them in on the
host, and the mirror sends them), the runner closes the ticket and its pull request. If you take
them in another way (cherry-pick, squash), close the ticket yourself. The branches of a closed
ticket are deleted from the results repository after `claude_tickets_host_retention_days` (30).

### Failures and restarts

- `failed` is a status of its own: an error, a timeout, or a session that exited with an error.
- A failed ticket set to `status/ready` again starts anew from the base, with only the ticket and
  the humans' comments. The branch of the failed try stays as `t/<n>-failed-<time>`.
- Closing a running ticket stops its VM.
- After a restart of the runner, the tickets that were running are marked `failed` and their VMs
  are deleted.

### Starting from another ticket's branch: `tix-base`

To build on the work of ticket #5 before it is in the base branch, write this line in the
description of the new ticket:

```text
tix-base: t/5
```

- The runner makes `t/<n>` from the tip of `t/5` in the results repository, when it makes the
  branch: at the first start, or at a new start after `failed`. A ticket that continues its branch
  keeps the start it had.
- The ticket's own commits count from that tip. The review, the summary and the check for new
  commits leave out the commits of #5.
- The ticket waits, still `status/ready`, until #5 is in `status/review` or closed. So you may set
  both ready at once. The runner says once in a comment that it waits.
- The line must name a `t/<number>` of another ticket of the same repository, and the runner must
  have that branch once #5 is done. Otherwise the ticket is not started and goes to `blocked`, with
  the reason.
- The report asks you to take #5 in first. If #5 changes later, the new ticket does not follow:
  merge or rebase it yourself.
- With `claude_tickets_host_open_pr`, no pull request is opened while #5 is not in the base branch
  (it would show the changes of #5 too).
- Drafts and proposals (`kind/spec`, `kind/proposal`) ignore the line: they read the base branch.

### Issue template and roles

The runner reads the fields of a ticket in either of these forms:

- headings: `## Goal`, or `### Goal` as a Forgejo issue form writes it,
- lines: `Goal: ...`.

HTML comments (the hints of a template) and the `_No response_` of an empty form field count as
empty. Each field has names in English and Japanese:

| Field | Names | Required (default) |
|---|---|---|
| `goal` | Goal, 目的 | yes |
| `done` | Done when, 完了条件 | yes |
| `scope` | Out of scope, 範囲外, May change / must not change, 変えてよい範囲 | no |
| `checks` | Checks, 確認コマンド | no |
| `depends` | Depends on, 依存 | no |
| `access` | External access, 外部アクセス | no |

- Add names with `claude_tickets_host_field_names`, e.g. `{done: ["Acceptance"]}`.
- `claude_tickets_host_required_fields: []` turns the check of the fields off.
- The playbook installs no template. Examples of Forgejo issue forms (a ticket, a draft and a
  proposal, in `ja/` and `en/`) are in [examples/issue_template/](examples/issue_template/). Copy
  them to `.forgejo/issue_template/` of a project repository.

The label `kind/*` picks the role. Every role runs in the same kind of disposable VM. The roles
differ in what the session gets and what the runner takes back:

| Role | Label | The session gets | The runner takes | Then |
|---|---|---|---|---|
| implementation | none | the ticket, the humans' comments, the branch | commits, notes, split requests | `review` |
| draft | `kind/spec` | the rough memo, the code of the base | notes (a description and up to 5 questions) | `review`: edit the description, remove `kind/spec`, set `ready` |
| proposal | `kind/proposal` | the question, the code of the base | notes (options, a recommendation, reasons) | `review`: pick an option in a comment, set `ready` |
| proposal, 2nd round | `kind/proposal` | the same, with your choice | child tickets (drafts, without a status) | the proposal is closed |

A draft or proposal session cannot hand back code: the runner takes no commit from it.

### Dependencies: a preparation script on the host

The VMs reach only the allowlist of the proxy, so what a build needs is fetched before the session
and handed in read-only.

The allowlist of the VMs is the list of work-vm by default. Change it with these variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `claude_tickets_host_allowed_domains` | `claude_incus_sandbox_allowed_domains` | the whole list of the VMs (regexes) |
| `claude_tickets_host_allowed_domains_exclude` | `[]` | patterns of that list (the same text) left out for the VMs |
| `claude_tickets_host_connect_ports` | `claude_incus_sandbox_connect_ports` | CONNECT ports (HTTPS, SSH) of the VMs |

The VMs must not reach the Forgejo. If a pattern of their list matches the host of
`claude_tickets_forgejo_url`, the playbook stops. This happens when work-vm needs that machine for
something else (e.g. SSH to it): leave the pattern out for the VMs, and its SSH port too:

```yaml
claude_tickets_host_allowed_domains_exclude: ['^192\.168\.1\.10$']
claude_tickets_host_connect_ports: [443]
```

You decide what to fetch, per repository, with a script kept on the host that writes into
`$TIX_CACHE` (`/cache`). The script is not in the repository, so nothing goes into an upstream
project (oe-core, the kernel), and a session cannot change what is prepared. A repository without
a script starts with no preparation and no `/cache`.

```yaml
claude_tickets_host_prepare:
  my-yocto: "{{ lookup('ansible.builtin.file', 'prepare/my-yocto.sh') }}"
  my-app: |
    # tix-key: requirements.txt
    pip download -r requirements.txt -d "$TIX_CACHE/pip"
```

1. **Cache name.** Before the session's VM, the runner names a cache volume after the script and
   the tree of the base branch, as it is when the run starts. Lines `# tix-key: <path> ...` in the
   script name the paths to key on instead (e.g. `requirements.txt`, `go.sum`, the kas files), so
   a change elsewhere reuses the cache. Only the base branch, which you merge into, is prepared,
   never a session's commit (also when a blocked ticket goes on).
2. **Reuse or prepare.** If a ready volume of that name exists, the runner reuses it. Otherwise it:
   - makes the volume as a copy of the newest cache of the repository, so that the script only
     adds what is new (a line `# tix-fresh` starts from an empty volume instead),
   - copies the template to `tix-<repo>-<n>-p` with the code of the base, and attaches the volume
     writable at `/cache`,
   - runs the script (by its `#!` line, or with bash) as `dev` in `~/work`, with the proxy and
     without any Anthropic setting, within `claude_tickets_host_prepare_timeout` minutes,
   - deletes that VM.
3. **Session.** The session's VM (and its checks) gets the volume read-only at `/cache`, and the
   prompt says so; so does the VM of the review. Writes there do not reach the volume.
4. **Failure.** A failed or timed-out preparation sets the ticket `failed`, with the end of its
   output, and the volume is deleted. Fix the script (or the files it reads on the base branch),
   run the playbook, and set `ready` again.
5. **Missing dependency.** If the session needs a dependency that is not there, it writes what and
   why in a note and blocks. You add it to the script (or to the files it reads, on the base
   branch). An unattended session never widens what is prepared or the network.

The hourly cleanup deletes the cache volumes of a repository, except the newest
`claude_tickets_host_cache_keep` (2) and those in use.

The preparation has no network of its own: it goes through the same proxy and allowlist as the
sessions. Add to the allowlist what the script fetches from (for kas, the git hosts of the
layers; for Yocto, the official source mirror). The log of the first preparation shows what is
missing.

Examples of scripts:

| Kind | Script | In the session |
|---|---|---|
| Yocto (kas) | `DL_DIR=$TIX_CACHE/downloads kas shell <kas.yml> -c "bitbake --runall=fetch <image>"` | `PREMIRRORS` to `file:///cache/downloads`, `SSTATE_MIRRORS` to `file:///cache/sstate`; `DL_DIR` local |
| Python | `pip download -r requirements.txt -d "$TIX_CACHE/pip"` | `pip install --no-index --find-links /cache/pip -r requirements.txt` |
| Go | `GOMODCACHE="$TIX_CACHE/go" go mod download` | `GOPROXY=file:///cache/go/cache/download GOFLAGS=-mod=mod` |
| Rust | `cargo vendor "$TIX_CACHE/vendor"` | `.cargo/config.toml` with the vendored source |

### Moving from the runner in work-vm

The open tickets keep their labels when you switch. `tix_host.py migrate` shows what it would
change, and `--apply` changes it:

- `status/proposed` → no status (a draft)
- `status/done` → closed
- `status/in-progress` → `status/failed` (its session ran in work-vm and is gone)

```bash
sudo systemd-run --pipe --wait -p User=tix-<project> \
  -p LoadCredential=bot-token:/etc/claude-tix-host/<project>/bot-token \
  -E TIX_HOST_CONFIG=/etc/claude-tix-host/<project>/config.toml \
  /usr/bin/python3 -I /usr/local/lib/claude-tix-host/tix_host.py migrate   # add --apply to change them
```

The token stays readable by root only: `systemd-run` hands it over as the runner's unit does.
Use the names of your setup (`claude_tickets_host_user`, `claude_tickets_host_config_dir`).

## The interactive session: `ssh tixctl`

With `claude_tickets_tixctl: true`, the Claude Code session in work-vm handles tickets through the
host. work-vm has no token and no way to Forgejo: `ssh tixctl` runs `tix_host.py ctl` on the host as
the runner user, with the token of the bot as a systemd credential, so Forgejo shows the bot as the
writer. The managed settings allow `ssh tixctl` and ask the user before `ssh tixctl close`.

| Operation | What it does |
| --- | --- |
| `create <repo> [--label L ...] < text` | A draft (no status). The first line of the text is the title, the rest the body. `L`: `kind/spec`, `kind/proposal`, `interactive`, `heavy`, `model/<m>` |
| `list <repo> [--status S]` | The open tickets: number, status (`draft` for none), labels, title |
| `read <repo> <n>` | The body and the comments, each with its writer (human, bot or other) |
| `take <repo> <n>` | Adds `interactive`, removes the status and comments. Refused for `ready` and `running` |
| `fetch <repo> <n> > file` | The branch `t/<n>` of the results repository, as a git bundle |
| `comment <repo> <n> < text` | A comment |
| `close <repo> <n> [< text]` | Comments (the text, or a line of its own) and closes. Refused for `running` |

- No operation sets `status/ready`: only the humans of `claude_tickets_host_humans` (and the accounts of
  `claude_tickets_host_ready_accounts`, in their repository) start a ticket. The text the bot
  writes this way ends with a mark.
- The arguments are plain words (letters, digits, `. _ / = -`); the text goes on stdin (at most 64
  KiB, the title at most 200 characters).
- Commits made in work-vm do not go back to the runner: a ticket taken over ends with `close`. To
  give it back to the runner, a human removes `interactive` and sets `status/ready`; its session goes
  on from `t/<n>`, without the commits made in work-vm.

## The board

With `claude_tickets_board_repo`, the runner keeps one issue in that repository whose body lists the
open tickets of all projects: by status, the tickets with `interactive` apart, the drafts last. It
rewrites the body after a pass that changed it. It goes on with the open board issue that the bot
wrote before (also the one of the runner in work-vm), and makes a new one when that is closed or
deleted.

## VM size and storage pool

The ticket VMs come in two sizes. A ticket with the label `heavy` (set by a human) gets the heavy
size, the others the normal size. All the VMs of one ticket (its preparation, sessions, checks and
reviews) get the same size.

| | CPUs | Memory | Root disk | Variables `claude_tickets_host_…` |
|---|---|---|---|---|
| normal | 2 | 4GiB | 50GiB | `vm_cpu`, `vm_memory`, `vm_disk_size` |
| heavy | 8 | 16GiB | 150GiB | `heavy_vm_cpu`, `heavy_vm_memory`, `heavy_vm_disk_size` |

**Why these disks.** 50GiB is enough to build a Linux kernel: the kernel's own guide counts about
12 GB for the sources and the build, with a wide margin, and a full git clone of it is about
4.4 GB. 150GiB is for Yocto: the Yocto Project asks for 140 GB free to build `core-image-sato`.

**What the host needs.** A ticket runs one VM at a time: the preparation's VM and the session's VM
are deleted before the next one starts. By default up to 3 tickets run at a time
(`claude_tickets_host_max_sessions`), at most 1 of them heavy (`claude_tickets_max_heavy`). So the
ticket VMs use at most 8 + 2 × 2 = 12 CPUs and 16 + 4 × 2 = 24GiB of memory, on top of work-vm and
the rest of the host.

**How a VM gets its size.**

- The template has the normal size. A new normal disk size rebuilds the template on the next run
  of the playbook.
- A heavy VM gets its CPUs, memory and root disk when it is copied from the template, and the
  runner grows its root file system after it starts. So the heavy disk must not be smaller than
  the normal one.

**Where builds go.** Inside the VM the root disk is an ext4 file system. Build directories, e.g.
bitbake `TMPDIR`, go under `~/work` on it, never in `/cache` (the cache volume, read-only in the
session). The prompt says so. On a thin pool (ZFS, LVM thin, btrfs), the disk takes only the space
written, and copying the template is quick.

**ZFS.** On a ZFS pool, the host needs OpenZFS 2.2.2 or later, which fixes a data corruption bug
of earlier releases. wic can fail to make ext2-family images when `TMPDIR` is directly on ZFS. On
the VM's ext4 it does not: one more reason to keep `TMPDIR` in `~/work`.

## Verified and not yet verified

**Tested without Incus** (`make test-tix`): the runner against fakes of Forgejo, Incus and Claude
(`tests/tix/test_host_runner.py`), including the size limits of the notes, `~/.tix` and the bundle of commits read from a VM, and an
unexpected error during a session, and the relay against a local HTTPS stand-in
(`tests/tix/test_relay.py`). `make lint` renders the role's templates with its checks
(`tests/check_tickets_templates.py`) and loads the generated `config.toml` with the runner.

**Tested in the integration test without any token** (`make integration IT_TICKETS_HOST=1`
in its build VM, `tests/check_tickets_host.sh`): the restricted project and certificate, the
bridge and its ACL, the template VM, and a VM made from it and driven with the certificate of the
runner. The UFW rules are checked only where UFW is active, which it is not in the build VM.

**Run on a real host** (Forgejo `external`, December 2026), with small implementation tickets,
the review on and pull requests off:

- The restricted project and certificate, the bridge and its ACL, building the template VM, and
  `incus exec` and `file push` into a VM copied from it. The VM was ready 25 seconds after the
  start.
- The relay with a real subscription token: the session and the review ran, the commits came
  back on `t/<n>`, the review said ok, and the ticket went to `status/review`.
- The entry check: a description without the required fields was stopped, and it started after
  the description was edited.
- The board, and `ssh tixctl` from work-vm (`list`, `read`, `create`, `close`).
- `tix-base`: a ticket started on the branch of a ticket in review, and a ticket set ready with
  its parent waited until the parent was in review. Both summaries and reviews showed the
  ticket's own commit only.
- The Checks field: the commands ran in the session's VM and their results came in the ticket.
- A preparation script (a `git clone` from GitHub through the second tinyproxy): the cache
  volume was made and filled in the restricted project, and two tickets at a time got it
  read-only at `/cache` (a write failed with "Read-only file system").
- A review that asked for changes, one more session and a second review.

**Not yet run on a real host:**

- The UFW rules, and giving a copy the heavy size and growing its root file system.
- A session that fetches through the second tinyproxy (the preparation did).
- Whether the bot may open a pull request by AGit, and how Forgejo answers the push.
- How Forgejo shows the example issue forms.
- A cache volume made as a copy of an older one.
- What real sessions and reviews cost.

**An order to try it on a real host**, one step at a time:

1. One implementation ticket of a repository without a preparation script, with
   `claude_tickets_host_open_pr: false`. Check that the VM comes up, the session runs, the
   commits come back on `t/<n>`, and the VM is gone. (Done, with the review on.)
2. The same with a Checks field. (Done.)
3. `claude_tickets_host_open_pr: true`: does the bot open the pull request?
4. A small preparation script (e.g. `pip download`), then a ticket that uses `/cache`. (Done.)
5. A `kind/spec` and a `kind/proposal` ticket, with the example issue forms.

## Not done yet

These wait for a decision or for use, and are not in the runner:

- Handing a ticket back from the interactive session to the runner with the commits made in work-vm
  (`ssh tixctl` has no way into the results repository).
- Tickets over several repositories (`kind: repo`), Forgejo Actions instead of polling, limits
  and logs in the relay.
- A status of its own for a decision on a proposal (it uses `status/review`).

## Turning it off

Set `claude_tickets_runner: work-vm` (or turn the tickets off) and run the playbook. It finds the
unit of the host runner and removes it, as the teardown of the environment does. Both:

- stop the runner, the relay and the second tinyproxy,
- delete the Incus project of the VMs, the bridge, the ACL and its UFW rules,
- unset the HTTPS address of Incus if the playbook set it,
- keep the results, the state and the tokens.

---

The specification, for changing the playbook: [../spec/tickets.md](../spec/tickets.md#7-the-runner-on-the-host-claude_tickets_runner-host).
