# Changelog

Versions follow [Semantic Versioning](https://semver.org/) for `0.x`: the variables are the
interface of the playbook. A change of the name or default of a variable, or of the layout of the
environment, raises the minor version (`0.1.0` → `0.2.0`); a fix that changes no variable raises
the patch version. From `1.0.0` on, the variables will stay compatible.

## Upgrading

Each version entry states how to upgrade from the previous version:

- **In place**: check out the new version and run the playbook again
  (`ansible-playbook -i inventory.yml site.yml -K`). This is the normal case.
- **Manual steps**: do the listed steps, then run the playbook.
- **Teardown**: tear the environment down and build it again (this deletes `/build`; see
  "Warning: changes to the host" in the README). Needed only when a version says so.

Read the entries of all versions between yours and the new one. Before an upgrade, keep a copy of
the state directory (`/var/lib/claude-incus-sandbox/<Incus project>/`: Claude's login and memory
in `claude-home`, the secrets of Forgejo in `forgejo`).

## Releasing

1. Write the entry for the version below (what changed, and how to upgrade).
2. Test the upgrade from the latest tag, on every release of `IT_VM_RELEASES`, in work-vm:

   ```bash
   make -j2 integration-upgrade-vm                       # from the latest tag
   make -j2 integration-upgrade-vm IT_UPGRADE_FROM=v0.1.0 IT_UPGRADE_ARGS="IT_ENVS=2"
   ```

   It builds the environment with the old version in a build VM (a full integration test),
   then runs the integration test of the working tree on a copy of it: converge must apply the
   upgrade, the second run must change nothing, and the checks must pass. A version marked
   "Manual steps" or "Teardown" cannot be tested this way; test its steps by hand.
3. Run the full integration test as well (`make -j2 integration-vm`): the upgrade test does not
   test a fresh install.
4. Tag the commit that passed both, on the host: `git tag -a v0.x.y -m "..."`, and push it.

## Unreleased

Upgrade: **in place**.

- Added: a tutorial for the board lab, [docs/tutorial/tutorial-board-lab.md](docs/tutorial/tutorial-board-lab.md)
  ([日本語](docs/tutorial/tutorial-board-lab.ja.md)): a Raspberry Pi 4 with Raspberry Pi OS Lite, from
  the hardware and the first setup of the Pi to a boot log of a board, with the power switched
  through the host or through a PDU on the board-lab network. One chapter gathers the settings that
  keep the network isolated (Wi-Fi off, no gateway, SSH keys only, optionally no passwordless sudo,
  rules for the wiring), and Claude checks them on its first login.
- Fixed: the clock of work-vm follows the host's. NTP (UDP 123) does not get out of work-vm, so
  systemd-timesyncd never synchronized it and it drifted (8 seconds in 11 days). chrony now
  reads the host's clock through the KVM PTP clock (`ptp_kvm`, from `linux-modules-extra` of the
  running kernel; after a kernel update, run the playbook again).
  Where KVM does not offer that clock (the host's clock source is not the TSC, or work-vm is
  nested too deep, as in the integration test), or the package of the running kernel is no
  longer in the archive (work-vm not restarted after a kernel update), the playbook warns and
  leaves the clock alone.
- Fixed: the teardown deletes the marker of an outdated work-vm snapshot as well (left behind when
  `claude_incus_sandbox_work_snapshot` is `false`). The README lists what teardown keeps of the
  tickets (the Forgejo data volume and project, `forgejo`, `forgejo-mirror`).
- Added: `tests/check_teardown.sh`, checks of the host after a teardown.
- Added: `claude_tickets_host_ready_accounts` (default `{}`): accounts whose `status/ready`
  starts a session of the host runner in one repository only, on issues that they opened
  themselves, e.g. a bot that files reports there. Such a session gets the default model and
  size whatever the labels say, and the Checks of the issue do not run. Their comments stay
  information, and their `/run` does not count.
- Fixed: the review of the host runner gets the cache of the preparation script read-only at
  `/cache`, as the session does. It could not run the checks that read it.
- Fixed: `tix-note --help` shows the usage, and an unknown option is refused. Both were posted
  to the ticket as a note.
- Changed: the review of the host runner gets the last note of each work session, as a claim to
  check. A ticket whose Done when field asks for a note no longer gets "changes" because the
  review could not see it.
- Added: a board lab behind test-vm (all off by default; [docs/reference/board-lab.md](docs/reference/board-lab.md),
  specification in [docs/spec/board-lab.md](docs/spec/board-lab.md)):
  - `claude_incus_sandbox_test_links`: test-vm's wired links through USB-Ethernet adapters;
    testctl writes their netplan file after `start`, `reset` and `attach-usb`. The playbook
    stops when a link overlaps the work or the test bridge.
  - `attach: auto` in `claude_incus_sandbox_test_usb_devices`: `start` / `reset` attach the
    device (not when the host has more than one device with that ID).
  - `ssh testctl power <name> on|off|status`, `power <name> cycle [<seconds>]` (off, a pause of
    1 to 60 seconds, on) and `power-list`, through a script of the user on the host
    (`claude_incus_sandbox_test_power_command`, `claude_incus_sandbox_test_power_outlets`,
    `claude_incus_sandbox_test_power_cycle_seconds`). testctl runs the script only when it and
    every directory above it (also behind a symlink) are owned and writable by root only.
    `stop`, `reset`, the automatic stop and the teardown switch the outlets off, and so does the
    timer when test-vm stopped by itself; `on` and `cycle` need a running test-vm. A PDU on
    the board-lab network, which only the boards are plugged into, can instead be switched by
    Claude from test-vm (the docs describe both).
  - `via: test-vm` in `claude_incus_sandbox_ssh_hosts`: SSH through test-vm (ProxyJump), with
    no allowlist entry.
  - The host relay `/usr/local/bin/claude-test-vm-relay-<project>` (needs `nc` in test-vm: new
    test-vms get netcat-openbsd; the Ubuntu images have it already).
- Changed: `ssh test-vm` (and ProxyJump through it) shows `ssh testctl status` when test-vm does
  not answer. `ssh testctl status` no longer waits for another testctl operation.
- Fixed: `tests/integration_vm.sh` reported "passed" when it was stopped by a signal (and could
  keep the unfinished VM as the base with `IT_VM_SAVE_BASE=1`).
- Changed: the design documents are specifications now, in `docs/spec/` (`three-tier.md`,
  `tickets.md`, `board-lab.md`, and the Japanese versions): what the playbook builds and how it
  behaves, with the reasons, without the history of the decisions. The README lists them under
  "Specifications (for development)"; using the playbook needs only the README, the reference
  and the tutorials.

## v0.3.0 (2026-12-16)

Upgrade: **in place**. work-vm takes the time zone of the host (set
`claude_incus_sandbox_work_timezone` to keep another one). With `claude_tickets_runner: host`, the
playbook stops when a pattern of the ticket VMs' allowlist matches the host of the Forgejo: leave
it out with `claude_tickets_host_allowed_domains_exclude` (see below).

- Added: `claude_tickets_runner` (`work-vm`, the default, or `host`). With `host`, a runner on
  the host runs each ticket in its own disposable VM from a template, in a restricted Incus
  project, and takes the commits back as a git bundle; the VMs hold no Forgejo, GitHub or
  Anthropic token (the Anthropic token is added by a relay on the host). The results are fetched
  on the host from a results repository. The VMs
  of a ticket with the label `heavy` get 8 CPUs, 16GiB and 150GiB, the others 2 CPUs, 4GiB and
  50GiB; up to 3 tickets at a time, 1 of them heavy. Tried on a real host with small tickets only. See
  [docs/reference/tickets-host.md](docs/reference/tickets-host.md).
- Added: the role `claude_tickets_host` and its variables `claude_tickets_host_*`.
- Added: the integration test scenario `tickets_host` (`make integration IT_TICKETS_HOST=1`):
  the host runner without any token, up to a VM driven with its restricted certificate.
- Added (host runner): the label `status/running` while a session works; a comment with the
  commit it starts from; the session's notes posted while it runs; a handoff note before
  `blocked`; a failed ticket started again gets a fresh try with the humans' comments only;
  tickets in `status/review` are closed when their commits reach the base branch; branches of
  closed tickets are deleted after `claude_tickets_host_retention_days` (30);
  `tix_host.py migrate` moves the labels of the work-vm runner.
- Added (host runner): an entry check at every start (the required fields of the issue template,
  `claude_tickets_host_required_fields`, default Goal and Done when; English or Japanese names),
  the roles `kind/spec` (a draft of the description and questions) and `kind/proposal` (options
  and a recommendation, then child tickets after you pick one), and examples of Forgejo issue
  forms in `docs/reference/examples/issue_template/`. The setup of Forgejo creates the labels `kind/spec`
  and `kind/proposal`.
- Added (host runner): machine checks (the ticket's Checks field, run in the session's VM), a
  review session in a new VM (the ticket, the diff and the checks; `tix-note --verdict
  ok|changes`) and one more try on `changes` (`claude_tickets_host_review`, `_redo_max`,
  `_review_model`, `_checks_timeout`). With `claude_tickets_host_open_pr` (off by default) the
  runner opens a pull request on Forgejo by an AGit push, and the team of the bot gets "pull
  requests: write"; the runner closes it with the ticket.
- Added (host runner): dependencies. A preparation script per repository, kept on the host
  (`claude_tickets_host_prepare`, never in the repository), runs first in a VM of its own (the
  network of the sessions, no credential) on the code of the base branch only; it fills a cache
  volume that the session's VM gets read-only at `/cache` (`$TIX_CACHE`). A session cannot change
  what is prepared. The volume is reused while the script and the base (or the paths of its
  `# tix-key:` lines) stay the same, and a new one starts from a copy of the newest.
  `claude_tickets_host_cache_pool`, `_cache_size_gib` (100), `_cache_keep` (2),
  `_prepare_timeout` (120). The teardown deletes the volumes.
- Docs (host runner): the two VM sizes and what the host needs for them (at most 12 CPUs and
  24GiB by default), the storage pool (TMPDIR on the VM's ext4, OpenZFS 2.2.2 or later), an order to try it on a real host, and what is not done yet.
- Added (host runner): `ssh tixctl` for the interactive session in work-vm
  (`claude_tickets_tixctl`, off by default): list and read tickets, create drafts, take a ticket
  over (`interactive`), fetch its branch `t/<n>` as a bundle, comment and close, run on the host
  as the bot. It never sets `status/ready`. It adds the user `claude-tixctl` to the dedicated sshd
  and `Host tixctl` to work-vm.
- Added (host runner): the board (`claude_tickets_board_repo`), rewritten after each pass with the
  statuses of the host runner.
- Added (host runner): `tix-base: t/<n>` in the description starts a ticket from the branch of
  another ticket that is not in the base branch yet. It waits until the other ticket is in review
  or closed. The review, the summary and the check for new commits count from that branch; no pull
  request is opened until the other ticket is in the base.
- Added (host runner): an allowlist of the ticket VMs of their own:
  `claude_tickets_host_allowed_domains` (default: work-vm's list),
  `claude_tickets_host_allowed_domains_exclude` and `claude_tickets_host_connect_ports` (default:
  work-vm's ports). The playbook stops when the list matches the host of the Forgejo.
- Changed (host runner): the comments leave out what a human need not know, and put what the
  runner reads in code blocks. What a human must do is also written in Japanese. The entry check
  asks to edit the description (comments are not read). The field "触ってよい範囲 / 触らないもの" of
  a Japanese issue template is read as the scope.
- Added: `claude_incus_sandbox_ssh_hosts`, SSH destinations that work-vm may use without a
  confirmation (through tinyproxy; the host and port must be allowed). Guards in work-vm refuse
  options after the host for `ssh` and `scp` run outside the sandbox.
- Added: `claude_incus_sandbox_work_timezone`, the time zone of work-vm (default: the host's).
- Fixed: with `claude_tickets_forgejo_mode: host`, the address of the Forgejo container is in
  `NO_PROXY` of work-vm, so the runner in work-vm reaches it.
- Fixed (runner in work-vm): it stops within a few seconds of SIGTERM. Added the label
  `model/haiku`; labels added after the first release are optional.
- Changed: CLAUDE.md tells Claude to run `ssh testctl status` when test-vm cannot be reached.
- Docs: generic names instead of this environment's, easier wording, a diagram of the tiers, and
  folders by kind (`docs/tutorial`, `docs/reference`, `docs/design`).

## v0.2.0 (2026-12-12)

Upgrade: **in place**. If you ran the ticket runner of claude-tickets by hand, see "Moving from
claude-tickets" in [docs/reference/tickets.md](docs/reference/tickets.md#moving-from-claude-tickets) first: the
playbook stops while its `tix-runner.service` exists.

- Added: tickets, optional and off by default (`claude_tickets_forgejo_mode: none`): hand out
  work as Forgejo issues, worked on by a ticket runner (tix) in work-vm. The playbook builds the
  Forgejo, in an Incus container of the environment (`host`) or on a server over SSH (`server`);
  an existing Forgejo can be used instead (`external`). The role `claude_tickets_mirror` mirrors
  the host repositories to Forgejo (`claude_tickets_mirror_enabled`). See
  [docs/reference/tickets.md](docs/reference/tickets.md), the walkthrough
  [docs/tutorial/tutorial-tickets.md](docs/tutorial/tutorial-tickets.md), and what turning them on changes in
  [docs/spec/tickets.md](docs/spec/tickets.md#3-what-changes-when-it-is-on).
- Added to the defaults of `claude_incus_sandbox`, for the Forgejo of the tickets:
  `claude_tickets_forgejo_bridge`, `_cidr`, `_ip`, `_host_url` (`host` only) and `_port` (`host`
  and `server`). The other defaults of `claude_incus_sandbox` do not change.
- Added: `tests/integration_vm.sh` can keep a passed build VM as a base (`IT_VM_SAVE_BASE=1`),
  start from it (`IT_VM_FROM_BASE=1`) and test a git ref (`IT_VM_SRC_REF`);
  `make integration-upgrade-vm` tests the upgrade from the latest tag.

## v0.1.0 (2026-12-12)

The first tagged version: the three-tier sandbox (work-vm, test-vm, hostdiag through the dedicated
sshd), with tinyproxy and its allowlist, read-only Claude configuration, build containers and VMs
in work-vm, and the build data disk.

Upgrade: environments created with commit `8655355` or older (claude-dev / build-vm layout) need
**manual steps**: [docs/reference/migrating-from-claude-dev.md](docs/reference/migrating-from-claude-dev.md).
Environments created later: **in place**.
