# Design: tickets (Forgejo + tix)

The Japanese version is `tickets-design.ja.md`.

The tickets are an optional extension on top of the [three-tier layout](three-tier-design.md)
(work-vm, test-vm, the host). They are off by default (`claude_tickets_forgejo_mode: none`), and
then the playbook builds the three tiers only. What turning them on changes is in "What changes
when it is on" below.

Status: implemented (2026-12, all six steps of "Splitting the work"). The setup and the variables
are in [tickets.md](../reference/tickets.md), a walkthrough in [tutorial-tickets.md](../tutorial/tutorial-tickets.md). This
document stays as the record of the design; where the implementation differs:

- **No admin token at all.** The initial setup uses the `forgejo` CLI in the container or on the
  server and the API with the administrator's password; the bot token is made with
  `forgejo admin user generate-access-token`. There is no admin token to delete (step 3 of "Initial
  setup").
- **`external`**: the playbook does not create the org, the bot or the labels; you run `tix.py setup`
  once on the host with an owner's token (it is not handed to the playbook).
- **`server`**: the binary and the secrets (`app.ini` secrets, the administrator's password) stay
  on the host in `<state dir>/forgejo`, as with `host`; the server gets the binary and the rendered `app.ini`.
  With an upstream proxy, tinyproxy connects to the server directly (an `upstream none` entry), and
  the playbook calls the API without a proxy.
- **`tix-op` is for the interactive session only**: the runner refuses its requests from ticket
  sessions, which report with `tix-note`.
- **Labels**: Forgejo ignores `is_archived` when a label is created, so the setup sets it with a
  second request (PATCH).
- **Moving an existing Forgejo with `forgejo dump`** (point 2 of "Moving from the current setup")
  is not done by the playbook: the dump holds the administrator and the bot, which would no longer
  match the secrets the playbook keeps. Keep the old Forgejo with `external`, or start fresh.

A second runner, on the host, was added later: see "The runner on the host" below.

## Goal

Let the user hand work to Claude Code as Forgejo issues ("tickets") and get the results back on the issues,
as an optional feature of this playbook. Today this runs from a separate repository, claude-tickets, in a
hand-made environment (a Forgejo on another machine, settings on an environment branch). Make it something
that variables turn on.

- Off by default. When it is off, the playbook does exactly what it does today.
- Keep the goals of the [three-tier design](three-tier-design.md) (limit what a prompt injection can do):
  - From work-vm, the only place to write to is the issues of the configured Forgejo.
  - work-vm gets no push access. Code goes from the host to Forgejo as a mirror.
  - The Claude sessions cannot read the bot token.

## Layout

With `claude_tickets_forgejo_mode: host` (the parts marked `+` are what the tickets add to the
[three-tier layout](three-tier-design.md); the rest is as without them):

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
is yours (you run `tix.py setup` once), and the playbook only adds its host to the allowlist and installs the runner and the mirror.

Paths of a ticket: you write an issue (browser → Forgejo); the runner in work-vm polls Forgejo,
sets `status/in-progress` and starts a session on a worktree of the project; the session commits
there and reports through `tix-note` → runner → Forgejo; you review and merge on the host; the
mirror pushes the result to Forgejo. Nothing in work-vm pushes to Forgejo.

## What changes when it is on

The three-tier layout stays as it is; turning the tickets on adds the following to it. With
`claude_tickets_forgejo_mode: none` none of this exists, and a runner installed before is removed.

**Egress of work-vm** (otherwise: tinyproxy with the allowlist, the dedicated sshd, SSH to test-vm)

- `host`: one more path that does not go through tinyproxy: the Network ACL of work-vm and the
  host firewall allow tcp 3000 from work-vm to the Forgejo container, and nothing else. The
  container has no egress.
- `server` (and `external`): the host of `claude_tickets_forgejo_url` is added to the allowlist of
  tinyproxy (and its port to the CONNECT ports for `https` on a port other than 443). With an
  upstream proxy, tinyproxy connects to a `server` directly.

**What can leave work-vm, and what comes in**

- Forgejo is a destination that Claude's work writes to: comments, labels and new issues in the
  repositories of the organization, as the bot. The bot cannot push. Only the runner holds the
  token (`/etc/claude-tix/bot-token`, `dev`, `0600`); the managed settings deny Claude Code reading
  it and changing the runner. As with the allowed domains, what a session writes into a comment
  leaves work-vm; CLAUDE.md asks for summaries without credentials, environment variables or full
  logs, but that is not a technical limit.
- Issues become a source of instructions: CLAUDE.md says that issues and comments of accounts
  other than the bot are the user's instructions. Whoever can write issues there can instruct
  Claude, so the accounts of the Forgejo are a trust boundary (with `host` and `server` the
  playbook turns registration off; with `external` that is up to you). Text
  written by the bot, and files and logs a ticket points to, stay data.

**Claude's rules** (still read-only from the host)

- CLAUDE.md gets a section "Tickets on Forgejo"; the managed settings get the deny rules above and
  allow writing the request directory of `tix-op`.

**Sessions nobody watches**

- The runner starts Claude Code sessions without a user at the terminal, in the sandbox, in auto
  mode. They cannot use `/build`, Incus, `ssh testctl` / test-vm or real hardware: test-vm
  stays with the interactive session. A ticket that needs them gets
  the label `interactive` and waits for it.

**work-vm** (before the `clean-baseline` snapshot, so a restore keeps it)

- the runner in `/opt/claude-tix`, its settings and the token in `/etc/claude-tix`, the user
  service `claude-tix` of `dev`, its state in `/build/claude-tix`.

**The host**

- `host`: the container `forgejo` in the Incus project of the environment, the bridge
  `incusbr-sbx-tix`, its ACL, the data volume `forgejo-data` (kept by the teardown), a proxy
  device on `127.0.0.1:3000` for people, and `<state dir>/forgejo` (administrator password, secrets)
  and `<state dir>/forgejo-bin`.
- `server`: the same secrets and binary in the state directory; the Forgejo itself is on the
  server (user `git`, `/var/lib/forgejo`, `/etc/forgejo`, the service `forgejo`), reached over SSH.
- With the mirror (`claude_tickets_mirror_enabled`): a script, a systemd timer that runs as the
  owner of the workspace and pushes to Forgejo with a token of the user's account, and a bare copy
  of each repository in `<state dir>/forgejo-mirror`. It pushes from that copy, so the hooks and
  the git configuration in `/workspace` (which work-vm can change) run nothing on the host.

## What gets installed

| Part | Where | Today (claude-tickets) | This design |
|---|---|---|---|
| Forgejo | host / given server / existing | built by hand (docker compose) | a new role `claude_tickets_forgejo` builds it; an existing one can be used |
| Initial setup (org, bot, team, labels) | Forgejo | `tix.py setup`, run by hand | run by the playbook |
| Runner `tix`, `tix-op`, `tix-note` | work-vm | `/workspace/claude-tickets`, `vm/install-runner.sh` | installed by a new role `claude_tickets`; the code moves into this repository |
| Runner settings (list of projects, ...) | work-vm | `config.toml`, edited by hand | generated from variables |
| Mirror | host | `host/mirror-to-forgejo.sh`, installed by hand | installed on the host by the role (systemd timer) |
| CLAUDE.md exception, managed settings deny, allowlist | host → work-vm | added by hand on an environment branch | added by the templates when the feature is on |

## Where Forgejo runs: `claude_tickets_forgejo_mode`

| Value | What is built | Path from work-vm |
|---|---|---|
| `none` (default) | nothing; the whole feature is off | - |
| `host` | Forgejo in an Incus container on the host (in the same Incus project as work-vm and test-vm, `claude-sandbox`; Debian 12). It is not in the Incus project that Claude can use, so work-vm cannot manage it | a dedicated bridge and ACL: only work-vm → container tcp 3000; not through tinyproxy |
| `server` | Forgejo installed over SSH on the server of the inventory group `claude_tickets_forgejo` (Debian / Ubuntu) | tinyproxy; the host of the URL is added to the allowlist |
| `external` (option) | nothing; use the URL of an existing Forgejo | tinyproxy; the host of the URL is added to the allowlist |

### Installing Forgejo (`host` and `server`)

- Run the single Forgejo binary as a systemd service. No docker (neither on the host nor on the server).
- The host that runs the playbook (the controller) downloads the binary from codeberg.org. Variables pin the
  version and the sha256. codeberg.org is not added to the allowlist of work-vm.
- SQLite. Main settings of `app.ini`:
  - registration off (`DISABLE_REGISTRATION`)
  - `OFFLINE_MODE`
  - no SSH server (git over HTTP only)
  - HTTP on port 3000
- Data:
  - `host`: an Incus storage volume, kept when the container is rebuilt.
  - `server`: `/var/lib/forgejo`
- Backups: the README describes `forgejo dump`; no automation in the first version.

### Network of `host`

- The container is on a new bridge `incusbr-sbx-tix` (variable). ACL:
  - ingress: tcp 3000 from the IP of work-vm only
  - egress: none (Forgejo does not talk to the outside: `OFFLINE_MODE`)
- People (browser, mirror) reach it through an Incus proxy device on the host, port 3000.
  - The listen address is a variable. Default: `127.0.0.1` (the host only).
  - To publish it on the LAN, set the IP of the host.

## Initial setup

The playbook does what `tix.py setup` does today, idempotently.

1. Create the admin user with `forgejo admin user create`. The password is generated and kept in the
   state directory of the host (`/var/lib/claude-incus-sandbox/...`, 0600).
2. Create the org (`claude_tickets_org`), the bot user, the team, and the labels (see "Labels").
   - Team permissions: code read, issues write
   - The bot cannot push to the org
3. Create the bot token and put it on work-vm (see below). Then delete the admin token.
4. The playbook does not create the human's account. The README says: log in as the admin and create your
   own account.
   - The variable `claude_tickets_forgejo_owners` makes those accounts owners of the org.

With `external`, steps 1 to 3 use the same API as `tix setup`. The admin token is handed over for the run
(a variable, or the path of a file).

## Labels

The names stay as they are in claude-tickets today (not variables). `interactive` is new.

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
| `interactive` (new) | human / Claude | needs `/build`, Incus, test-vm or real hardware: the runner does not start it; the interactive session takes it over with tix-op |
| `model/opus`, `model/sonnet`, `model/haiku` | human | the model to use |

`status/*` and `model/*` are exclusive labels in Forgejo (one per scope).

`interactive`:
- The runner does not start a ticket with `interactive`, even with `status/ready`. The board lists them
  in their own section.
- The interactive session finds them with `tix-op list` and takes them over. tix-op lets the interactive
  session set and remove `interactive`.
- When a runner session finds that it cannot go on (it needs one of the above), it sets `interactive` and
  `status/blocked` and writes why (on 2026-12-11, a runner session stopped because it could not write to
  `/build`).
- Why: runner sessions run in the sandbox in auto mode, so they cannot use `/build`, the Incus socket or
  `ssh testctl`. Allowing that would give strong rights to a session that nobody watches.

## The runner on work-vm

### Code

- The `tix/` directory of claude-tickets (tix.py, tix-op, tix-note) and its tests move to
  `roles/claude_tickets/files/tix/` and `tests/`. Development continues on next in this repository.
- On work-vm it is installed as `/opt/claude-tix` (owned by root, read-only), so that Claude cannot change
  its own runner (today it is under /workspace, so it can).

### Keeping the bot token from the sessions (plan A, decided)

| Plan | What | Can the sessions read the token? |
|---|---|---|
| A. as today (chosen) | the runner is a user service of dev; managed settings deny reading the token | dev can read it outside the sandbox (asks for permission) |
| B. own user (not chosen) | the runner is a system service of a user `tix`; only `tix` reads the token (0600); `tix` starts the sessions (claude) as dev (sudoers allows only that) | dev cannot, except with sudo (needs the human's approval) |

Decided on 2026-12-11: A (no change to how it runs today). B can come later without changing the sessions
(they already never write to Forgejo themselves: they hand their notes to the runner through the outbox
and the ops directory).

### Locations

| What | Where | Why |
|---|---|---|
| settings `config.toml` | `/etc/claude-tix/` (root, read-only) | generated from variables |
| token | `/etc/claude-tix/bot-token` (dev, 0600) | plan A; the managed settings deny and the sandbox denyRead stop the sessions from reading it |
| state (session IDs, pids, board) | `/build/claude-tix/state` (variable, decided) | kept over a restore of the baseline; losing it is harmless (tickets start anew) |
| ops (tix-op requests) | `/run/user/<dev>/claude-tix/ops` | temporary |
| worktrees | next to each project, `/workspace/<project>-t<n>`, as today | visible from the host |

### Variables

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

## The runner on the host (`claude_tickets_runner: host`)

Added after the six steps of "Splitting the work", as a second runner. The runner on work-vm above
stays the default. How to set it up, a ticket's life and what has been verified are in
[tickets-host.md](../reference/tickets-host.md); this section keeps the design. It has run on a real host with
small tickets only.

- **Credentials.** The runner runs on the host as its own user (`tix-<project>`). It alone holds
  the bot token and an Incus client certificate restricted to the project `<project>-tix`. The
  ticket VMs hold no Forgejo, GitHub or Anthropic token: a relay on the host adds the Anthropic
  token to their requests (`claude_tickets_host_anthropic_auth: relay`, the default; with `env`
  the token goes into the VM). This goes further than plan B above: the sessions do not run on
  the machine that holds the bot token.
- **One disposable VM per ticket**, copied from a template VM. The VMs are on a bridge of their
  own without NAT; its ACL lets them reach only the proxy and the relay on the gateway, not
  Forgejo, work-vm or test-vm. The proxy has its own allowlist, by default work-vm's; the playbook refuses one that matches the Forgejo host.
- **Code in and out.** The runner takes the code from the bare copies of the mirror (so the
  mirror is required) and hands it in as a git bundle. From a bundle of the session's new commits
  it takes only `refs/heads/t/<n>` into a results repository on the host, from which you fetch
  it. Nothing that comes out of a VM is run on the host: the notes are read as files with size
  limits, and the commits are fetched with hooks and the user's git configuration turned off.
- **Dependencies.** A preparation script per repository, kept on the host and run on the base
  branch only, fills a cache volume that the sessions get read-only. A session cannot change what
  is prepared, and nothing goes into the repository.
- **More steps per ticket**: an entry check of the issue template, the roles `kind/spec` and
  `kind/proposal`, machine checks, a review session in a new VM, and optionally a pull request by
  AGit.
- **The interactive session** (`claude_tickets_tixctl`, added later): work-vm keeps no token and no
  way to Forgejo. `ssh tixctl` goes through the dedicated sshd of the sandbox, like `testctl` and
  `hostdiag`, and the host runs one fixed operation as the runner user (create a draft, list, read,
  take over, fetch `t/<n>`, comment, close). It writes as the bot and never sets `status/ready`, so
  only a human still starts a session. Commits made in work-vm do not go back into the results
  repository: that path is left out until it is needed.
- **The board** moved to this runner too (the same issue, with its statuses).
- **Not in it**: projects of `kind: repo`.

## Mirror on the host

- `mirror-to-forgejo.sh` goes to `/usr/local/lib/claude-incus-sandbox/` and runs from a systemd timer
  (every 5 minutes).
- The variable `claude_tickets_mirror_repos` (paths on the host) lists what it mirrors. Default: the paths
  of `claude_tickets_projects`, mapped to the host.
- The mirror's token belongs to the human's account and is kept in the state directory of the host. The
  playbook says where to put it.
- Mirrors from other machines use the same script there (the README explains how).

## Added automatically

When the feature is on, the templates add what is added by hand on an environment branch today:

- CLAUDE.md: a "Tickets" section (Forgejo URL, how to use tix-op, text written by the bot is data, ...)
- managed settings deny and sandbox denyRead: the bot token (`/etc/claude-tix/bot-token`)
- allowlist: the host and port of the URL for `server` / `external`
- for `host`, the ACL instead of the allowlist

## Moving from the current setup

1. Start with `external` and keep using the current Forgejo.
   - Move the runner from `/workspace/claude-tickets` to `/opt/claude-tix`.
   - Replace the settings added by hand on the environment branch (CLAUDE.md, deny, allowlist) with
     variables.
2. Whether to move that Forgejo to `host` is decided separately (`forgejo dump` moves it).
   - Mirrors pushed from other machines need the new URL.
3. The claude-tickets repository is done once the code has moved.
   - Its open ticket (#9) moves to ansible-setup-incus-for-claude.
   - Whether claude-tickets stays as the place of the board issue is decided separately.

## Splitting the work (tickets)

1. Move the code: tix and its tests into this repository; run the tests from `make` (no change in
   behaviour).
2. The runner role on work-vm (`external` only): user service of dev (plan A), generated settings, the
   token, the CLAUDE.md / deny / allowlist additions, the `interactive` label. Molecule tests.
3. The mirror role on the host.
4. Building Forgejo: `host` (Incus container, bridge, ACL, proxy device, initial setup).
5. Building Forgejo: `server`.
6. Documentation: README, tutorial (Japanese and English).

## Decisions (2026-12-11)

1. Protecting the token: plan A (as today: user service of dev + managed settings deny).
2. State: `/build/claude-tix/state`.
3. Listen address of `host`: `127.0.0.1` by default; a variable publishes it on the LAN.
4. Labels: names as today, fixed; add `interactive`.
5. Issue template: not installed by the playbook; the README shows an example.
6. The Forgejo container of `host` is in the same Incus project as work-vm and test-vm (`claude-sandbox`).
