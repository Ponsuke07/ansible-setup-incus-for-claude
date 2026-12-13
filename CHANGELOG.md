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

## v0.2.0 (2026-12-12)

Upgrade: **in place**. If you ran the ticket runner of claude-tickets by hand, see "Moving from
claude-tickets" in [docs/tickets.md](docs/tickets.md#moving-from-claude-tickets) first: the
playbook stops while its `tix-runner.service` exists.

- Added: tickets, optional and off by default (`claude_tickets_forgejo_mode: none`): hand out
  work as Forgejo issues, worked on by a ticket runner (tix) in work-vm. The playbook builds the
  Forgejo, in an Incus container of the environment (`host`) or on a server over SSH (`server`);
  an existing Forgejo can be used instead (`external`). The role `claude_tickets_mirror` mirrors
  the host repositories to Forgejo (`claude_tickets_mirror_enabled`). See
  [docs/tickets.md](docs/tickets.md), the walkthrough
  [docs/tutorial-tickets.md](docs/tutorial-tickets.md), and what turning them on changes in
  [docs/tickets-design.md](docs/tickets-design.md#what-changes-when-it-is-on).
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
**manual steps**: [docs/migrating-from-claude-dev.md](docs/migrating-from-claude-dev.md).
Environments created later: **in place**.
