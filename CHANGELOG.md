# Changelog

Versions follow [Semantic Versioning](https://semver.org/) for `0.x`: the variables are the
interface of the playbook. A change of the name or default of a variable, or of the layout of the
environment, raises the minor version (`0.1.0` → `0.2.0`); a fix that changes no variable raises
the patch version. `1.0.0` comes when the variables are kept compatible.

## Upgrading

Each version says how to upgrade from the version before it:

- **In place**: check out the new version and run the playbook again
  (`ansible-playbook -i inventory.yml site.yml -K`). This is the normal case.
- **Manual steps**: do the listed steps, then run the playbook.
- **Teardown**: tear the environment down and build it again (this deletes `/build`; see
  "Warning: changes to the host" in the README). Only when a version says so.

Read the entries of all versions between yours and the new one. Before an upgrade, keep a copy of
the state directory (`/var/lib/claude-incus-sandbox/<Incus project>/`: Claude's login and memory
in `claude-home`, the secrets of Forgejo in `forgejo`).

## Releasing

1. Write the entry of the version below (what changed, and how to upgrade).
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

Upgrade: **in place**. If you ran the ticket runner of claude-tickets by hand, see "Moving from
claude-tickets" in [docs/tickets.md](docs/tickets.md#moving-from-claude-tickets) first: the
playbook stops while its `tix-runner.service` exists.

- Added: tickets, optional and off by default. The role `claude_tickets` installs the ticket runner
  (tix) in work-vm for an existing Forgejo (`claude_tickets_forgejo_mode: external`), and the role
  `claude_tickets_mirror` mirrors the host repositories to Forgejo
  (`claude_tickets_mirror_enabled`). The defaults of `claude_incus_sandbox` do not change.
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
