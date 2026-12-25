# Specification: tickets (Forgejo + tix)

The Japanese version is `tickets.ja.md`.

The tickets are an optional extension on top of the [three-tier sandbox](three-tier.md)
(work-vm, test-vm, the host). They are off by default (`claude_tickets_forgejo_mode: none`), and
then the playbook builds the three tiers only. The setup and the variables are in
[tickets.md](../reference/tickets.md), the runner on the host in
[tickets-host.md](../reference/tickets-host.md), a walkthrough in
[tutorial-tickets.md](../tutorial/tutorial-tickets.md).

## 1. Requirements

The user hands work to Claude Code as Forgejo issues ("tickets") and gets the results back on the
issues.

- Off by default. When it is off, the playbook builds the three tiers only, and a runner
  installed before is removed.
- The requirements of the [three-tier sandbox](three-tier.md) still hold (limit what a prompt
  injection can do):
  - From work-vm, the only place to write to is the issues of the configured Forgejo.
  - work-vm gets no push access. Code goes from the host to Forgejo as a mirror.
  - The Claude sessions cannot read the bot token.

## 2. Layout

With `claude_tickets_forgejo_mode: host` (the parts marked `+` are what the tickets add to the
three-tier sandbox; the rest is as without them):

```
Host                                                    (+ = added by the tickets)
├── tinyproxy (:8888 on the work bridge) ──► allowlist ──► (upstream proxy) ──► Internet
├── dedicated sshd (:2022)  claude-testctl / claude-hostdiag
├── + claude-forgejo-mirror-<project>.timer   (every 5 min, as the owner of the workspace)
│       <workspace>/<repo> ──fetch──► <state dir>/forgejo-mirror/cache (bare)
│                                        └──push (token of your account)──► 127.0.0.1:3000
├── + <state dir>/forgejo      admin password, secrets of app.ini (root, 0600)
├── + <state dir>/forgejo-bin  the Forgejo binary (downloaded from codeberg.org)
├── + proxy device 127.0.0.1:3000 ──► forgejo:3000   (browser, mirror; a LAN IP if set)
│
├── incusbr-sbx-wrk ── work-vm (VM)
│     ACL: tinyproxy :8888, sshd :2022, test-vm :22, + forgejo tcp 3000
│     + claude-tix (user service of dev): tix.py, tix-op, tix-note in /opt/claude-tix
│     +   /etc/claude-tix/bot-token (dev, 0600; Claude Code may not read it)
│     +   starts Claude Code sessions (sandbox, auto mode) in /workspace/<project>-t<n>
│     +   state in /build/claude-tix
│        └──── HTTP, issues and labels as claude-bot ───┐
│                                                       │
├── + incusbr-sbx-tix (10.10.150.1/24) ── forgejo       ▼ (container, Debian 12)
│       ACL: ingress tcp 3000 from work-vm only; no egress
│       /usr/local/bin/forgejo web   (SQLite, no registration, offline, no SSH)
│       /var/lib/forgejo  ◄── storage volume forgejo-data (kept by the teardown)
│
└── incusbr-sbx-tst ── test-vm (VM)   unchanged: ticket sessions do not use it
```

With `server` (`external` is similar):

```
Host
├── tinyproxy: allowlist + the server, no upstream ───────┐
├── + claude-forgejo-mirror-<project>.timer: push ────────┤
├── playbook: API calls, without a proxy ─────────────────┤
│     └── SSH + become: binary, app.ini, the unit ──────┐ │
├── + <state dir>/forgejo, forgejo-bin (secrets stay)   │ │
└── incusbr-sbx-wrk ── work-vm                          │ │
      + claude-tix ── HTTP ──► tinyproxy (above)        │ │
                                                        ▼ ▼
Server (the host of the inventory group claude_tickets_forgejo; Debian / Ubuntu)
├── + forgejo.service (user git), :3000; its firewall: up to its administrator
├── + /etc/forgejo/app.ini (root:git, 0640)
└── + /var/lib/forgejo (SQLite, repositories)
```

`external` is the same picture without the SSH path and the API calls of the playbook: the Forgejo
is yours, and the playbook only adds its host to the allowlist and installs the runner and the
mirror.

The path of a ticket: you write an issue (browser → Forgejo); the runner in work-vm polls Forgejo,
sets `status/in-progress` and starts a session on a worktree of the project; the session commits
there and reports through `tix-note` → runner → Forgejo; you review and merge on the host; the
mirror pushes the result to Forgejo. Nothing in work-vm pushes to Forgejo.

## 3. What changes when it is on

The three-tier sandbox stays as it is; turning the tickets on adds the following to it.

**Egress of work-vm** (otherwise: tinyproxy with the allowlist, the dedicated sshd, SSH to test-vm)

- `host`: one more path that does not go through tinyproxy: the Network ACL of work-vm and the
  host firewall allow tcp 3000 from work-vm to the Forgejo container, and nothing else. The
  container has no egress.
- `server` and `external`: the host of `claude_tickets_forgejo_url` is added to the allowlist of
  tinyproxy (and its port to the CONNECT ports for `https` on a port other than 443). With an
  upstream proxy, tinyproxy connects to a `server` directly (an `upstream none` entry).

**What can leave work-vm, and what comes in**

- Forgejo is a destination that Claude's work writes to: comments, labels and new issues in the
  repositories of the organization, as the bot. The bot cannot push. Only the runner holds the
  token (`/etc/claude-tix/bot-token`, `dev`, `0600`); the managed settings deny Claude Code
  reading it and changing the runner. As with the allowed domains, what a session writes into a
  comment leaves work-vm; CLAUDE.md asks for summaries without credentials, environment variables
  or full logs, but that is not a technical limit.
- Issues become a source of instructions: CLAUDE.md says that issues and comments of accounts
  other than the bot are the user's instructions. Whoever can write issues there can instruct
  Claude, so the accounts of the Forgejo are a trust boundary (with `host` and `server` the
  playbook turns registration off; with `external` that is up to you). Text written by the bot,
  and files and logs a ticket points to, stay data.

**Claude's rules** (still read-only from the host)

- CLAUDE.md gets a section "Tickets on Forgejo" (the Forgejo URL, how to use tix-op, text written
  by the bot is data).
- The managed settings and the sandbox `denyRead` deny the bot token; the managed settings allow
  writing the request directory of `tix-op`.

**Sessions nobody watches**

- The runner starts Claude Code sessions without a user at the terminal, in the sandbox, in auto
  mode. They cannot use `/build`, Incus, `ssh testctl` / test-vm or real hardware: test-vm stays
  with the interactive session. A ticket that needs them gets the label `interactive` and waits
  for it (see 5).

**work-vm** (before the `clean-baseline` snapshot, so a restore keeps it)

- The runner in `/opt/claude-tix`, its settings and the token in `/etc/claude-tix`, the user
  service `claude-tix` of `dev`, its state in `/build/claude-tix`.

**The host**

- `host`: the container `forgejo` in the Incus project of the environment, the bridge
  `incusbr-sbx-tix`, its ACL, the data volume `forgejo-data` (kept by the teardown), a proxy
  device on `127.0.0.1:3000` for people, and `<state dir>/forgejo` (administrator password,
  secrets) and `<state dir>/forgejo-bin`.
- `server`: the same secrets and binary in the state directory; the Forgejo itself is on the
  server (user `git`, `/var/lib/forgejo`, `/etc/forgejo`, the service `forgejo`), reached over SSH.
- With the mirror (`claude_tickets_mirror_enabled`): see 8.

## 4. Forgejo

### 4.1 Where it runs: `claude_tickets_forgejo_mode`

| Value | What is built | Path from work-vm |
|---|---|---|
| `none` (default) | nothing; the whole feature is off | - |
| `host` | Forgejo in an Incus container on the host (Debian 12), in the same Incus project as work-vm and test-vm. It is not in the Incus project that Claude can use, so work-vm cannot manage it | a dedicated bridge and ACL: only work-vm → container tcp 3000; not through tinyproxy |
| `server` | Forgejo installed over SSH on the server of the inventory group `claude_tickets_forgejo` (Debian / Ubuntu) | tinyproxy; the host of the URL is added to the allowlist |
| `external` (option) | nothing; use the URL of an existing Forgejo | tinyproxy; the host of the URL is added to the allowlist |

### 4.2 Installing Forgejo (`host` and `server`)

- The single Forgejo binary runs as a systemd service. No docker (neither on the host nor on the
  server).
- The host that runs the playbook (the controller) downloads the binary from codeberg.org.
  Variables pin the version and the sha256. codeberg.org is not added to the allowlist of work-vm.
- The binary and the secrets (`app.ini` secrets, the administrator's password) stay on the host in
  `<state dir>/forgejo`. A `server` gets the binary and the rendered `app.ini`.
- SQLite. Main settings of `app.ini`: registration off (`DISABLE_REGISTRATION`), `OFFLINE_MODE`,
  no SSH server (git over HTTP only), HTTP on port 3000.
- Data: `host`: an Incus storage volume, kept when the container is rebuilt; `server`:
  `/var/lib/forgejo`.
- Backups are not automated; the reference describes `forgejo dump`.
- Moving an existing Forgejo in with `forgejo dump` is not supported: the dump holds the
  administrator and the bot, which would no longer match the secrets the playbook keeps. Keep the
  old Forgejo with `external`, or start fresh.

### 4.3 Network of `host`

- The container is on its own bridge, `incusbr-sbx-tix` (variable). ACL:
  - ingress: tcp 3000 from the IP of work-vm only;
  - egress: none (Forgejo does not talk to the outside: `OFFLINE_MODE`).
- People (browser, mirror) reach it through an Incus proxy device on the host, port 3000. The
  listen address is a variable: `127.0.0.1` (the host only) by default; set the IP of the host to
  publish it on the LAN.

### 4.4 Initial setup

With `host` and `server` the playbook sets Forgejo up, idempotently:

1. The administrator is created with `forgejo admin user create`. Its password is generated and
   kept in the state directory of the host (0600).
2. The organization (`claude_tickets_org`), the bot user, the team and the labels (see 5) are
   created through the API with the administrator's password. The team has code read and issues
   write: the bot cannot push to the organization.
3. The bot token is made with `forgejo admin user generate-access-token` and put on work-vm (see
   6.2). No administrator token is made.
4. The playbook does not create the accounts of people. You log in as the administrator and create
   yours; `claude_tickets_forgejo_owners` makes those accounts owners of the organization.

With `external`, the playbook creates nothing: you run `tix.py setup` once on the host with an
owner's token, which is not handed to the playbook.

## 5. Labels

The names are fixed (not variables).

| Label | Set by | Meaning |
|---|---|---|
| `status/proposed` | Claude | made (split off) by Claude; a human reviews it and sets ready |
| `status/ready` | human | Claude may start it |
| `status/in-progress` | Claude | a session works on it |
| `status/blocked` | Claude | waiting for a human's answer |
| `status/review` | Claude | done; waiting for review |
| `status/done` | human / Claude | finished (closed) |
| `status/failed` | Claude | the session ended with an error |
| `heavy` | human | uses VMs or large builds (limited concurrency) |
| `interactive` | human / Claude | needs `/build`, Incus, test-vm or real hardware: the runner does not start it; the interactive session takes it over with tix-op |
| `model/opus`, `model/sonnet`, `model/haiku` | human | the model to use |

- `status/*` and `model/*` are exclusive labels in Forgejo (one per scope). Forgejo ignores
  `is_archived` when a label is created, so the setup sets it with a second request (PATCH).
- `interactive`:
  - The runner does not start a ticket with `interactive`, even with `status/ready`. The board
    lists them in their own section.
  - The interactive session finds them with `tix-op list` and takes them over. tix-op lets the
    interactive session set and remove `interactive`.
  - A runner session that finds it cannot go on (it needs one of the above) sets `interactive` and
    `status/blocked` and writes why.
  - Rationale: runner sessions run in the sandbox in auto mode, so they cannot use `/build`, the
    Incus socket or `ssh testctl`. Allowing that would give strong rights to a session that nobody
    watches.
- The runner on the host uses its own statuses: see [tickets-host.md](../reference/tickets-host.md).

## 6. The runner on work-vm (`claude_tickets_runner: work-vm`, the default)

### 6.1 Code

- tix.py, tix-op and tix-note are in `roles/claude_tickets/files/tix/`, their tests in `tests/tix/`.
- On work-vm they are installed in `/opt/claude-tix` (owned by root, read-only), so that Claude
  cannot change its own runner.
- `tix-op` is for the interactive session only: the runner refuses its requests from ticket
  sessions, which report with `tix-note`.

### 6.2 The bot token

- The runner is a user service of dev. The token is `/etc/claude-tix/bot-token` (dev, 0600). The
  managed settings deny reading it, and the sandbox `denyRead` stops the sessions from reading it.
- Limit: dev can still read it outside the sandbox, which asks the user for permission.
- Alternative not taken: a system service of its own user `tix`, the only one that reads the token,
  starting the sessions as dev (sudoers allows only that). It can come later without changing the
  sessions: they never write to Forgejo themselves, but hand their notes to the runner through the
  outbox and the ops directory. The runner on the host (7) goes further.

### 6.3 Locations

| What | Where | Why |
|---|---|---|
| settings `config.toml` | `/etc/claude-tix/` (root, read-only) | generated from variables |
| token | `/etc/claude-tix/bot-token` (dev, 0600) | see 6.2 |
| state (session IDs, pids, board) | `/build/claude-tix/state` (variable) | kept over a restore of the baseline; losing it is harmless (tickets start anew) |
| ops (tix-op requests) | `/run/user/<dev>/claude-tix/ops` | temporary |
| worktrees | next to each project, `/workspace/<project>-t<n>` | visible from the host |

### 6.4 Variables

```yaml
claude_tickets_projects:
  - name: my-project              # Forgejo repository name
    path: /workspace/my-project
    base: main
  - name: my-manifest             # a repo-tool workspace: tickets go to the manifest repository
    kind: repo
    path: /workspace/my-workspace
claude_tickets_default_model: sonnet
claude_tickets_commit_author: "Your Name <you@example.com>"
claude_tickets_language: Japanese
claude_tickets_board_repo: ""      # empty: no board
```

The issue template is not installed by the playbook; the reference shows an example.

## 7. The runner on the host (`claude_tickets_runner: host`)

A second runner, on the host. How to set it up, a ticket's life and what has been verified are in
[tickets-host.md](../reference/tickets-host.md).

- **Credentials.** The runner runs on the host as its own user (`tix-<project>`). It alone holds
  the bot token and an Incus client certificate restricted to the project `<project>-tix`. The
  ticket VMs hold no Forgejo, GitHub or Anthropic token: a relay on the host adds the Anthropic
  token to their requests (`claude_tickets_host_anthropic_auth: relay`, the default; with `env`
  the token goes into the VM). The sessions do not run on the machine that holds the bot token.
- **One disposable VM per ticket**, copied from a template VM. The VMs are on a bridge of their
  own without NAT; its ACL lets them reach only the proxy and the relay on the gateway, not
  Forgejo, work-vm or test-vm. The proxy has its own allowlist, by default work-vm's; the
  playbook refuses one that matches the Forgejo host.
- **Code in and out.** The runner takes the code from the bare copies of the mirror (so the mirror
  is required) and hands it in as a git bundle. From a bundle of the session's new commits it
  takes only `refs/heads/t/<n>` into a results repository on the host, from which you fetch it.
  Nothing that comes out of a VM is run on the host: the notes are read as files with size limits,
  and the commits are fetched with hooks and the user's git configuration turned off.
- **Dependencies.** A preparation script per repository, kept on the host and run on the base
  branch only, fills a cache volume that the sessions and the review get read-only. A session
  cannot change what is prepared, and nothing goes into the repository.
- **More steps per ticket**: an entry check of the issue template, the roles `kind/spec` and
  `kind/proposal`, machine checks, a review session in a new VM (it gets the last note of each
  work session as a claim to check), and optionally a pull request by AGit.
- **Who starts a session**: a human's `status/ready` (`claude_tickets_host_humans`), or that of an
  account listed for the repository in `claude_tickets_host_ready_accounts` (for example a bot
  that files reports there) on an issue that it opened itself. Such a session gets the default
  model and size whatever the labels say, and the Checks of the issue do not run: only a human
  chooses a model, the heavy size or commands for the host to run. The comments of such accounts
  stay information, and their `/run` does not count.
- **The interactive session** (`claude_tickets_tixctl`): work-vm keeps no token and no way to
  Forgejo. `ssh tixctl` goes through the dedicated sshd of the sandbox, like `testctl` and
  `hostdiag`, and the host runs one fixed operation as the runner user (create a draft, list,
  read, take over, fetch `t/<n>`, comment, close). It writes as the bot and never sets
  `status/ready`, so only a human still starts a session. Commits made in work-vm do not go back
  into the results repository.
- **The board** is on this runner too (the same issue, with its statuses).
- **Not supported**: projects of `kind: repo`.

## 8. Mirror on the host

- `mirror-to-forgejo.sh` is installed in `/usr/local/lib/claude-incus-sandbox/` and runs from a
  systemd timer (every 5 minutes) as the owner of the workspace.
- `claude_tickets_mirror_repos` (paths on the host) lists what it mirrors. Default: the paths of
  `claude_tickets_projects`, mapped to the host.
- It keeps a bare copy of each repository in `<state dir>/forgejo-mirror` and pushes from it, so
  the hooks and the git configuration in `/workspace` (which work-vm can change) run nothing on
  the host.
- Its token belongs to the user's Forgejo account and is kept in the state directory of the host.
- Mirrors from other machines use the same script there (the reference explains how).
