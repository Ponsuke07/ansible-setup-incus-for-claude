# ansible-setup-incus-for-claude

An Ansible playbook that builds a sandbox for Claude Code on an Incus host, for development work that includes fixing Linux kernel and driver bugs:

- **work-vm** (VM): Claude Code runs here as `dev`, with `sudo` (each use approved by the user) and Incus for per-OS build containers. Its only outbound traffic goes to allowed domains through tinyproxy on the host.
- **test-vm** (VM): a disposable VM for kernel and driver tests, normally stopped. It has no outbound traffic at all; work-vm reaches it over SSH, and the host controls it (`ssh testctl`), including passing allowed USB devices and stopping it at a deadline.
- **hostdiag**: read-only diagnostics of the host (`ssh hostdiag`), e.g. kernel log, PCI, USB, sound.

It combines a VM boundary, a domain allowlist on the host, read-only agent configuration and a disposable test VM with real devices. General-purpose agent sandboxes cover the first three but not kernel and driver work; kernel test tools cover the last one but do not confine an agent. See [Comparison with other approaches](#comparison-with-other-approaches) below.

## Documentation

| Document | When to read it |
| --- | --- |
| This README | Reference: setup, operations, variables and the security model |
| [docs/tutorial/tutorial.md](docs/tutorial/tutorial.md) ([日本語](docs/tutorial/tutorial.ja.md)) | After the setup: a walkthrough of the usual work (builds, build containers and VMs, test-vm, hostdiag) |
| [docs/tutorial/tutorial-tickets.md](docs/tutorial/tutorial-tickets.md) ([日本語](docs/tutorial/tutorial-tickets.ja.md)) | Optional, off by default: a walkthrough of handing out work as tickets, with Forgejo in a container |
| [docs/tutorial/tutorial-board-lab.md](docs/tutorial/tutorial-board-lab.md) ([日本語](docs/tutorial/tutorial-board-lab.ja.md)) | Optional, off by default: a walkthrough of building the board-lab network of test-vm with a Raspberry Pi 4, from the hardware to a boot log of a board |
| [docs/reference/tickets.md](docs/reference/tickets.md) ([日本語](docs/reference/tickets.ja.md)) | Optional: hand out work as Forgejo issues, worked on by a ticket runner in work-vm (role `claude_tickets`); setup and variables |
| [docs/reference/tickets-host.md](docs/reference/tickets-host.md) ([日本語](docs/reference/tickets-host.ja.md)) | Optional, tried on a real host with small tickets only: run each ticket in a disposable VM from a runner on the host (`claude_tickets_runner: host`, role `claude_tickets_host`): entry check, roles, machine checks, review, pull requests, dependencies prepared by a script on the host |
| [CHANGELOG.md](CHANGELOG.md) | Before an upgrade: what changed in each version and how to upgrade; how to release |
| [docs/reference/migrating-from-claude-dev.md](docs/reference/migrating-from-claude-dev.md) | Only if your host still runs an environment created with commit `8655355` or older (claude-dev / build-vm layout). Most users can skip it |

## Architecture

```
Host
├── tinyproxy (per environment, on the work bridge gateway :8888)
│     rejects everything but the allowed domains ──► (upstream proxy) ──► Internet
├── dedicated sshd (per environment, on the work bridge gateway :2022 only)
│     claude-testctl   forced command claude-testctl  fixed operations on test-vm
│     claude-hostdiag  forced command claude-hostdiag read-only host diagnostics
├── claude-sandbox-test-autostop@<project>.timer      stops test-vm at its deadline
│
├── incusbr-sbx-wrk ── work-vm (VM)
│     Network ACL: everything rejected except
│       tinyproxy :8888, dedicated sshd :2022 (gateway), test-vm :22
│     /workspace        ◄── claude_incus_sandbox_project_src (read-write)
│     ~/.claude         ◄── <state dir>/claude-home (login, memory; outside the VM)
│     /etc/claude-code  ◄── <state dir>/claude-code (managed settings, CLAUDE.md; read-only)
│     ~/.claude/skills  ◄── claude_incus_sandbox_skills_src (reviewed skills; read-only, optional)
│     /build            ◄── build data disk (optional)
│     └── build-<os> containers (Incus inside work-vm, dev's restricted project)
│
└── incusbr-sbx-tst ── test-vm (VM, secure boot off)
      Network ACL: everything rejected except SSH from work-vm
      DNS of both bridges: local names only; no NAT
```

## Comparison with other approaches

| Approach (examples) | Where the agent runs | Outbound traffic | Kernel / driver tests | Difference from this playbook |
| --- | --- | --- | --- | --- |
| Claude Code's built-in sandbox (bubblewrap on Linux, Seatbelt on macOS) | Each command in a process sandbox on the user's machine | Domain allowlist through a local proxy | No (same kernel, no root) | Used **inside** work-vm as an extra layer; the VM adds root with approval, Incus, and a boundary that does not depend on the agent's own settings |
| Dev containers (e.g. the Claude Code reference `.devcontainer`, VS Code Dev Containers) | A container on Docker | iptables / ipset rules for the addresses that the allowed names resolve to when the container starts | No (shares the host kernel; nested containers need privileges) | A VM instead of a container; filtering by name on the host (no DNS for the agent, CDNs whose addresses change still work) |
| Hardened runtimes (gVisor, Kata Containers) | A container with a user-space kernel or a lightweight VM | Not part of the runtime | No | Similar boundary; this playbook adds the egress policy, read-only configuration, test VM control and host diagnostics |
| Hosted agent sandboxes (e.g. E2B on Firecracker microVMs) | A microVM of a cloud service | Set by the service | No local hardware | Runs on your own host: sources stay local and USB devices can be passed to test-vm |
| Kernel test tools (virtme-ng, kdevops, KernelCI / LAVA) | Not an agent sandbox | Not covered | Yes: boot a kernel in QEMU, VM fleets for test suites, real boards | Complementary: test-vm is a place to run them; this playbook confines the agent that drives them |
| Plain VMs (libvirt / virt-manager, Vagrant, Multipass, Lima) | A VM | Up to you | Possible | This playbook is that VM plus the glue: allowlist proxy, Network ACLs, read-only Claude configuration, snapshots, testctl / hostdiag |

Incus is used because one tool provides what the layout needs: VMs and containers, restricted projects (dev can create build containers but not privileged ones), Network ACLs, virtiofs shares, USB passthrough and snapshots. The reasons for each choice are in the [specifications](#specifications-for-development).

## Requirements

The playbook does not set up the following. Prepare them on the host before running it.

- An Ubuntu or Debian based host
- Incus installed and initialized (`incus admin init`)
- The user running the playbook is in the `incus-admin` group and can use `sudo`
- The storage pool set in `claude_incus_sandbox_storage_pool` exists
- KVM is available; nested virtualization (`kvm_intel` / `kvm_amd` `nested=1`) is needed for VMs inside work-vm (builds that do not work in a container) and for this repository's integration test
- ansible-core 2.21.6 or later and the collections in `requirements.yml` (community.general 14.0.1, community.crypto 3.6.0, ansible.posix 2.2.2 or later). These are the versions the playbook is tested with; older versions are not supported, and the playbook stops at the start if it finds them. The packages of some distributions are too old (e.g. Ubuntu 24.04 ships ansible-core 2.16 and community.general 8.3.0, which fail to create VMs on Incus 7), so install them with pip and Ansible Galaxy:

```bash
python3 -m venv ~/.venv/ansible && . ~/.venv/ansible/bin/activate
pip install --upgrade ansible-core
ansible-galaxy collection install --upgrade -r requirements.yml
```

Collections installed with `ansible-galaxy` (in `~/.ansible/collections`) take precedence over those of the distribution packages.

For a freshly installed Ubuntu 24.04 (Desktop or Server), follow [Preparing a fresh Ubuntu 24.04 host](#preparing-a-fresh-ubuntu-2404-host). The playbook checks the Incus, KVM and storage pool requirements at the start and stops with a hint if one is missing.

### Preparing a fresh Ubuntu 24.04 host

Run these steps as the user who will run the playbook (a regular user with `sudo`), in this order.

1. **Corporate proxy** (skip this step if you have none). apt, pip and Ansible Galaxy need it; the playbook sets the Incus daemon's proxy itself (`claude_incus_sandbox_upstream_proxy`).

   ```bash
   PROXY=http://proxy.example.com:8080
   printf 'Acquire::http::Proxy "%s";\nAcquire::https::Proxy "%s";\n' "$PROXY" "$PROXY" | sudo tee /etc/apt/apt.conf.d/95proxy
   export http_proxy=$PROXY https_proxy=$PROXY no_proxy=localhost,127.0.0.1
   ```

   Add the `export` line to `~/.bashrc` for later shells. For a TLS-intercepting proxy, also install its CA certificate (`sudo cp corp-root-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`) and set `claude_incus_sandbox_custom_ca_cert_src`.

2. **Packages**: Incus, QEMU and UEFI firmware (work-vm and test-vm are VMs; without QEMU, Incus can only create containers), virtiofsd, git, and venv for Ansible.

   ```bash
   sudo apt update
   sudo apt install -y incus qemu-system-x86 ovmf virtiofsd git python3-venv
   ```

   virtiofsd shares the host directories with work-vm (`/workspace`, `/etc/claude-code`, `~/.claude`) much faster than 9p, which Incus 6.0 falls back to without it.

   Ubuntu 24.04 ships Incus 6.0 LTS in universe; the integration test uses this version.

3. **Incus permissions**: add the user to `incus-admin`, then **log out and log in again** (on Desktop, end the session or reboot; `newgrp` affects only one shell).

   ```bash
   sudo usermod -aG incus-admin "$USER"
   ```

4. **KVM**: `/dev/kvm` must exist. If not, enable Intel VT-x / AMD-V (SVM) in the BIOS/UEFI setup. For VMs inside work-vm and `make integration` (nested VMs), `cat /sys/module/kvm_intel/parameters/nested` (or `kvm_amd`) must print `Y` / `1`.

5. **Initialize Incus and create the storage pool** set in `claude_incus_sandbox_storage_pool`. `--minimal` creates the pool `default` (dir, under `/var/lib/incus`); to keep the VMs on another disk, create a pool there:

   ```bash
   incus admin init --minimal
   sudo mkdir -p /data/incus                      # an empty directory, e.g. on a data disk
   incus storage create data dir source=/data/incus
   ```

   Or use `claude_incus_sandbox_storage_pool: "default"`.

6. **Workspace directory** (`claude_incus_sandbox_project_src`), owned by the user: its owner UID becomes the UID of dev in work-vm.

   ```bash
   sudo mkdir -p /srv/claude-workspace && sudo chown "$USER": /srv/claude-workspace
   ```

7. **Ansible**: clone this repository, and install ansible-core and the collections as shown above (with the proxy variables of step 1 set).

8. Continue with [Setup](#setup).

On Desktop, also check:

- **Automatic suspend** (Settings → Power): a suspended host also pauses work-vm, builds and test-vm. Turn it off on a machine used for long builds.
- **UFW** is installed but inactive by default; the playbook adds its rules only when UFW is active, so enabling it later needs another playbook run.

## Warning: changes to the host

This playbook changes **the host itself considerably**, not only Incus (packages, firewall, users, sudoers, an sshd instance, kernel parameters, AppArmor, etc.). Review the table below before applying it to a host used for other purposes.

Most changes can be reverted with teardown:

```bash
ansible-playbook -i inventory.yml site.yml --tags teardown -e claude_incus_sandbox_state=absent -K
```

| Change on the host | Teardown |
| --- | --- |
| Incus project (`claude_incus_sandbox_incus_project`) and its instances, images, and custom volumes | Deleted, **except the data volume of the Forgejo of the tickets** (`claude_tickets_forgejo_mode: host`), and with it the project (see [docs/reference/tickets.md](docs/reference/tickets.md)) |
| The two dedicated bridges and their Network ACLs | Deleted |
| UFW rules (with the comment `claude_incus_sandbox_fw_comment`), DOCKER-USER rules and the unit that reapplies them | Deleted |
| tinyproxy of the environment (`claude-sandbox-tinyproxy@<project>`, `/etc/tinyproxy/claude-sandbox/<project>.*`) | Stopped, configuration deleted. **The package and the unit template remain** |
| The package's default `tinyproxy.service` is stopped and disabled | **Not reverted** |
| Dedicated sshd of the environment (`claude-sandbox-sshd@<project>`, `/etc/ssh/claude-sandbox/<project>/`) | Stopped, configuration and host key deleted |
| `openssh-server`, if the host did not have it (the system `ssh.service` / `ssh.socket` are kept **disabled**; marker `/etc/claude-incus-sandbox/system-sshd-disabled`) | **Not reverted** |
| Users `claude-testctl` and `claude-hostdiag`, `/usr/local/sbin/claude-testctl`, `/usr/local/sbin/claude-hostdiag`, `/etc/sudoers.d/claude-incus-sandbox`, unit templates | Deleted with the last environment on the host |
| test-vm timer `claude-sandbox-test-autostop@<project>.timer`, `/etc/claude-incus-sandbox/<project>.conf` | Deleted |
| State directory (`claude_incus_sandbox_state_dir`): managed Claude Code configuration, test-vm state, SSH key of work-vm | Deleted, **except `claude-home`** (Claude's login and memory), and the directories of the tickets that hold secrets: `forgejo` (admin password, secrets; with `forgejo-bin`) and `forgejo-mirror` (the token of the mirror) |
| Packages `pciutils`, `usbutils`, `kmod`, `tinyproxy` | **Not reverted** |
| Incus daemon proxy settings (`core.proxy_*`, when `claude_incus_sandbox_upstream_proxy` is set) | **Not reverted by default**. `-e claude_incus_sandbox_teardown_unset_daemon_proxy=true` unsets them |
| `net.ipv4.ip_forward=1` (persisted) | **Not reverted** |
| Additions to the dnsmasq AppArmor local profile | **Not reverted** |
| Read access to `/etc/tinyproxy/claude-sandbox/` in the tinyproxy AppArmor local profile (`/etc/apparmor.d/local/tinyproxy`, only where the package has a profile, e.g. Ubuntu 26.04) | **Not reverted** |
| The source directory (`claude_incus_sandbox_project_src`) | Kept |

## Setup

1. Edit `group_vars/all.yml` for your environment (at least `claude_incus_sandbox_project_src`, `claude_incus_sandbox_storage_pool`, the work-vm resources, and `claude_incus_sandbox_upstream_proxy`).
2. Run the playbook (`-K` asks for the sudo password).

```bash
ansible-playbook -i inventory.yml site.yml -K
```

The playbook is idempotent. Run the same command again after changing the settings.

## Usage

A walkthrough of the usual work (builds, build containers and VMs, test-vm, hostdiag) is in [docs/tutorial/tutorial.md](docs/tutorial/tutorial.md) ([日本語](docs/tutorial/tutorial.ja.md)).

### Starting Claude Code

```bash
./scripts/claude.sh              # cd /workspace && claude (as dev in work-vm)
./scripts/claude.sh myproject -c # cd /workspace/myproject && claude -c
```

Log in to Claude Code on the first start. The login and the memory live on the host (`<state dir>/claude-home`), so they survive `scripts/restore-baseline.sh` and a rebuilt work-vm.

### What Claude can do in work-vm

- Run builds directly in work-vm (`make`, compilers, ...).
  - **Approved each time**: commands that need `sudo`, `ssh testctl extend`, and other commands that must run outside Claude Code's own sandbox (bubblewrap).
  - **Allowed in advance**: `incus`, `scp`, `ssh test-vm`, `ssh testctl` and `ssh hostdiag` run outside the sandbox without a prompt. They can only reach Claude's own Incus project, test-vm, and the fixed operations on the host.
  - **Guards**: `/usr/local/bin/ssh` and `scp` in work-vm refuse options after the host (`ssh test-vm -o ProxyCommand=...`) and the `scp` options that run local commands (`-o`, `-F`, `-S`, `-J`). OpenSSH would read them and run them outside the sandbox.
  - **No lasting answers**: only the managed permission rules apply (`allowManagedPermissionRulesOnly`), so "always allow" answers are not kept.
- Create build containers for other OSes with Incus (`incus launch images:debian/12 build-deb12`). dev is in the `incus` group, not `incus-admin`: it gets its own restricted project and cannot create privileged containers or mount files of work-vm into them. Builds that an unprivileged container does not allow (e.g. Isar: `mknod`, binfmt) run in a VM (`incus launch ... --vm`; needs nested virtualization).
- Test kernels and drivers in test-vm: `ssh testctl reset` (clean state, started), `ssh test-vm`, `scp`, `ssh testctl attach-usb <vid:pid>` (devices in `claude_incus_sandbox_test_usb_devices` only), `ssh testctl stop`.
  test-vm stops by itself `claude_incus_sandbox_test_default_hours` after `start` / `reset`. `ssh testctl extend <hours>` (approved by the user) moves the deadline, up to `claude_incus_sandbox_test_max_hours`.
- Debug embedded boards (optional, [docs/reference/board-lab.md](docs/reference/board-lab.md), walkthrough in [docs/tutorial/tutorial-board-lab.md](docs/tutorial/tutorial-board-lab.md)): test-vm gets a USB-Ethernet adapter to an isolated network with a Raspberry Pi and the boards. Claude reaches the Pi with `ssh <alias>` through test-vm, and switches the boards with `ssh testctl power <name> on|off|cycle|status` (a script of the user on the host; `cycle [<seconds>]` switches off, waits, switches on), or directly through a PDU on the board-lab network.
- Read host diagnostics: `ssh hostdiag <name> [arg]` (`ssh hostdiag` lists them).
- Propose changes to this environment: the managed CLAUDE.md lists the variables Claude may ask for (allowlist, resources, USB devices, test-vm hours) with their current values, so Claude can tell the user what to set before running the playbook again.

The rules for Claude are in `/etc/claude-code/CLAUDE.md` (template `roles/claude_incus_sandbox/templates/CLAUDE.md.j2`).

### Skills

Set `claude_incus_sandbox_skills_src` to a host directory with reviewed skills (one directory per skill with a `SKILL.md`). It is mounted read-only at `~/.claude/skills`. It must be outside `claude_incus_sandbox_project_src` (work-vm can write there); the playbook stops otherwise.

## Tickets (optional)

You can hand out work to Claude Code as issues ("tickets") on a [Forgejo](https://forgejo.org/)
server. It is off by default.

A ticket runner in work-vm (`tix`, a user service of `dev`) starts a Claude Code session for each
ticket you set to `status/ready`. The session works on the branch `t/<n>` in a worktree next to
the project (`/workspace/<project>-t<n>`), reports on the ticket, and sets its status. You review
and merge on the host, as with the interactive session. With `claude_tickets_runner: host`, a
runner on the host runs each ticket in a disposable VM instead (tried on a real host with small tickets only; see
[docs/reference/tickets-host.md](docs/reference/tickets-host.md)).

- Setup and all variables: [docs/reference/tickets.md](docs/reference/tickets.md) ([日本語](docs/reference/tickets.ja.md))
- A walkthrough with Forgejo in a container (`claude_tickets_forgejo_mode: host`):
  [docs/tutorial/tutorial-tickets.md](docs/tutorial/tutorial-tickets.md) ([日本語](docs/tutorial/tutorial-tickets.ja.md))

The rest of this README describes the sandbox without the tickets. **Turning them on changes it**
(details: [What changes when it is on](docs/spec/tickets.md#3-what-changes-when-it-is-on)):

- **Egress**: work-vm can reach Forgejo. In `host` mode through one additional ACL rule (tcp 3000
  to the Forgejo container, not through tinyproxy); in `server` (or `external`) mode through
  tinyproxy (the Forgejo host is added to the allowlist).
- **Outbound writes**: the runner in work-vm holds the bot's token, which can write comments,
  labels and issues (but cannot push); Claude Code is not allowed to read it. Anything a session
  writes in a comment leaves work-vm.
- **Instructions**: issues and comments written by accounts other than the bot are the user's
  instructions, so the Forgejo accounts are a trust boundary.
- **Claude's rules**: CLAUDE.md and the managed settings get a tickets section and rules for the
  token and `tix-op` (still read-only from the host).
- **Unattended sessions**: the runner starts sessions that nobody watches, in the sandbox in auto mode,
  without `/build`, Incus, test-vm or real hardware.
- **The host**: in `host` mode, a container, a bridge, an ACL, a data volume and a proxy device on
  `127.0.0.1:3000`; with the mirror enabled, a systemd timer that pushes the host repositories to Forgejo.

**Turn it on** with `claude_tickets_forgejo_mode` and the list of projects:

```yaml
claude_tickets_forgejo_mode: host        # none (default), host, server; external as an option
claude_tickets_projects:
  - {name: myproject, path: /workspace/myproject, base: main}
claude_tickets_commit_author: "Your Name <you@example.com>"
```

| Mode | Forgejo | work-vm reaches it | Bot token |
| --- | --- | --- | --- |
| `host` | built by the playbook in an Incus container of the environment (`claude_tickets_forgejo_version` / `_sha256`) | its own bridge and Network ACL (only work-vm, tcp 3000), not through tinyproxy | made by the playbook |
| `server` | installed by the playbook over SSH on the host of the inventory group `claude_tickets_forgejo` (Debian / Ubuntu) | through tinyproxy (its host is added to the allowlist) | made by the playbook |
| `external` (option) | one you already run, at `claude_tickets_forgejo_url` | through tinyproxy (its host is added to the allowlist) | a file on the host, `claude_tickets_bot_token_file` |

- **Token**: the bot's token is in `/etc/claude-tix/bot-token` in work-vm (owner `dev`, `0600`); the
  managed settings deny Claude read access to it, and the runner is the only one that talks to Forgejo.
  The bot can comment and set labels, and read code; it cannot push.
- **Mirror**: the sessions work on clones from Forgejo, so the host's repositories must be mirrored there.
  `claude_tickets_mirror_enabled: true` installs a systemd timer on the host that mirrors them
  every 5 minutes with a token of your own Forgejo account (`<state dir>/forgejo-mirror/token`).
- **Labels** (created by the playbook; with `external`, by `tix.py setup`):

  | Label | Set by | Meaning |
  | --- | --- | --- |
  | `status/ready` | you | the runner may start it |
  | `status/in-progress`, `status/blocked`, `status/review`, `status/failed` | Claude | working; waiting for your answer; done, to be reviewed; ended with an error |
  | `status/proposed` | Claude | a ticket Claude wrote (e.g. split off); you set `ready` if you agree |
  | `status/done` | you | reviewed and merged |
  | `heavy` | you | big builds or VMs: the runner runs fewer of them at once (the host runner also gives them a bigger VM) |
  | `model/opus`, `model/sonnet`, `model/haiku` | you | the model of the session |
  | `interactive` | you / Claude | the runner does not start it: it needs the interactive session |

- **`interactive` and tix-op**: ticket sessions run in the sandbox in auto mode and cannot use
  `/build`, Incus, `ssh testctl` / test-vm or real hardware. A session that needs them sets
  `interactive` and `status/blocked`. You take such a ticket over in the interactive session ("take
  over ticket 12 of myproject"): there Claude uses `/opt/claude-tix/tix/tix-op` to list, read,
  create and comment on tickets and to set their status, through the runner (the interactive
  session has no token either). Ticket sessions report with `tix-note` only.
- **Issue template**: the playbook installs none. An example for
  `.forgejo/issue_template/ticket.md` in a project repository:

  ```markdown
  ---
  name: "Ticket"
  about: "Hand out work to Claude Code"
  title: ""
  labels: []
  ---

  Goal: <!-- what for (one or two sentences) -->

  Done when: <!-- something that can be checked, e.g. `make test` passes -->

  May change / must not change:

  Depends on: <!-- e.g. after #12; "none" if nothing -->

  External access: <!-- a domain that is not in the allowlist: decide before setting ready; "none" if nothing -->

  <!--
  - To start from the branch of another ticket, write this line in the body: tix-base: t/<number>
  - Set `heavy` for VMs or big builds, `model/opus` for investigations and design.
  - Set `status/ready` when it may run.
  -->
  ```

- **Moving from claude-tickets** (the runner from a checkout, started by hand): see
  [docs/reference/tickets.md](docs/reference/tickets.md#moving-from-claude-tickets).

## Operations

| Purpose | Command |
| --- | --- |
| Restore work-vm to its initial state (undo everything done with sudo; `/workspace`, `~/.claude` and `/build` are kept) | `./scripts/restore-baseline.sh` (on the host) |
| Open a shell in work-vm | `./scripts/work-vm-shell.sh` (as dev; `./scripts/work-vm-shell.sh root` for root) |
| Recreate the work-vm snapshot (after changing work-vm by hand; the playbook recreates it itself after its own changes) | `ansible-playbook -i inventory.yml site.yml -K -e claude_incus_sandbox_work_refresh_snapshot=true` |
| Update Claude Code | `ansible-playbook -i inventory.yml site.yml -K -e claude_incus_sandbox_claude_code_update=true` |
| Look at test-vm from the host | `incus --project claude-sandbox list`, `sudo env SSH_ORIGINAL_COMMAND=status /usr/local/sbin/claude-testctl claude-sandbox` |
| Rebuild test-vm from scratch | `incus --project claude-sandbox delete --force test-vm`, then run the playbook |
| Upgrade to a new version (read [CHANGELOG.md](CHANGELOG.md) first) | check out the version, then run the playbook |
| Delete the whole environment (the source code and Claude's state are kept) | `ansible-playbook -i inventory.yml site.yml --tags teardown -e claude_incus_sandbox_state=absent -K` |
| Move an environment created with commit `8655355` or older (claude-dev / build-vm layout) to the current layout; not needed for environments set up later | [docs/reference/migrating-from-claude-dev.md](docs/reference/migrating-from-claude-dev.md) |

For an environment created from a variables file in `envs/`, add `-e @envs/<name>.yml` to the playbook command, and `INCUS_PROJECT=<Incus project>` to the scripts.

The root disks can only grow (the playbook stops if a size is smaller than the current one). After enlarging a disk, restart the VM if it does not see the new size, and run the playbook again.

### Build data disk (`/build`)

`/workspace` is a folder shared with the host (virtiofs). It is very slow for builds that handle many small files, such as bitbake (Yocto / Isar).

When `claude_incus_sandbox_work_data_size` is set, the playbook creates a block volume for work-vm (`<work-vm>-data`), formats it with ext4, and mounts it at `/build` (`claude_incus_sandbox_work_data_path`).

- **Permissions**: `/build` belongs to root with mode `1777`, like `/tmp`. dev creates its files and directories there, but cannot rename or delete those owned by root (`lost+found`, and the Incus storage pool described below).
- **Files of dev**: as in `/tmp`, root cannot open a file owned by dev directly in `/build` for writing (`fs.protected_regular`; e.g. `sudo tee /build/x` fails on a file of dev). Use a subdirectory for files that both root and dev write.

- **Not safe against power loss**: the defaults (`noatime,data=writeback,barrier=0,commit=60`, Incus `io.cache=unsafe`) trade safety for speed. Keep only data that can be regenerated there. For the usual crash-safe behavior, set `claude_incus_sandbox_work_data_mount_options: "defaults"` and `claude_incus_sandbox_work_data_io_cache: "none"`.
- **Size**: it can only grow. Restart work-vm if it does not see a new or grown disk, and run the playbook again.
- **Build containers and VMs**: by default, the Incus inside work-vm keeps them in a `dir` pool on work-vm's root disk. A build VM's disk then takes space from `claude_incus_sandbox_work_disk_size`, and `scripts/restore-baseline.sh` deletes the containers and VMs created after the snapshot, with the build output inside them. To keep them on `/build`, see [below](#build-containers-and-vms-on-build).
- **Snapshots**: the volume is not part of the work-vm snapshots, so `scripts/restore-baseline.sh` keeps it. **Teardown deletes it.**
- **Location on the host**: the volume is created in the pool `claude_incus_sandbox_work_data_pool` (default: the pool of the root disks). To put it in a host directory of your choice, for example on another disk, create a pool there before running the playbook and set the variable to it. The directory must be empty. With the `dir` driver, the volume is an image file under `<directory>/custom/<project>_<volume>/`. Teardown deletes the volume but keeps the pool. Set it before the first run: changing it later creates a new, empty volume in the new pool and attaches it as `/build` instead (the old volume stays unused until teardown).

  ```bash
  sudo mkdir -p /data/build-vm
  incus storage create build-vm dir source=/data/build-vm
  ```

  ```yaml
  claude_incus_sandbox_work_data_size: "300GiB"
  claude_incus_sandbox_work_data_pool: "build-vm"
  ```

#### Build containers and VMs on `/build`

Incus in work-vm keeps the disks of the build containers and VMs in its storage pool `default`, by default in `/var/lib/incus` on the root disk of work-vm. They can be large (e.g. a VM for Isar builds), and they would make the root disk and its snapshots grow. To keep them on the build data disk instead, set:

```yaml
claude_incus_sandbox_work_data_size: "300GiB"           # holds the containers and VMs as well
claude_incus_sandbox_work_incus_pool_path: "/build/incus"
```

- The directory must be directly in `/build` (`claude_incus_sandbox_work_data_path`), and the build data disk is required. The playbook creates it as root (it must be empty or not exist, must not be a symbolic link, and an existing directory must belong to root), creates the pool there, and makes Incus in work-vm start only after the file system is mounted. If the build data disk is missing, Incus in work-vm does not start.
- Size `claude_incus_sandbox_work_data_size` for the containers and VMs as well. Disk images in a `dir` pool are sparse, so the host uses only what is written; space freed inside work-vm returns to the host only after `fstrim` (`sudo fstrim -v /build` in work-vm).
- `scripts/restore-baseline.sh` keeps the disks on `/build`, but the database of Incus is on the root disk: instances created after the snapshot disappear from `incus list`, and their files remain in the pool directory. Delete them there, or import them again with `incus admin recover` (as root in work-vm).
- If the build data disk is replaced or emptied (e.g. the volume was deleted to start over), the pool `default` remains in the database of Incus but its directory is gone, and the playbook stops. Delete the pool as described below and run the playbook again.
- Changing the mount options of `/build` stops Incus in work-vm for the remount; the playbook stops if one of its instances is running.
- The pool cannot be moved, not even back to `/var/lib/incus` by emptying the variable. If work-vm already has the pool `default` elsewhere, the playbook stops. To move it, as root in work-vm (`./scripts/work-vm-shell.sh root`): delete all instances (`incus list --all-projects`), the images and custom volumes on the pool (`incus storage volume list default --all-projects`), the per-user projects (`incus project list`; they are created again on first use) and the root device of the default profile (`incus profile device remove default root`), then `incus storage delete default`, and run the playbook again.

Teardown runs only when both `--tags teardown` and `-e claude_incus_sandbox_state=absent` are given (to prevent accidents).

## Multiple environments (one per project)

One host can run several environments (a work-vm and test-vm pair each). With one environment per project, Claude in an environment sees only that environment's `/workspace`.

Per environment: Incus project, work-vm and test-vm, bridges, Network ACLs, tinyproxy (with its allowlist), dedicated sshd, test-vm timer, firewall rules, state directory, and the `/workspace` mount source.

Shared by all environments: `group_vars/all.yml`, the Incus daemon proxy settings, `net.ipv4.ip_forward`, the dnsmasq and tinyproxy AppArmor settings, and the testctl / hostdiag users and commands.

1. Copy `envs/example.yml` to `envs/<name>.yml` and set the Incus project, mount source, bridge names, address ranges, and ACL name to values not used by any other environment.
2. Run the playbook: `ansible-playbook -i inventory.yml site.yml -K -e @envs/<name>.yml`.
3. Start Claude Code: `INCUS_PROJECT=<Incus project> ./scripts/claude.sh`.

The playbook prevents mixing up environments: it records the owning environment on the bridges and ACLs and stops if one belongs to another environment, if an address range overlaps another Incus network, or if the `/workspace` mount source of an existing work-vm differs from the setting (set `claude_incus_sandbox_allow_workspace_switch` to allow it).

## Tests

Run in work-vm:

| Target | Description |
| --- | --- |
| `make help` | List the targets |
| `make build` | Run `lint` and `syntax` |
| `make lint` | `yamllint`, `ansible-lint`, and the template syntax check (`make templates`) |
| `make syntax` | `ansible-playbook --syntax-check` |
| `make test-tix` | Offline tests (no Incus, no network, no sudo): the ticket runners against fakes of Forgejo, Incus and Claude (`tests/tix/`), the mirror, the relay, and the setup script of the tickets Forgejo against a fake of its API (`tests/test_forgejo_setup.py`) |
| `make integration-vm` | Run the integration test in disposable build VMs, one per Ubuntu release in `IT_VM_RELEASES` (default `24.04 26.04`; `make -j2` runs them side by side): `tests/integration_vm.sh` creates the VM in your Incus project, sets the proxy in it, copies the sources (without `group_vars/`), runs `make integration` in it, copies the logs to `/var/tmp/ansible-test/vm-logs/<VM>` and deletes the VM (`IT_VM_KEEP=1` keeps it). No sudo in work-vm. `IT_ENVS=2` is passed on |
| `make integration-upgrade-vm` | Test the upgrade from the latest tag (`IT_UPGRADE_FROM`) to the working tree, per release: a full run of the old version kept as a base VM, then the integration test of the working tree on a copy of it. Run it before tagging (see [CHANGELOG.md](CHANGELOG.md#releasing)) |
| `make integration` | Inside the build VM only (run by `make integration-vm`). With Molecule (`molecule/`): prepare the VM (Incus, storage pool), build one environment (`tests/integration_vars.yml`) with the playbook (converge), run it again and check that nothing changed (idempotence), then check the isolation (verify, `tests/check_sandbox.sh`: egress, read-only Claude configuration, build containers, test-vm through testctl incl. USB allowlist, deadline and automatic stop, hostdiag, dedicated sshd). `IT_ENVS=2` adds a second environment (scenario `env2`). `IT_TICKETS=1` also builds the Forgejo of the tickets in environment 1 (scenario `tickets`; set the version and sha256 in `tests/integration_tickets.yml` first) and checks it (`tests/check_tickets.sh`). `IT_TICKETS_HOST=1` also sets up the ticket runner on the host in environment 1 without any token (scenario `tickets_host`, `tests/integration_tickets_host.yml`) and checks the Incus project, bridge, ACL, template VM and a VM driven with the restricted certificate of the runner (`tests/check_tickets_host.sh`) |
| `make integration-status` | Inside the build VM: show the state of the integration test environment, for debugging (changes nothing) |
| `make integration-teardown` | Inside the build VM (`IT_VM_KEEP=1`): tear down the environments created by the integration test |
| `make clean` | Delete the work directory `/var/tmp/ansible-test` |

Notes:

- The tests download tools and dependencies from pip, Ansible Galaxy, apt, NodeSource, npm and the Incus image server. The allowlist of the environment that runs them needs, in addition to the defaults:

  ```yaml
  - '^pypi\.org$'                       # pip
  - '^files\.pythonhosted\.org$'
  - '^galaxy\.ansible\.com$'             # Ansible Galaxy (API)
  - '^ansible-galaxy-ng\.s3\.dualstack\.us-east-1\.amazonaws\.com$'  # Ansible Galaxy (collection tarballs)
  ```

- The integration test changes the machine it runs on (Incus, tinyproxy, sshd, firewall, users), so `make integration` runs only in a build VM made for it (marker `/etc/claude-sandbox-integration-vm`), never in work-vm or on the host. The build VMs need nested virtualization (`/dev/kvm` in work-vm; the environment inside them nests one level deeper) and about 12GiB of memory and 80GiB of disk each.
- **Reusing a build VM** (to save time while you iterate): `IT_VM_SAVE_BASE=1 make integration-vm` keeps the build VM of a passed run, stopped, as the base VM `build-ansible-it-base-<release>` (replacing the previous one; `IT_VM_BASE` sets the name). `IT_VM_FROM_BASE=1 make integration-vm` then starts from a copy of it: the environment is already built, so converge only applies what changed in the sources. Such a run does not test a fresh install, and the dependencies (apt, pip, collections, Node.js, Claude Code) are those of the base. Run a full test (with `IT_VM_SAVE_BASE=1`) after changing them, and before merging. The base takes disk space under `/build/incus` until you delete it (`incus delete --force build-ansible-it-base-2404`).
- On Ubuntu 26.04, `sudo` is sudo-rs, which ignores `-E`; `tests/integration_vm.sh` runs `make integration` there with `SUDO="sudo.ws -n"` (the classic sudo).
- The integration test never runs on the host. It uses dedicated values (`tests/integration_vars.yml`: Incus project `claude-sandbox-it`, storage pool `ansible-it`, workspace and state directory under `/var/tmp/ansible-test`); `group_vars/` is not used.
- Inside the build VM, the source is copied to `/var/tmp/ansible-test/src`; logs are in `/var/tmp/ansible-test/logs` (with task durations), and `make integration-vm` copies them to work-vm.
- Molecule only runs the steps; it does not create or delete the instances (the playbook creates them, `make integration-teardown` deletes them). Its scenarios select the variable files (`IT_VARS_FILES` in `molecule/*/molecule.yml`) and load them with `include_vars`: they take precedence over the role defaults and `group_vars/`, but not over `-e`, role params or include params. `make integration-teardown` passes them with `-e`.
- Real USB passthrough is not tested (the test allows a device that does not exist).

## Variables

The defaults and their descriptions are in `roles/claude_incus_sandbox/defaults/main.yml`. Override them in `group_vars/all.yml`. The table lists the variables you usually set; the defaults file has all of them.

| Variable | Default | Description |
| --- | --- | --- |
| `claude_incus_sandbox_project_src` | `/tmp/claude-workspace` | Source directory on the host (`/workspace`) |
| `claude_incus_sandbox_state_dir` | `/var/lib/claude-incus-sandbox/<project>` | Host directory of the environment (Claude's state, managed configuration, test-vm state). Outside the workspace |
| `claude_incus_sandbox_skills_src` | `""` | Reviewed skills, mounted read-only at `~/.claude/skills`. Outside the workspace |
| `claude_incus_sandbox_work_cpu` / `_memory` / `_disk_size` | none (**required**) | Resources of work-vm (e.g. `8` / `16GiB` / `100GiB`). The disk can only grow |
| `claude_incus_sandbox_work_timezone` | `""` (the host's) | Time zone of work-vm, e.g. `Asia/Tokyo`. The clock follows the host's through the KVM PTP clock (chrony, `ptp_kvm`), as NTP does not get out. KVM offers that clock only when the host's clock source is the TSC; otherwise the playbook warns |
| `claude_incus_sandbox_work_data_size` | `""` (none) | Build data disk at `/build` (see above); `_data_path`, `_data_pool`, `_data_volume`, `_data_mount_options`, `_data_io_cache` |
| `claude_incus_sandbox_work_incus_pool_path` | `""` (`/var/lib/incus`) | Directory of the storage pool of Incus in work-vm, directly in `/build`, e.g. `/build/incus` (see above) |
| `claude_incus_sandbox_work_extra_config` / `claude_incus_sandbox_test_extra_config` | `{}` | Extra Incus config keys of work-vm / test-vm |
| `claude_incus_sandbox_image_alias` | `ubuntu/24.04` | Image of work-vm (and of test-vm unless set below) |
| `claude_incus_sandbox_test_cpu` / `_memory` / `_disk_size` | `2` / `2GiB` / `20GiB` | Resources of test-vm |
| `claude_incus_sandbox_test_image_alias` | `claude_incus_sandbox_image_alias` (`ubuntu/24.04`) | Image of test-vm |
| `claude_incus_sandbox_test_usb_devices` | `[]` | USB devices work-vm may pass to test-vm: `{vid: "1234", pid: "abcd", name: "..."}`. With `attach: auto`, `ssh testctl start` / `reset` attach the device |
| `claude_incus_sandbox_test_links` | `[]` | Wired links of test-vm through USB-Ethernet adapters: `{mac: "...", address: 10.10.170.1/24}`. testctl writes a netplan file into test-vm after `start` / `reset` / `attach-usb` (no gateway, no DNS), and the host gets the relay `/usr/local/bin/claude-test-vm-relay-<project>` ([docs/reference/board-lab.md](docs/reference/board-lab.md)) |
| `claude_incus_sandbox_test_power_command` | `""` | Script of the user on the host that switches outlets: `<command> <name> on\|off\|status` (exit 0 on success; `status` prints `on` / `off`). Owned by root and writable only by root. Empty: no `ssh testctl power` |
| `claude_incus_sandbox_test_power_outlets` / `_power_cycle_seconds` | `[]` / `5` | Outlets that `ssh testctl power` may switch (`{name: board1, desc: "..."}`), and the default pause of `cycle`, 1 to 60 seconds (`ssh testctl power <name> cycle <seconds>` gives another for one call). `stop`, `reset` and the automatic stop switch them all off |
| `claude_incus_sandbox_test_default_hours` / `_max_hours` | `4` / `72` | Automatic stop of test-vm after start / reset, and the longest `extend` |
| `claude_incus_sandbox_allowed_domains` | Anthropic, Claude, GitHub, npm, NodeSource, Ubuntu, Debian, linuxcontainers images | Regular expressions for the FQDNs that work-vm and its containers may connect to. Every allowed domain can receive data: keep the list short |
| `claude_incus_sandbox_connect_ports` | `[443]` | Ports reachable with HTTP CONNECT (HTTPS, SSH ports of `claude_incus_sandbox_ssh_via_proxy_hosts`) |
| `claude_incus_sandbox_ssh_via_proxy_hosts` | `[]` | ssh_config Host patterns reached through tinyproxy (`nc -X connect`), e.g. internal git servers |
| `claude_incus_sandbox_ssh_hosts` | `[]` | SSH destinations Claude may use without a confirmation: `{alias, hostname, port, user, identity_file}`. Written to `/etc/ssh/ssh_config.d/` of work-vm (through tinyproxy) and allowed in the managed settings. Any command can be sent to the alias, so limit it by the rights of the remote user. The hostname must match the allowed domains and the port must be in `claude_incus_sandbox_connect_ports`. With `via: test-vm`, the destination is reached through test-vm (`ProxyJump test-vm`, e.g. a device on `claude_incus_sandbox_test_links`) and needs neither. The playbook does not create the key |
| `claude_incus_sandbox_upstream_proxy` / `_upstream_bypass_domains` / `claude_incus_sandbox_custom_ca_cert_src` | `""` / `[]` / `""` | Corporate proxy (see below) |
| `claude_incus_sandbox_upstream_no_proxy` | local addresses and the two bridges | Entries added to `core.proxy_ignore_hosts` of the host Incus daemon when `claude_incus_sandbox_upstream_proxy` is set |
| `claude_incus_sandbox_proxy_port` / `claude_incus_sandbox_sshd_port` | `8888` / `2022` | Ports of tinyproxy and of the dedicated sshd on the work bridge gateway |
| `claude_incus_sandbox_nodejs_major` | `22` | Node.js major version in work-vm |
| `claude_incus_sandbox_allow_workspace_switch` | `false` | Allow changing the `/workspace` source of an existing work-vm (the playbook stops otherwise) |
| `claude_incus_sandbox_teardown_unset_daemon_proxy` | `false` | Teardown also removes the proxy settings of the host Incus daemon |
| `claude_incus_sandbox_work_bridge` / `_work_cidr` / `_work_vm_ip`, `claude_incus_sandbox_test_bridge` / `_test_cidr` / `_test_vm_ip` | `incusbr-sbx-wrk` `10.10.130.1/24` `.10`, `incusbr-sbx-tst` `10.10.140.1/24` `.10` | Bridges and addresses |
| `claude_incus_sandbox_acl_name` | `claude-sandbox-acl` | Prefix of the Network ACLs (`-work`, `-test`) |
| `claude_incus_sandbox_host_uid` | `""` (detected) | UID of dev in work-vm (owner of `claude_incus_sandbox_project_src` if empty) |
| `claude_incus_sandbox_claude_language` | `""` | Response language of Claude Code (managed settings), e.g. `japanese` |
| `claude_incus_sandbox_claude_code_version` / `_update` | `latest` / `false` | Claude Code version (a fixed version is applied when it differs from the installed one); with `latest`, `true` updates it to the newest version |
| `claude_incus_sandbox_work_snapshot` / `_work_refresh_snapshot` | `true` / `false` | `clean-baseline` snapshot of work-vm |
| `claude_incus_sandbox_manage_host_firewall` | `true` | Add firewall rules for coexistence with UFW / Docker |
| `claude_incus_sandbox_incus_project` | `claude-sandbox` | Incus project (lowercase letters, digits, `-`) |
| `claude_tickets_forgejo_mode` | `none` | Tickets: `host` (Forgejo in a container), `server` (Forgejo on a server over SSH), or as an option `external` (an existing Forgejo); see [docs/reference/tickets.md](docs/reference/tickets.md). The settings are in the defaults of `claude_tickets` and `claude_tickets_forgejo`, the network ones (`_bridge`, `_cidr`, `_ip`, `_port`) in those of `claude_incus_sandbox` |
| `claude_tickets_runner` | `work-vm` | Where the ticket runner runs: `work-vm`, or `host` (one disposable VM per ticket, tried on a real host with small tickets only); see [docs/reference/tickets-host.md](docs/reference/tickets-host.md) |

### Behind a corporate proxy

Set `claude_incus_sandbox_upstream_proxy` (and `claude_incus_sandbox_custom_ca_cert_src` for a TLS-intercepting proxy). tinyproxy forwards the allowed requests to the upstream proxy; work-vm never talks to it directly. The tinyproxy configuration (which holds the upstream proxy URL, including credentials if any) is readable only by root and tinyproxy.

For internal servers that the corporate proxy cannot reach (over HTTP(S), or `git clone` over SSH), set:

```yaml
claude_incus_sandbox_upstream_bypass_domains:
  - ".corp.example"                    # tinyproxy connects to these directly
claude_incus_sandbox_allowed_domains:
  # ... the defaults and what builds need ...
  - '^(.*\.)?corp\.example$'
claude_incus_sandbox_connect_ports: [443, 22]   # add 29418 for Gerrit, etc.
claude_incus_sandbox_ssh_via_proxy_hosts:
  - "*.corp.example"                   # SSH goes through tinyproxy (nc -X connect)
```

The host resolves and reaches the internal servers; work-vm does not resolve them. Give work-vm only read-only keys for them. The CONNECT ports (`claude_incus_sandbox_connect_ports`) apply to every allowed domain, not only to these servers.

## Security model and limitations

- **Egress**: an Incus Network ACL rejects everything from work-vm except tinyproxy, the dedicated sshd and SSH to test-vm; tinyproxy allows only `claude_incus_sandbox_allowed_domains`. The bridges have no NAT, and their dnsmasq answers local names only, so DNS cannot carry data out. Build containers in work-vm go through work-vm and get the same restrictions. test-vm has no egress at all.
- **sudo in work-vm**: Claude Code asks the user before every command that uses sudo or runs outside its own sandbox. Whatever root does in work-vm stays in work-vm and is undone by `scripts/restore-baseline.sh`; the VM boundary, the ACL and the read-only mounts do not depend on these approvals.
- **Claude's own rules**: `/etc/claude-code` (managed settings, CLAUDE.md) and the skills are mounted read-only from the host, so neither Claude nor root in work-vm can change them. Memory (`~/.claude/projects`) is writable and can be poisoned; review it on the host (`<state dir>/claude-home`).
- **Paths to the host**: only the forced commands of the dedicated sshd (`claude-testctl`, `claude-hostdiag`), with strictly checked arguments. hostdiag reads diagnostics only (no arbitrary files, user journal, home directories, `/etc`, process memory or command lines). testctl attaches only the USB devices in `claude_incus_sandbox_test_usb_devices`; PCI passthrough is not offered. `ssh testctl power` switches only the outlets in `claude_incus_sandbox_test_power_outlets`, through the user's script; the switch's credentials stay on the host. Extending test-vm's deadline needs the user's approval.
- **No push credentials**: do not put credentials that can write to external services into work-vm. CLAUDE.md tells Claude never to `git push`; review the commits and push them from the host.
- **Data leaving through allowed domains**: data can be sent to allowed domains such as GitHub. CLAUDE.md forbids it, but it is not a technical restriction.
- **Not covered**: bugs in the VM boundary, Incus, or USB passthrough; the content of what Claude writes to `/workspace` (review it before running it on the host).

## Directory layout

```
.
├── site.yml                      # the playbook
├── inventory.yml                 # localhost only
├── group_vars/all.yml            # environment-specific settings
├── envs/example.yml              # example variables for one more environment
├── requirements.yml              # required Ansible collections
├── Makefile                      # tests (lint, syntax, integration)
├── docs/
│   ├── design/                   # design: the three tiers (and other tools), the tickets
│   ├── tutorial/                 # walkthroughs: the usual work, the tickets
│   └── reference/                # setup of the tickets (tickets, tickets-host), migration notes, examples/
├── scripts/claude.sh             # start Claude Code in work-vm
├── scripts/work-vm-shell.sh      # shell in work-vm from the host (incus exec)
├── scripts/restore-baseline.sh   # restore work-vm to the clean-baseline snapshot (host)
├── scripts/migrate-claude-memory.sh # copy Claude's memory from an older layout (see docs/reference/migrating-from-claude-dev.md)
├── molecule/                     # integration test scenarios (default, env2, tickets) for make integration
├── tests/                        # integration variables, isolation checks, tests of the runner (tix)
├── roles/claude_incus_sandbox/
│   ├── defaults/main.yml         # variable defaults
│   ├── files/                    # claude-testctl, claude-hostdiag (host commands)
│   ├── tasks/
│   │   ├── 00_project.yml        # Incus project and profile
│   │   ├── 01_host_network.yml   # bridges, DNS, tinyproxy, Network ACLs
│   │   ├── 01b_host_firewall.yml # UFW / Docker coexistence
│   │   ├── 02_host_access.yml    # state directories, managed settings, testctl, hostdiag, sshd, timer
│   │   ├── 03_instances.yml      # work-vm, test-vm, build data volume
│   │   ├── 04_work_vm.yml        # work-vm configuration
│   │   ├── 05_test_vm.yml        # test-vm, SSH keys, snapshots
│   │   ├── _*.yml                # shared steps (bootstrap, corporate CA, users)
│   │   └── 99_teardown.yml       # teardown
│   └── templates/                # CLAUDE.md, managed settings, tinyproxy, sshd
├── roles/claude_tickets/         # optional ticket runner (docs/reference/tickets.md)
│   ├── defaults/main.yml         # variables (claude_tickets_*)
│   ├── files/tix/                # the runner: tix.py, tix-op, tix-note
│   ├── tasks/check.yml           # checks; what the sandbox templates add
│   ├── tasks/work_vm.yml         # install or remove the runner in work-vm
│   └── templates/                # config.toml, the user unit
├── roles/claude_tickets_host/    # optional ticket runner on the host, one disposable VM per ticket (docs/reference/tickets-host.md)
├── roles/claude_tickets_forgejo/ # optional Forgejo of the tickets in an Incus container (mode host)
└── roles/claude_tickets_mirror/  # optional mirror of the host repositories to Forgejo (script, units)
```

## Specifications (for development)

What the playbook builds and how it behaves, with the reasons for each choice: read them before
changing the playbook. Using it needs only this README, the reference and the tutorials.

- [docs/spec/three-tier.md](docs/spec/three-tier.md) ([日本語](docs/spec/three-tier.ja.md)): the three-tier sandbox, and how it compares with other tools in detail
- [docs/spec/tickets.md](docs/spec/tickets.md) ([日本語](docs/spec/tickets.ja.md)): the tickets (optional)
- [docs/spec/board-lab.md](docs/spec/board-lab.md) ([日本語](docs/spec/board-lab.ja.md)): the embedded board lab (optional)

## License

MIT License. See [LICENSE](LICENSE).
