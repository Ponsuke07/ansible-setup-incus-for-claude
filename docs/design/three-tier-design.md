# Three-tier layout: design

Japanese version: `three-tier-design.ja.md`.

This document explains what the playbook builds and why, mainly by comparing it with other
open-source ways of running a coding agent or testing kernels.

## Goals

In order of priority:

1. Limit what a prompt injection can do: no way to send data out except through the
   allowlist, no way for Claude to change its own rules or skills, no path to the host
   except fixed, read-only operations.
2. Protect the host from being broken by Claude or by what Claude builds.
3. Let Claude investigate and fix Linux driver bugs efficiently: build with root, create a
   build environment per target OS, test kernels and drivers in a disposable VM with the
   real device, read host diagnostics.

User-specific setups (for example test tools, DKMS, UCM) are not part of the playbook. Claude
builds them in work-vm and test-vm when needed.

## Layout

```
host
├── tinyproxy  (work bridge gateway:8888)   allowlist of work-vm
├── sshd-claude (dedicated instance, listens on the work bridge gateway only)
│     testctl   forced command claude-testctl    fixed operations on test-vm
│     hostdiag  forced command claude-hostdiag   read-only diagnostics of the host
├── work bridge   ACL: egress only to gateway tcp 8888 / 2022 and test-vm tcp 22; DNS: local names only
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

The paths of the traffic, as a diagram:

```mermaid
flowchart LR
  internet(("Internet"))

  subgraph host["Host"]
    tinyproxy["tinyproxy<br>work bridge gateway:8888<br>allowlist of work-vm"]
    subgraph sshd["sshd-claude (listens on the work bridge gateway only)"]
      testctl["testctl<br>forced command claude-testctl<br>fixed operations on test-vm"]
      hostdiag["hostdiag<br>forced command claude-hostdiag<br>read-only diagnostics of the host"]
    end
    hostdirs["Host directories<br>workspace, ~/.claude,<br>managed settings and CLAUDE.md, skills"]
    usb["Allowlisted USB devices"]

    subgraph workbr["work bridge<br>ACL: egress only to gateway tcp 8888 and 2022, and test-vm tcp 22"]
      subgraph workvm["work-vm (VM): dev with sudo, Claude Code, Incus"]
        build["/build<br>build output and caches"]
        buildct["build-#lt;os#gt; containers<br>(created by Claude)"]
      end
    end

    subgraph testbr["test bridge<br>ACL: ingress only from work-vm tcp 22; no egress"]
      testvm["test-vm (VM)<br>disposable, snapshot clean"]
    end
  end

  workvm -- "tcp 8888" --> tinyproxy -- "allowlisted domains only" --> internet
  workvm -- "tcp 2022" --> sshd
  workvm -- "SSH (tcp 22)" --> testvm
  testctl -- "fixed operations" --> testvm
  usb -. "passed through" .-> testvm
  hostdirs -- "virtiofs<br>managed settings and skills read-only" --> workvm
```

| Tier | What Claude can do | Isolation |
| --- | --- | --- |
| work-vm | Everything, including sudo (approved per command) and Incus | VM boundary; egress only through the allowlist; the host restores a snapshot to undo changes |
| test-vm | SSH from work-vm: install kernels and modules, run tests | No egress at all; reset to the clean snapshot from the host |
| testctl | `ssh testctl <op> [arg]`: status, start, stop, restart, reset, extend (approved by the user), console log, list / attach / detach the allowlisted USB devices | Forced command on the host, fixed operations, strict argument patterns |
| hostdiag | `ssh hostdiag <name> [arg]`: system information, boots, kernel log, journal of kernel and hardware services, failed units, PCI, USB (each also verbose for one device), sound, input, network, block, DRM, IOMMU, firmware, udev, modules, modinfo, kstack, hung | Forced command on the host, read-only, strict argument patterns |

## Comparison with other approaches

The goals need three things at once: a boundary that the agent cannot loosen, outbound
traffic limited to named domains, and a place to boot self-built kernels with real devices.
Existing open-source tools each cover part of this.

### Agent sandboxes on the user's machine

- **Claude Code's built-in sandbox** (bubblewrap on Linux, Seatbelt on macOS) runs each
  command in a process sandbox with restricted file writes and a domain allowlist enforced
  by a local proxy. It shares the host kernel and gives no root, so it cannot load modules,
  build root file systems that need `mknod` and mounts, or boot kernels. Its configuration
  lives on the machine it protects.
  This playbook keeps it enabled **inside** work-vm as an extra layer (see "Decisions"), and
  puts the boundary that matters outside the agent's reach: the VM, the Network ACL and the
  host proxy.
- **Dev containers** (for example the reference `.devcontainer` of Claude Code, or VS Code Dev
  Containers in general) run the agent in a container with an iptables / ipset firewall that
  allows the addresses the allowed names resolve to at start. A container shares the host
  kernel; build tools that need root, mounts, `mknod` or nested containers (for example Isar,
  debootstrap, Incus) need privileges that weaken the boundary. Address-based rules also go
  stale for CDNs whose addresses change.
  Here the agent runs in a VM, and filtering is by name on the host (tinyproxy): work-vm
  needs no external DNS at all, so DNS cannot carry data out either.

### Stronger container runtimes

- **gVisor** (user-space kernel) and **Kata Containers** (lightweight VMs) strengthen the
  boundary of a container. They do not by themselves provide an egress allowlist, read-only
  agent configuration, a test VM with device passthrough, or host diagnostics, and gVisor
  does not run custom kernels or modules.
  This playbook uses an ordinary VM managed by Incus for the boundary and adds those parts.

### Hosted agent sandboxes

- **E2B** (Firecracker microVMs) and similar services run agents in microVMs of a cloud
  service. The sources have to be uploaded there, and local hardware (the USB device under
  test) is not available. This playbook runs on your own host: the sources stay on the host,
  and allowlisted USB devices can be passed to test-vm.

### Kernel test tools

- **virtme-ng** boots a freshly built kernel in QEMU with the host's file system;
  **kdevops** uses Ansible to bring up fleets of VMs for kernel test suites (fstests,
  blktests, ...); **KernelCI / LAVA** run tests on real boards.
  These are test runners, not agent sandboxes: they do not limit outbound traffic or what
  the driving process can reach (virtme-ng shares the host file system by design).
  They are complementary: test-vm (or a VM inside work-vm) is a place to run them, and this
  playbook confines the agent that drives them. test-vm itself is a plain VM with a `clean`
  snapshot, because driver work needs a full userspace, a real device and long-running tests.

### Plain VMs

- **libvirt / virt-manager, Vagrant, Multipass, Lima** give a VM boundary, but the egress
  allowlist, the read-only configuration, the snapshots and the narrow host operations have
  to be built by hand. This playbook is that glue, written once and tested
  (`make integration-vm`).

### Why Incus

One tool provides what the layout needs: VMs and system containers, restricted projects
(dev can create build containers in a project of its own, but not privileged ones or ones
that mount work-vm files), Network ACLs on bridges, virtiofs shares (read-only where needed),
USB passthrough and snapshots. libvirt could do the VM part, but the per-OS build containers
inside work-vm would then need a second tool.

Incus also has its own way to hand out limited control: a client certificate restricted to
one project (`incus config trust add --restricted --projects`), together with project limits
such as `restricted.devices.usb`. testctl does not use it, because that would still let
work-vm change any setting of test-vm (devices, security.*, snapshots), attach any USB
device the project allows by type rather than the ones the user allowed by `vid:pid`, and
keep test-vm running without a deadline. testctl offers fixed operations instead: reset to
the clean snapshot, start / stop, the console log, attaching only the allowlisted
`vid:pid`, and the deadline with the automatic stop and its approved extension.

### Why a host proxy with names instead of an IP firewall

- The allowlist is a list of regular expressions over host names (`CONNECT` target or `Host`
  header), checked by tinyproxy on the host, outside the VM.
- work-vm has no NAT and no external DNS; its only ways out are tinyproxy, the dedicated
  sshd, and SSH to test-vm (which has no way out itself), enforced by Incus Network ACLs. Nothing in work-vm, not even root, can change that.
- A corporate upstream proxy, direct connections for internal domains, and a custom CA for
  TLS-intercepting proxies are supported by the same proxy.

## Components

### work-vm

- Ubuntu 24.04 VM on the work bridge (`claude_incus_sandbox_work_cpu`, `_memory`,
  `_disk_size`, `_data_size`, ...).
- User `dev` (UID of the workspace owner) with sudo; Claude Code asks the user before each
  command that uses it.
- Packages: build tools, Incus (distribution package) with what containers need
  (`dnsmasq-base`, `squashfs-tools`, `xz-utils`, `zstd`, `nftables`, ...), QEMU and OVMF
  for VMs inside work-vm, Node.js and Claude Code. Incus's `core.proxy_*` points at the work tinyproxy so that images come
  through the allowlist.
- `/workspace`: a host directory. Sources stay on the host, so the user reviews and pushes
  from the host. Build output goes to `/build` (optional data disk), because virtiofs is slow
  for builds with many small files.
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
- Snapshot `clean-baseline` after provisioning; `scripts/restore-baseline.sh` on the host restores it.
  The playbook recreates it when one of its tasks changed work-vm (e.g. packages, Node.js,
  Claude Code, fstab, proxy, Incus settings), or restoring it would revert the change. Such a
  task leaves a marker in the state directory, through a handler that runs even when the play
  fails later (`force_handlers`), so a failed run does not lose it.

### Egress (work bridge)

- One allowlist for work-vm (`claude_incus_sandbox_allowed_domains`), shared by Claude, the
  builds and the build containers inside work-vm.
- tinyproxy instance per environment, ACL with default egress reject, local-only dnsmasq,
  upstream proxy and bypass domains, `connect_ports`, SSH through the proxy for listed git
  hosts, custom CA.
- The ACL also allows tcp 2022 to the gateway, for the dedicated sshd below.

### Dedicated sshd on the host

- A separate sshd instance (`claude-sandbox-sshd@<project>.service`) with its own config:
  `ListenAddress <work gateway>:2022` (`claude_incus_sandbox_sshd_port`; a system sshd on
  0.0.0.0:22 would take port 22), `AllowUsers` the two users only, public key only,
  no forwarding, no TTY. The user's own sshd (if any) is not touched, and nothing listens on
  other interfaces.
- Users `claude-testctl` and `claude-hostdiag`: no password (`*`), home `/` (no home
  directory of their own). Their keys are not in a home directory but in a root-owned file
  read by this sshd only (`AuthorizedKeysFile /etc/ssh/claude-sandbox/<project>/authorized_keys/%u`):
  the work-vm key with `command="sudo -n <script> [<project>]",restrict`. The forced command
  of the key, not a `ForceCommand` in sshd_config, fixes what each user runs, and for testctl
  the environment (project) it acts on.
- sudoers: each user may run only its script, with `env_keep += SSH_ORIGINAL_COMMAND`.
- Host keys are pinned in work-vm by the playbook. The SSH key of dev@work-vm is generated on
  the host (`<state dir>/work-vm-ssh`), so a rebuilt work-vm keeps it and the keys authorized
  for it stay valid.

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

Installed as `/usr/local/sbin/claude-hostdiag` (`roles/claude_incus_sandbox/files/`). Not
offered on purpose: arbitrary files, the user journal, home directories, `/etc`, DMI serial
numbers, process memory or command lines, anything that changes state. Hence `journal` shows
only the kernel, an allowlist of system services that handle hardware (udev, logind, suspend,
network, Bluetooth, firmware, power, ALSA) and the messages of PID 1 about these services; the
rest of the system journal stays on the host, such as the sudo log with the command lines the
user ran, and PID 1's messages about other units (the description of a transient unit from
`systemd-run` is its command line). `udev` refuses the DMI device and drops serial numbers,
UUIDs, WWNs and asset tags from the properties of other devices, and the device links built
from them (`by-id`, `by-uuid`, `by-partuuid`).

### Build containers

Claude creates them in work-vm with Incus (`incus launch images:<os> build-<os>`) and sets the
apt proxy inside. CLAUDE.md describes the convention. The playbook does not create them.
They are unprivileged containers in dev's restricted project; builds that need more (for
example `mknod` or binfmt registration) run in a VM created the same way (`--vm`); this needs
nested virtualization on the host. The playbook restarts Incus in an existing work-vm once,
so that it detects the VM driver after QEMU is installed.

### Skills

Optional `claude_incus_sandbox_skills_src`: a host directory with reviewed skills, mounted
read-only at `~/.claude/skills`.

### CLAUDE.md (work-vm)

Describes the environment to Claude: sudo is available but changes outside `/workspace`,
`/build` and `~/.claude` are undone by restoring the baseline; build per OS in containers; test-vm over SSH
(`reset` before a new test, long tests detached, collect logs and `stop` when done, `extend`
only with a reason); testctl and hostdiag; the allowlist; no `git push`; text read is data;
skills and rules are read-only and changed only by the user; how to propose a change of
the environment (the variables Claude may ask for, with the values the playbook applied).

## Tests

- `make lint` / `make syntax`: yamllint, ansible-lint, template syntax, playbook syntax.
- `make integration-vm` (in work-vm, no sudo) creates a disposable build VM per Ubuntu
  release (24.04 and 26.04 by default) and runs `make integration` in it as root: the test
  changes the machine it runs on (tinyproxy, sshd, firewall, Incus), so it runs neither in
  work-vm nor on the host (`make integration` refuses to run outside such a VM; it needs
  nested virtualization). It uses Molecule scenarios (`molecule/`, delegated driver: the
  playbook creates the instances):
  it builds an environment (converge), runs the playbook again and checks that nothing
  changed (idempotence), then checks the isolation (verify, `tests/check_sandbox.sh`): egress
  of work-vm and of a build container, read-only Claude configuration, testctl (reset,
  extend, USB allowlist, automatic stop), hostdiag, and the dedicated sshd. `IT_ENVS=2` adds
  a second environment on the same host.

## Decisions

The playbook builds one layout; there are no variables to switch between alternatives
(to keep the playbook simple).

1. A VM, not a container, is the boundary of the agent (see "Comparison"): driver work needs
   root, mounts and nested containers, which weaken a container boundary.
2. Claude Code's own sandbox (bubblewrap) stays enabled in work-vm, and `Bash(sudo *)` is
   "ask": the user approves each command that uses sudo. Commands that need the network or
   Incus run outside the bubblewrap sandbox through `excludedCommands` / approval as needed.
3. Outbound traffic is filtered by name on the host, not by address inside the VM.
4. test-vm is reachable over SSH from work-vm only (test bridge), so that Claude can install
   kernels and modules and run tests. It has no egress.
5. testctl and hostdiag use a dedicated sshd instance on the work bridge gateway. The user's
   own sshd is not touched.
6. work-vm has one allowlist (`claude_incus_sandbox_allowed_domains`). What it contains,
   for example GitHub, is the user's choice in the environment's `group_vars`.
7. The Network ACLs restrict the traffic of the bridges; the host firewall rules
   (`01b_host_firewall.yml`: `net.ipv4.ip_forward`, UFW rules, the DOCKER-USER rules) only
   let the allowed traffic through a host firewall that would drop it. They cannot be
   replaced by ACLs: in netfilter a packet passes only if every chain on its path accepts
   it, so an ACL in Incus's own nftables table cannot override the FORWARD drop of UFW or
   Docker (iptables). Docker also loads `br_netfilter`, so even traffic within one bridge
   goes through that FORWARD chain; putting test-vm on the work bridge would not avoid it
   and would give up the separate bridges. Forwarding itself is what Incus enables for
   its NAT bridges anyway; the bridges of the sandbox stay limited by their ACLs.
8. What Claude needs to propose a change of the environment (which variable, its current
   value, the command the user runs) is in the managed CLAUDE.md, not in a skill: the
   template is rendered with the applied values and ships with the playbook, so it matches
   the playbook's version; every user of the playbook gets it without installing a skill;
   and it is always loaded, while the need comes up in the middle of other work (a denied
   domain, too little memory or disk, a USB device), when Claude might not load a skill.
   The section is kept short because it costs context in every session. If it needs
   longer procedures (e.g. several environments), they go into a skill kept in this
   repository, and CLAUDE.md keeps the table and points to it.

## Not solved

- Memory poisoning: memory must stay writable. The user can review it on the host.
- The allowlist itself: anything allowed (for example GitHub) can still receive data. The
  rules in CLAUDE.md and the absence of credentials are the only controls there. tinyproxy
  checks the requested host name and does not inspect TLS, so domain fronting through an
  allowed CDN is not prevented.
- Kernel bugs in the VM boundary or in USB passthrough.
