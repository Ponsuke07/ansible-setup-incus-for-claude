# Tickets: work handed out as Forgejo issues (optional)

[日本語](tickets.ja.md)

With the role `claude_tickets`, you can hand out work to Claude Code as issues ("tickets") on a
Forgejo server. The ticket runner (tix) in work-vm watches the issues and starts a Claude Code
session for each ticket you set to `status/ready`. The session works on a branch `t/<n>` in a
worktree next to the project (`/workspace/<project>-t<n>`) and reports on the ticket. You review
and merge on the host, just as you do with work from an interactive session.

It is off by default (`claude_tickets_forgejo_mode: none`), and the playbook then builds the
sandbox without it. What turning it on changes in the sandbox is summed up in the
[README](../../README.md#tickets-optional). This page covers the setup.

The playbook builds the Forgejo server for the tickets, either in an Incus container of the
environment with `claude_tickets_forgejo_mode: host` (the simplest; see "Forgejo in a container"),
or on a server of your own over SSH with `server` (see "Forgejo on a server"). Alternatively,
`external` uses a Forgejo you already run (see "An existing Forgejo").

## What the playbook installs

In work-vm (installed before the `clean-baseline` snapshot is taken, so a restore keeps them):

| What | Where |
| --- | --- |
| The runner (`tix.py`, `tix-op`, `tix-note`), owned by root, read-only | `/opt/claude-tix/tix/` |
| Its settings, generated from the variables | `/etc/claude-tix/config.toml` |
| The token of the bot (dev, `0600`) | `/etc/claude-tix/bot-token` |
| The user service of dev (starts when dev logs in; there is no linger) | `/etc/systemd/user/claude-tix.service` |
| State (session IDs, pids, the board issue) | `/build/claude-tix/state` (`~dev/.local/state/claude-tix` without the build data disk) |
| Requests of `tix-op` | `/run/user/<uid of dev>/claude-tix/ops` |

It also adds the following to the settings of Claude Code and the proxy:

- managed settings: deny reading the token and modifying the runner; allow writing to the
  `tix-op` request directory.
- managed CLAUDE.md: a section "Tickets on Forgejo" (how to use `tix-op` and `tix-note`, that
  only the runner talks to Forgejo, that issues and comments written by accounts other than the bot are your
  instructions).
- the allowlist of tinyproxy (`server`, `external`): the host of `claude_tickets_forgejo_url`. With `https` on a port other
  than 443, that port is added to the CONNECT ports.

With `claude_tickets_forgejo_mode: none` (the default) none of this is installed, and a runner the
playbook installed before is stopped and removed (the state directory stays).

## Variables

Set them in `group_vars/all.yml` (or in the `envs/` file of the environment). The defaults and
their descriptions are in `roles/claude_tickets/defaults/main.yml`.

```yaml
claude_tickets_forgejo_mode: host                  # or server; external: see "An existing Forgejo"
claude_tickets_forgejo_version: "12.0.0"
claude_tickets_forgejo_sha256: "<sha256 of forgejo-12.0.0-linux-amd64>"
claude_tickets_projects:
  - name: my-project               # the Forgejo repository
    path: /workspace/my-project    # a git repository in work-vm
    base: main                     # branch the ticket branches start from
  - name: my-manifest              # a repo-tool workspace: tickets go to the manifest repository
    kind: repo
    path: /workspace/my-workspace
claude_tickets_commit_author: "Your Name <you@example.com>"
claude_tickets_language: English   # of the notes on the tickets
claude_tickets_board_repo: my-project   # an issue there lists all open tickets (empty: none)
```

| Variable | Default | Description |
| --- | --- | --- |
| `claude_tickets_forgejo_mode` | `none` | `none`, `external`, `host` or `server` |
| `claude_tickets_runner` | `work-vm` | Where the ticket runner runs: `work-vm`, or `host` (one disposable VM per ticket; see [tickets-host.md](tickets-host.md)) |
| `claude_tickets_forgejo_url` | `""` | `server` and `external`: URL as work-vm reaches it (scheme, host, port) |
| `claude_tickets_org` / `claude_tickets_bot` | `claude` / `claude-bot` | Organization and bot user |
| `claude_tickets_bot_token_file` | `""` | `external` only: file on the host with the token of the bot (`host` and `server` make it) |
| `claude_tickets_projects` | `[]` | Projects: `name`, `path` (under `/workspace`), `base` or `kind: repo` |
| `claude_tickets_default_model` / `claude_tickets_model_names` | `sonnet` / `{}` | Model of the sessions (labels `model/opus`, `model/sonnet`, `model/haiku` override it); names for `{model_name}` |
| `claude_tickets_commit_author` / `claude_tickets_commit_trailer` | `""` / `Co-Authored-By: {model_name} <noreply@anthropic.com>` | Author and trailer (last line) of the commits made by the sessions |
| `claude_tickets_language` | `English` | Language of the notes |
| `claude_tickets_board_repo` | `""` | Repository of the board issue |
| `claude_tickets_poll_seconds` / `_max_sessions` / `_max_heavy` | `60` / `4` / `1` | Polling interval, maximum concurrent sessions, and how many of them may be `heavy`. The host runner has its own maximum (`claude_tickets_host_max_sessions`) and uses the same `_max_heavy` |
| `claude_tickets_state_dir` | `/build/claude-tix/state` | State of the runner (outside `/workspace`) |

The variables of the Forgejo itself are in the sections of each mode below.

## Forgejo in a container (`claude_tickets_forgejo_mode: host`)

With `host`, the playbook builds a [Forgejo](https://forgejo.org/) for the tickets in an Incus container (Debian 12) in the environment's Incus project:

- **Network**: its own bridge `incusbr-sbx-tix` (`claude_tickets_forgejo_bridge` / `_cidr` / `_ip`) and the Network ACL `<claude_incus_sandbox_acl_name>-tix`: ingress only from work-vm on tcp 3000, no egress. work-vm reaches it through the host (the work ACL and the host firewall get one rule for it); it does not go through tinyproxy, so no domain is added to the allowlist. The runner's URL is `claude_tickets_forgejo_host_url` (`http://<ip>:3000`); `claude_tickets_forgejo_url` and `claude_tickets_bot_token_file` are not used.
- **Access for people** (browser, the mirror `claude_tickets_mirror_url`): an Incus proxy device on `claude_tickets_forgejo_listen_address`:`_listen_port` of the host (default `127.0.0.1:3000`, reachable from the host only; set the IP of the host to open it to the LAN).
- **Forgejo**: the single binary and a systemd service, SQLite, registration off, offline mode, no SSH (git over HTTP). The playbook host downloads the binary from `codeberg.org` (work-vm needs no access to it): set `claude_tickets_forgejo_version` (e.g. `12.0.0`) and `claude_tickets_forgejo_sha256` (of `forgejo-<version>-linux-amd64`; there are no defaults). If the host cannot reach codeberg.org, put the file on the host and set `claude_tickets_forgejo_binary_src`. The playbook installs `git` in the container once, through a temporary proxy device to the host's tinyproxy (whose allowlist must include `debian.org`).
- **Data**: the storage volume `forgejo-data` (`/var/lib/forgejo`); it survives rebuilding the container. Backup: `incus --project claude-sandbox exec forgejo -- runuser -u git -- /usr/local/bin/forgejo --config /etc/forgejo/app.ini dump -f /var/lib/forgejo/forgejo-dump.zip` (not automated).
- **Initial setup** (idempotent): the administrator `claude_tickets_forgejo_admin` (password in `<state dir>/forgejo/admin-password`, `0600`, root; no administrator token is ever created), the organization `claude_tickets_org`, the labels (including `interactive`), the team `claude` (code read, issues write), the bot `claude_tickets_bot` and its token, which goes to `/etc/claude-tix/bot-token` in work-vm (owner `dev`, `0600`; before the clean-baseline snapshot, so a restore keeps it). The token is recreated only if the one in work-vm stops working.
- **User accounts** for people are not created by the playbook: log in as the administrator and create yours, then list it in `claude_tickets_forgejo_owners` and run the playbook again to make it an owner of the organization.
- **Teardown** deletes the container, the bridge and the ACL, but keeps the data volume (marked `user.claude-incus-sandbox.keep=true`; so the Incus project is kept as well) and `<state dir>/forgejo` (administrator password, secrets) and `<state dir>/forgejo-bin` (binary). Delete them by hand to start over: `incus --project claude-sandbox storage volume delete default custom/forgejo-data`.

## Forgejo on a server (`claude_tickets_forgejo_mode: server`)

With `server`, the playbook installs Forgejo over SSH on your own server (Debian or Ubuntu): the
single host in the inventory group `claude_tickets_forgejo`. The playbook still runs on the host of
the environment; it reaches the server by delegation, so `site.yml` needs no change. Copy
[`inventory.forgejo-server.example.yml`](../../inventory.forgejo-server.example.yml), set the
server, and pass both inventories:

```bash
ansible-playbook -i inventory.yml -i my-forgejo-server.yml site.yml -K
```

```yaml
claude_tickets_forgejo_mode: server
claude_tickets_forgejo_url: "http://forgejo.example.lan:3000"   # used by work-vm, people and the playbook
claude_tickets_forgejo_version: "12.0.0"
claude_tickets_forgejo_sha256: "<sha256 of forgejo-12.0.0-linux-amd64>"
```

- **The server**: python3, SSH from the host, and a user that may use `sudo` (set
  `ansible_become_password` in the inventory, or use the `-K` password if it is the same). The
  playbook installs `git` with apt, and creates the user `git`, `/var/lib/forgejo` (the data: SQLite,
  repositories), `/etc/forgejo/app.ini` (`root:git`, `0640`; Forgejo does not write it) and the
  systemd service `forgejo`. Forgejo listens on `claude_tickets_forgejo_server_http_addr`
  (default `0.0.0.0`) and `claude_tickets_forgejo_port` (3000).
- **Firewall**: left to the administrator of the server. Open tcp `claude_tickets_forgejo_port`
  to the host of the environment (tinyproxy of work-vm, the API calls of the playbook, the mirror)
  and to the people who use the web UI. Nothing else is needed (no SSH server in Forgejo: git
  over HTTP).
- **work-vm** reaches it through tinyproxy: the host of the URL is added to the allowlist (and,
  with `https` on a port other than 443, the port is added to the CONNECT ports). With an upstream proxy
  (`claude_incus_sandbox_upstream_proxy`), tinyproxy connects to that host directly, since the
  host can reach the server directly.
- **The binary and the secrets** stay on the host, as in `host` mode: the host downloads the binary
  (`<state dir>/forgejo-bin`; `claude_tickets_forgejo_binary_src` as above) and copies it to the
  server; the secrets of `app.ini` and the password of the administrator are in
  `<state dir>/forgejo` (root, `0600`). The initial setup and the token of the bot are the same as
  with `host` (the API calls go from the host to `claude_tickets_forgejo_url`, without a proxy).
- **Backup**: on the server, `sudo -u git /usr/local/bin/forgejo --config /etc/forgejo/app.ini dump`
  (not automated).
- **Teardown** does not touch the server: its data and service stay. Stop it there by hand
  (`systemctl disable --now forgejo`) if you no longer need it.

## Using it

- Write a ticket on Forgejo and set `status/ready`. The runner starts a session within
  `claude_tickets_poll_seconds`. The session answers on the ticket and sets `status/review` (done),
  `status/blocked` (it asks you something; answer with a comment and set `status/ready` again)
  or `status/failed`.
- A ticket with the label `interactive` is not started by the runner. Ticket sessions run in the
  sandbox in auto mode and cannot use `/build`, Incus, `ssh testctl` / test-vm or real hardware;
  when a session finds that it needs them, it sets `interactive` and `status/blocked` and writes
  what is left. Take such a ticket over in an interactive session ("take over ticket 12 of
  my-project"): Claude uses `/opt/claude-tix/tix/tix-op` to read it, comment and set its status.
  `tix-op` is for the interactive session only: ticket sessions do not have it on their `PATH`,
  and the runner refuses requests from processes of its own sessions.
- Logs of the runner, in work-vm: `journalctl --user -u claude-tix`.
- After changing the variables, run the playbook: it restarts the runner if dev is logged in.
  A restart does not stop the running sessions; the runner picks them up again.

## Mirror to Forgejo

The sessions work on clones of the repositories on Forgejo (work-vm has no push rights), so the
repositories of the host must be pushed to Forgejo. The role `claude_tickets_mirror` mirrors them
(branches and tags; branches deleted on the host are deleted there too). It is off by default.

```yaml
claude_tickets_mirror_enabled: true
claude_tickets_mirror_forgejo_user: "alice"   # the human account that owns the token
# claude_tickets_mirror_url: default claude_tickets_forgejo_url (as the host reaches it)
# claude_tickets_mirror_repos:                # default: the git projects of claude_tickets_projects,
#   - {name: my-project, path: /srv/claude-workspace/my-project}   # with the path on the host
```

- It installs `/usr/local/lib/claude-incus-sandbox/mirror-to-forgejo.sh`, a generated
  `mirror.conf` in `<state dir>/forgejo-mirror/` (owned by root: the script sources it), and the
  system units `claude-forgejo-mirror-<Incus project>.service` and `.timer` (every 5 minutes,
  `claude_tickets_mirror_interval`).
- The service runs as the owner of the host workspace (`claude_tickets_mirror_user` overrides
  it): this way git does not stop with "dubious ownership", the service runs without a login session
  (no linger needed), and only that user can read the token.
- The service gets `no_proxy` from `claude_tickets_mirror_no_proxy`: by default the `no_proxy` of
  the shell that runs the playbook, plus the host of the Forgejo the playbook builds (`host`,
  `server`), so that a proxy of the environment or of `~/.curlrc` is not used for it. With
  `external`, the host of your Forgejo is not added: if a proxy must not be used for it, add it to
  `claude_tickets_mirror_no_proxy` yourself.
- The script ignores `~/.gitconfig` and `/etc/gitconfig`, so a `url.*.pushInsteadOf` there cannot
  redirect the push. work-vm can change the repositories in `/workspace`, so the script does not
  push from them: it fetches them into a bare copy in `<state dir>/forgejo-mirror/cache/` and
  pushes from there, without hooks; so the hooks and the `.git/config` of the repositories cannot run
  anything on the host.
- Projects of kind `repo` (repo-tool workspaces) are not mirrored: mirror their repositories
  where they live (see below).
- The playbook does not create the token. Create it in Forgejo as that account (Settings,
  Applications; repository read and write, and organization read and write for
  `claude_tickets_mirror_auto_create`) and put it in `<state dir>/forgejo-mirror/token` (0600, owned
  by the mirror user). Without the file, the playbook prints these steps and leaves the timer off;
  run it again after creating the token.
- Check with `sudo -u <user> /usr/local/lib/claude-incus-sandbox/mirror-to-forgejo.sh -n -c <state dir>/forgejo-mirror/mirror.conf`
  (`-n`: push nothing) and `journalctl -u claude-forgejo-mirror-<Incus project>`.
- When you set it back to `false`, or on teardown, the playbook stops the timer and removes the units and
  `mirror.conf` (the token stays).

Mirroring from another machine (for example a server with bare repositories; not managed by
the playbook): copy `roles/claude_tickets_mirror/files/mirror-to-forgejo.sh` and
`mirror.conf.example` there, then

1. `mkdir -p ~/.config/forgejo-mirror`, copy the example to `mirror.conf` and edit it (URL, org,
   user, `REPOS`; for bare repositories a glob over `*.git`, as in the example). Put the token in
   `~/.config/forgejo-mirror/token` (`chmod 600`).
2. Try `mirror-to-forgejo.sh -n`, then without `-n`.
3. Run it every 5 minutes with a systemd user timer (`loginctl enable-linger <user>` if nobody is
   logged in) or with cron: `*/5 * * * * /path/to/mirror-to-forgejo.sh`.
4. Mirror each repository from one place only.

## An existing Forgejo (`claude_tickets_forgejo_mode: external`, optional)

If you already run a Forgejo, the tickets can use it instead of one built by the playbook. The
playbook then only adds its host to the allowlist of tinyproxy and installs the runner (and the
mirror, if enabled); the organization, the bot, its token and the labels are yours to prepare.

```yaml
claude_tickets_forgejo_mode: external
claude_tickets_forgejo_url: "http://forgejo.lan:3000"
claude_tickets_bot_token_file: "/home/me/.config/claude-tix/bot-token"   # on the host
```

The URL must be reachable through the host's tinyproxy: the playbook adds the Forgejo server's name to the allowlist, but the
host machine itself must be able to connect to it (for a LAN address, also check the firewall).

Prepare the Forgejo once:

1. Create an organization (default `claude`) and one repository per project, with the same name
   as in `claude_tickets_projects`. Fill the repositories from the host (for example a mirror push
   of the project); the bot cannot push, and work-vm has no push rights either.
2. Create the bot user (default `claude-bot`) and a token of the bot with the scopes
   `read:user`, `read:organization`, `write:issue` and `read:repository`. Put the token in a file on
   the host that the user who runs the playbook can read, e.g. `~/.config/claude-tix/bot-token`
   (`chmod 600`).
3. Create the labels and the team of the bot with `tix.py setup`, run **on the host** from this
   repository with a token of an owner of the organization (scopes `write:organization` and
   `read:user`). This token is not needed in work-vm: do not put it there, and delete it afterwards:

   ```bash
   cat > /tmp/tix-setup.toml <<'EOF'
   [forgejo]
   url = "http://forgejo.lan:3000"
   org = "claude"
   EOF
   python3 roles/claude_tickets/files/tix/tix.py -c /tmp/tix-setup.toml setup \
     --admin-token-file ~/.config/claude-tix/admin-token --bot claude-bot
   ```

   It is idempotent. Run it again when a new version adds a label (e.g. `interactive`); until
   then, the runner still works but warns that the label is missing. With the runner on the host
   and `claude_tickets_host_open_pr: true`, add `--pulls yes`: the bot's team may then write pull
   requests ([tickets-host.md](tickets-host.md#pull-requests)). Without it, setup takes that
   permission away again.

## Moving from claude-tickets

If you ran the runner from a checkout of claude-tickets (`vm/install-runner.sh`, the user unit
`tix-runner.service`):

1. Set the variables from its `config.toml` (`[projects.*]` become `claude_tickets_projects`,
   `git_author` becomes `claude_tickets_commit_author`, `token_file` becomes
   `claude_tickets_bot_token_file`; copy the token to the host).
2. In work-vm, wait until no session runs (`journalctl --user -u tix-runner` shows as many
   `end` as `start` lines), then `systemctl --user disable --now tix-runner.service` and remove
   `~/.config/systemd/user/tix-runner.service`. The playbook stops while that file exists, so that
   two runners do not start each ticket twice.
3. Remove what was added to the templates by hand for the old runner (the tickets section of
   CLAUDE.md, the deny rule for its token, the Forgejo host in `claude_incus_sandbox_allowed_domains`):
   the role adds them now.
4. Copy the state of the old runner, in work-vm as dev, before the playbook starts the new one:
   `mkdir -p /build/claude-tix/state && cp -a /workspace/claude-tickets/state/. /build/claude-tix/state/`
   (or to `claude_tickets_state_dir`). It has the same format: blocked tickets resume their session
   with its transcript, and the runner keeps updating the same board issue. Without the copy, blocked tickets
   start new sessions (the notes on the tickets stay); the board issue is found again by its title.
5. Run the playbook. Then check `journalctl --user -u claude-tix` in work-vm, and use
   `/opt/claude-tix/tix/tix-op` (not the one in the claude-tickets checkout, which writes to the old
   request directory) from a new Claude Code session.
6. Run `tix.py setup` once more (see above) to create the label `interactive`.
7. If you mirror the host repositories with `host/mirror-to-forgejo.sh` of claude-tickets, stop its timer
   (or cron entry) when you enable `claude_tickets_mirror_enabled`, so that each repository is pushed by only one mirror.

The steps above keep the Forgejo you have, with `claude_tickets_forgejo_mode: external`; that is
the simplest way. To let the playbook run Forgejo instead (`host` or `server`):

- The playbook builds a new, empty Forgejo: it does not import the issues, comments and labels
  of the old one. Close or finish the open tickets on the old Forgejo first, or copy the ones
  still open by hand to the new one, and point the mirror at the new URL. The playbook then
  creates the bot token: leave `claude_tickets_bot_token_file` unset (step 1 copies it only for
  `external`).
- Copying the data with `forgejo dump` into the new Forgejo is not supported by the playbook: the
  dump also holds the administrator and the bot, whose passwords and token the playbook keeps in
  `<state dir>/forgejo` and work-vm, so they would no longer match.
- Machines other than the host that mirrored or cloned from the old Forgejo need the new URL
  (`host`: only the host and work-vm reach it; `server`: `claude_tickets_forgejo_url`).
- The state copy of step 4 refers to issue numbers of the old Forgejo: skip it, and start
  without state, when you move to a new Forgejo.

The claude-tickets repository is not needed afterwards: its runner, `tix-op` and mirror script are
in this playbook (roles `claude_tickets` and `claude_tickets_mirror`), and it is no longer maintained.

---

The specification, for changing the playbook: [../spec/tickets.md](../spec/tickets.md).
