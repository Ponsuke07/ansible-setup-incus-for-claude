# Tutorial: handing out work as tickets on Forgejo

The tickets are optional and off by default. Read [tutorial.md](tutorial.md) first: this
tutorial assumes a working environment and uses the same conventions (**You ask Claude**,
**Claude does**, **Your part**).

[日本語](tutorial-tickets.ja.md)

Instead of typing each task into Claude Code, you can write it as an issue ("ticket") on a
Forgejo server: a runner in work-vm starts a Claude Code session for each ticket you set to
`status/ready`, and the session reports on the ticket. You review and merge on the host, as
with work from the interactive session. This tutorial starts with the simplest setup: Forgejo in an Incus
container of the environment (`claude_tickets_forgejo_mode: host`). The other modes and all the
variables are in [tickets.md](../reference/tickets.md).

The steps are the same on an Ubuntu 26.04 host.

## 1. Build Forgejo

**Your part**: pick a Forgejo release on <https://codeberg.org/forgejo/forgejo/releases> and note
its version and the sha256 of `forgejo-<version>-linux-amd64` (the `.sha256` file next to it).
Then, in `group_vars/all.yml`:

```yaml
claude_tickets_forgejo_mode: host
claude_tickets_forgejo_version: "12.0.0"
claude_tickets_forgejo_sha256: "<the sha256>"
claude_tickets_projects:
  - name: myproject                # the repository on Forgejo
    path: /workspace/myproject     # the git repository in work-vm
    base: main                     # ticket branches start from it
claude_tickets_commit_author: "Your Name <you@example.com>"

# the mirror: pushes the host repositories to Forgejo with your account (section 2)
claude_tickets_mirror_enabled: true
claude_tickets_mirror_url: "http://127.0.0.1:3000"
claude_tickets_mirror_forgejo_user: "yourname"
```

and run the playbook:

```bash
ansible-playbook -i inventory.yml site.yml -K
```

The playbook downloads the binary on the host, creates the container `forgejo`, the administrator, the
organization `claude`, the labels, the bot `claude-bot` and its token, and installs the runner in
work-vm. The mirror's timer stays off for now because there is no token yet; the playbook prints a
message about it.

## 2. Your account and the mirror

**Your part**, on the host:

1. Open <http://127.0.0.1:3000> and log in as `forgejo-admin`, with the password in
   `sudo cat /var/lib/claude-incus-sandbox/claude-sandbox/forgejo/admin-password`.
2. Create your own account `yourname` (Site administration, User accounts), log out and log in
   as yourself.
3. Add `claude_tickets_forgejo_owners: ["yourname"]` to `group_vars/all.yml`: the playbook makes
   you an owner of the organization `claude`.
4. Create a token for your account (Settings, Applications; repository and organization: read and
   write) and put it where the playbook said:

   ```bash
   sudo install -m 0600 -o "$USER" /dev/stdin /var/lib/claude-incus-sandbox/claude-sandbox/forgejo-mirror/token
   # paste the token, then Ctrl-D
   ```

5. Run the playbook again. The timer pushes `myproject` to `claude/myproject` within 5 minutes
   (creating the repository if it does not exist). Check with `journalctl -u claude-forgejo-mirror-claude-sandbox`.

## 3. The first ticket

**Your part**: in Forgejo, open `claude/myproject`, create an issue, and set the label
`status/ready` on it. Write it as you would for a colleague: the goal, how to check that it is done, what
must not change. An example of an issue template is in the
[README](../../README.md#tickets-optional).

**Claude does**: within a minute, the runner sets `status/in-progress`, creates the branch `t/1`
in the worktree `/workspace/myproject-t1` and starts a session (in auto mode, in the sandbox).
The session commits there, writes a summary on the ticket, and sets `status/review`. If it needs
an answer, it asks on the ticket and sets `status/blocked`: answer with a comment and set
`status/ready` again; the same session goes on.

**Your part**: review and merge on the host, as with any other branch from Claude:

```bash
cd <your workspace>/myproject      # claude_incus_sandbox_project_src/myproject
git log --oneline main..t/1
git diff main...t/1
git merge t/1
```

Then close the ticket. Once it is closed and `t/1` is merged into `main`, the runner removes the
worktree `/workspace/myproject-t1`. Otherwise it keeps the worktree and says so on the ticket.

## 4. Tickets that need the interactive session

Ticket sessions cannot use `/build`, Incus, `ssh testctl` / test-vm or real hardware (nobody
watches them, so they get no such rights). A session that needs them sets the label
`interactive` and `status/blocked` and writes what is left. You can also set `interactive`
yourself on a ticket that should not run unattended.

**You ask Claude** (in the interactive session):

> Take over ticket 1 of myproject.

**Claude does**: reads the ticket with `tix-op`, works on the branch `t/1`, comments on the ticket
and sets its status. It creates tickets as `status/proposed`; only you set `status/ready`.

<details>
<summary>Commands Claude runs</summary>

```bash
/opt/claude-tix/tix/tix-op read myproject 1
/opt/claude-tix/tix/tix-op status myproject 1 in-progress
cd /workspace/myproject-t1 && git log --oneline main..t/1
# ... the work ...
/opt/claude-tix/tix/tix-op comment myproject 1 < summary.md
/opt/claude-tix/tix/tix-op status myproject 1 review
```

</details>

- If you set `claude_tickets_board_repo`, an issue in that repository (the board) lists the open
  tickets by status.
- The runner's log, in work-vm: `journalctl --user -u claude-tix`.
