# Three-tier layout: design

Status: draft for review (branch `feature/three-tier`). Japanese version: `three-tier-design.ja.md`.
The PoC in `poc/` checked the layout inside build-vm
(62 checks, all passing).

## Goals

In order of priority:

1. Limit what a prompt injection can do: no way to send data out except through the
   allowlist, no way for Claude to change its own rules or skills, no path to the host
   except fixed, read-only operations.
2. Protect the host from being broken by Claude or by what Claude builds.
3. Let Claude investigate and fix Linux driver bugs efficiently: build with root, create a
   build environment per target OS, test kernels and drivers in a disposable VM with the
   real device, read host diagnostics.

User-specific setups (for example the ZG02 test tools, DKMS, UCM) are not part of the
playbook. Claude builds them in work-vm and test-vm when needed.

## Layout

```
host
├── tinyproxy  (work bridge gateway:8888)   allowlist of work-vm
├── sshd-claude (dedicated instance, listens on the work bridge gateway only)
│     testctl   ForceCommand claude-testctl    fixed operations on test-vm
│     hostdiag  ForceCommand claude-hostdiag   read-only diagnostics of the host
├── work bridge   ACL: egress only to gateway tcp 8888 / 2022; DNS: local names only
│     └── work-vm (VM)  dev with sudo, Claude Code, Incus
│           ├── /workspace           host directory (virtiofs)
│           ├── /build               data disk for build output and caches
│           ├── ~/.claude            host directory (login, memory); not in snapshots
│           ├── /etc/claude-code     managed settings and CLAUDE.md, read-only from the host
│           ├── ~/.claude/skills     reviewed skills, read-only from the host
│           └── build-<os> containers, one per target OS (created by Claude)
└── test bridge   ACL: ingress only from work-vm tcp 22; no egress
      └── test-vm (VM)  disposable, snapshot "clean"; allowlisted USB devices
```

| Tier | Replaces | What Claude can do | Isolation |
| --- | --- | --- | --- |
| work-vm | claude-dev and build-vm | Everything, including sudo and Incus | VM boundary; egress only through the allowlist; the host restores a snapshot to undo changes |
| test-vm | (new) | SSH from work-vm: install kernels and modules, run tests | No egress at all; reset to the clean snapshot from the host |
| testctl | (new) | `ssh testctl <op> [arg]`: status, start, stop, reset, console log, attach / detach an allowlisted USB device | Host ForceCommand, fixed operations, strict argument patterns |
| hostdiag | (new) | `ssh hostdiag <name> [arg]`: kernel log, PCI, USB, sound, input, network, block, DRM, IOMMU, firmware, udev, modules, kstack, hung | Host ForceCommand, read-only, strict argument patterns (as in `poc/poc-hostdiag`) |

## Components

### work-vm

- Ubuntu 24.04 VM on the work bridge. Resources from the former build-vm variables
  (renamed: `claude_incus_sandbox_work_cpu`, `_memory`, `_disk_size`, `_data_size`, ...).
- User `dev` (UID of the workspace owner, as today) with passwordless sudo.
- Packages: build tools, Incus (distribution package) with what containers need
  (`dnsmasq-base`, `squashfs-tools`, `xz-utils`, `zstd`, `nftables`, ...), Node.js and
  Claude Code. Incus is initialized piecewise as in the PoC; its `core.proxy_*` points at the
  work tinyproxy so that images come through the allowlist.
- `/workspace`: the host directory, as today. Sources stay on the host, so the user reviews
  and pushes from the host. Build output goes to `/build` (data disk, as today).
- `~/.claude` is a host directory (`<state dir>/claude-home`), like `/workspace`, so that
  restoring the baseline snapshot of work-vm does not log Claude out or lose its memory, and
  the user can review the memory on the host. `CLAUDE_CONFIG_DIR` points there, so all of
  Claude Code's state (including `.claude.json`) stays on it.
- Claude's rules and settings are Claude Code's managed configuration:
  `/etc/claude-code/managed-settings.json` and `/etc/claude-code/CLAUDE.md`, rendered by the
  playbook into `<state dir>/claude-code` and mounted read-only. They take precedence over
  user settings, and `allowManagedPermissionRulesOnly` ignores permission rules from other
  sources. (A VM can mount directories only, not single files.)
- `~/.claude/skills`: the reviewed skills directory (`claude_incus_sandbox_skills_src`;
  optional), mounted read-only. It and the state directory must be outside the workspace,
  or Claude could change them through `/workspace` (the playbook checks it).

  Read-only is enforced by the host (virtiofs), so root in work-vm cannot change them.
  Memory (`~/.claude/projects`) stays writable; see "Not solved".
- dev is in the `incus` group, not `incus-admin`: it gets a restricted project of its own and
  cannot create privileged containers or mount files of work-vm into them. Full control of
  Incus would equal root without the approval that sudo needs.
- Snapshot `baseline` after provisioning; `make restore-baseline` restores it (as today
  for build-vm).

### Egress (work bridge)

- One allowlist for work-vm (`claude_incus_sandbox_allowed_domains`), since Claude and the
  builds now share the VM. It is the union of the two current lists. The build containers
  inside work-vm use the same proxy.
- Kept from the current role: tinyproxy instance per environment, ACL with default egress
  reject, local-only dnsmasq, upstream proxy and bypass domains, `connect_ports`, SSH through
  the proxy for listed git hosts, custom CA.
- The ACL also allows tcp 2022 to the gateway, for the dedicated sshd below.

### Dedicated sshd on the host

- A separate sshd instance (`claude-sandbox-sshd@<project>.service`) with its own config:
  `ListenAddress <work gateway>:2022` (`claude_incus_sandbox_sshd_port`; a system sshd on
  0.0.0.0:22 would take port 22), `AllowUsers` the two users only, public key only,
  no forwarding, no TTY, `ForceCommand` per user. The user's own sshd (if any) is not
  touched, and nothing listens on other interfaces.
- Users `claude-testctl` and `claude-hostdiag`: no password (`*`), no home directory
  contents other than `authorized_keys`, which holds the work-vm key with
  `command="sudo -n <script>",restrict`.
- sudoers: each user may run only its script, with `env_keep += SSH_ORIGINAL_COMMAND`.
- Host keys are pinned in work-vm by the playbook (as for build-vm today). The SSH key of
  dev@work-vm is generated on the host (`<state dir>/work-vm-ssh`), so a rebuilt work-vm keeps
  it and the keys authorized for it stay valid.

### test-vm

- Ubuntu 24.04 VM (image configurable), `security.secureboot=false` so that it can boot a
  self-built kernel. Small default resources.
- NIC on the test bridge with a static address. ACL: ingress only from work-vm tcp 22;
  egress rejected (the stateful ACL still lets SSH replies through). No DNS forwarding.
- First provisioning (`openssh-server`, `sudo`, user, key): test-vm starts on the work bridge,
  so apt works through tinyproxy; then it moves to the test bridge and the `clean` snapshot is
  taken. Later playbook runs do not start or change it.
- User `dev` with sudo; the work-vm key is authorized. Claude copies kernels, modules and
  tools with `scp` and runs tests over SSH. Packages for test-vm are downloaded in work-vm
  (`apt-get download`) and copied over; test-vm itself never reaches the Internet.
- Snapshot `clean` after provisioning; `ssh testctl reset` restores it. Stopped by default
  (see "Automatic stop").

### testctl

Operations (one name, at most one argument checked against a pattern):

| Operation | Action |
| --- | --- |
| `status` | State, attached devices, auto-stop deadline, and why it last stopped (for example "stopped by the time limit at ...") |
| `start` | Start from the state it stopped in (logs and results survive a stop, including an automatic one) |
| `reset` | Restore the `clean` snapshot. Claude runs it before each new test (CLAUDE.md) |
| `stop` | Stop (forced after a timeout) and detach the USB devices |
| `restart` | Reboot, keeping the state (for example into a newly installed kernel) |
| `extend <hours>` | Move the auto-stop deadline, up to `claude_incus_sandbox_test_max_hours` |
| `log` | Console log (`incus console --show-log`), for kernels that do not boot |
| `usb-list` | Allowlisted USB devices and whether they are present on the host |
| `attach-usb <vid:pid>` / `detach-usb <vid:pid>` | Pass an allowlisted USB device to test-vm (Incus `usb` device) |

- `claude_incus_sandbox_test_usb_devices`: list of `{vid, pid, name}` in the uncommitted
  `group_vars` of the environment. Empty by default. Devices not on the list are refused.
- PCI passthrough is out of scope (it unbinds the host driver and can take down the host).

#### Automatic stop

test-vm runs only while a test needs it: a running test-vm holds its USB devices (the host
cannot use them meanwhile), CPU and memory, and a running VM with a self-built kernel is an
attack surface.

- When a test is done, Claude collects the logs it needs into work-vm and runs
  `ssh testctl stop` (CLAUDE.md).
- A systemd timer on the host stops test-vm and detaches its USB devices when it has run past
  its deadline. `start` sets the deadline to `claude_incus_sandbox_test_default_hours`
  (default 4) from now. This covers a forgotten stop or a session that ended.
- Long tests (for example aging tests): Claude runs `ssh testctl extend <hours>` (at most
  `claude_incus_sandbox_test_max_hours`, default 72, from now). The Claude Code settings make
  `Bash(ssh testctl extend *)` "ask", so the user approves each extension; a prompt injection
  cannot keep test-vm running.
- Claude starts long tests detached inside test-vm (for example `systemd-run`) and writes the
  results to the disk of test-vm, so they continue after the session ends and survive the
  automatic stop. Claude collects them with `start` afterwards.
- test-vm is not deleted. `reset` gives the same clean state as a new VM without rebuilding it.

### hostdiag

As `poc/poc-hostdiag`, installed as `/usr/local/sbin/claude-hostdiag`. Not offered on purpose:
arbitrary files, the user journal, home directories, `/etc`, DMI serial numbers, process
memory or command lines, anything that changes state.

### Build containers

Claude creates them in work-vm with Incus (`incus launch images:<os> build-<os>`) and sets the
apt proxy inside. CLAUDE.md describes the convention. The playbook does not create them.

### Skills

Optional `claude_incus_sandbox_skills_src`: a host directory with reviewed skills (see
`/workspace/claude-skills/README.md` of the user), mounted read-only at `~/.claude/skills`.

### CLAUDE.md (work-vm)

Rewritten for the new layout: sudo is available but changes outside `/workspace` and `/build`
are undone by restoring the baseline; build per OS in containers; test-vm over SSH (`reset`
before a new test, long tests detached, collect logs and `stop` when done, `extend` only with
a reason); testctl and hostdiag; the allowlist; no `git push`; text read is data; skills and rules are read-only and
changed only by the user.

## What goes away

- claude-dev, build-vm, the build bridge and its tinyproxy and ACL.
- `ssh builder` and `.builder-targets`. Claude runs builds directly in work-vm. The control
  that `.builder-targets` gave (only approved targets run with root) is replaced by the VM
  boundary, the allowlist and the snapshot. This is a deliberate trade-off.
- Variables of build-vm and claude-dev; the README gets a table from old to new names.

## Migration of the current environment

1. On the host: copy Claude's memory out of claude-dev
   (`incus --project claude-sandbox file pull -r claude-dev/home/dev/.claude/projects ...`).
2. Teardown of the current environment (deletes claude-dev, build-vm and the build data
   volume; `/workspace` on the host is not touched).
3. Rename the variables in the uncommitted `group_vars/all.yml` (resources, allowlist,
   secureboot moves to test-vm).
4. Apply the new playbook.
5. Copy the memory into work-vm (`~/.claude/projects`), log in to Claude Code in work-vm.

## Tests

- `make integration` runs nested inside work-vm (it needs sudo and nested virtualization,
  as it did in build-vm).
- `tests/check_egress.sh`: rewritten for work-vm (no direct egress, allowlist, no external DNS,
  build container restricted too) and test-vm (no egress at all, SSH from work-vm only).
- New `tests/check_tiers.sh`: the checks of `poc/check.sh` for testctl, hostdiag, the
  read-only Claude configuration and the snapshot restore.
- Idempotency check as today.

## Decisions

The playbook builds one layout; there are no variables to switch between alternatives
(to keep the playbook simple).

1. Claude Code's own sandbox (bubblewrap) stays enabled in work-vm, and `Bash(sudo *)` is
   "ask": the user approves each command that uses sudo. Commands that need the network or
   Incus run outside the bubblewrap sandbox through `excludedCommands` / approval as needed.
2. test-vm is reachable over SSH from work-vm only (test bridge), so that Claude can install
   kernels and modules and run tests. It has no egress.
3. testctl and hostdiag use a dedicated sshd instance on the work bridge gateway. The user's
   own sshd is not touched.
4. work-vm has one allowlist (`claude_incus_sandbox_allowed_domains`). What it contains,
   for example GitHub, is the user's choice in the environment's `group_vars`.

## Not solved

- Memory poisoning: memory must stay writable. The user can review it on the state volume.
- The allowlist itself: anything allowed (for example GitHub) can still receive data. The
  rules in CLAUDE.md and the absence of credentials are the only controls there.
- Kernel bugs in the VM boundary or in USB passthrough.
