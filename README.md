# ansible-setup-incus-for-claude

An Ansible playbook that builds a sandbox for Claude Code: Claude Code runs in an isolated Incus container, and builds are delegated to a separate VM.

- **claude-dev** (unprivileged container): runs Claude Code. Its only outbound traffic is to allowed domains through tinyproxy on the host. `sudo` is not available.
- **build-vm** (VM): on `ssh builder`, runs only allowed builds as the regular user `builder`. By default its outbound traffic, too, reaches only allowed domains, through a second tinyproxy (`claude_incus_sandbox_build_allowed_domains`). By default builder cannot use sudo, so builds cannot change build-vm itself (`claude_incus_sandbox_build_sudo` allows it). build-vm can run another OS than claude-dev (`claude_incus_sandbox_build_image_alias`).
- Both instances mount the same host directory as `/workspace`.

## Architecture

```
Host
├── tinyproxy (two per environment; on the claude / build bridge gateways :8888)
│     rejects everything but the allowed domains ──► (upstream proxy) ──► Internet
│
├── incusbr-sbx-cld ── claude-dev (unprivileged container)
│     Network ACL: egress rejected by default
│       ├─ allowed: tinyproxy :8888
│       └─ allowed: build-vm :22 (ssh builder → ForceCommand runs builds only)
│
├── incusbr-sbx-bld ── build-vm (VM)
│     Network ACL: egress rejected by default (claude_incus_sandbox_build_restrict_egress)
│       └─ allowed: tinyproxy :8888 (build allowlist)
│     DNS of both bridges: local names only (no forwarding to external resolvers)
│
└── claude_incus_sandbox_project_src ──► mounted at /workspace in both instances
```

## Requirements

The playbook does not set up the following. Prepare them on the host before running it.

- An Ubuntu or Debian based host
- Incus installed and initialized (`incus admin init`)
- The user running the playbook is in the `incus-admin` group and can use `sudo`
- The storage pool set in `claude_incus_sandbox_storage_pool` exists
- KVM is available (for build-vm)
- A kernel with idmapped mount support (for the `shift=true` mount of claude-dev)
- ansible-core and the following collections

```bash
ansible-galaxy collection install --upgrade -r requirements.yml
```

The playbook sets up:

- tinyproxy on the host (installed with `apt` and configured)
- The Incus project, bridges, Network ACL, and the host firewall settings (coexistence with UFW / Docker)
- build-vm and claude-dev, and their contents (users, Node.js, Claude Code, SSH, sudoers, etc.)

## Warning: changes to the host

This playbook changes **the host itself considerably**, not only Incus (packages, firewall, kernel parameters, AppArmor, etc.). Review the table below before applying it to a host used for other purposes.

Most changes can be reverted with teardown:

```bash
ansible-playbook -i inventory.yml site.yml --tags teardown -e claude_incus_sandbox_state=absent -K
```

| Change on the host | Teardown |
| --- | --- |
| Incus project (`claude_incus_sandbox_incus_project`) and its instances, images, and custom volumes | Deleted |
| The two dedicated bridges and the Network ACL | Deleted |
| UFW rules (with the comment `claude_incus_sandbox_fw_comment`) | Deleted |
| Rules in the iptables DOCKER-USER chain, and the systemd unit / script that reapplies them | Deleted |
| The Network ACL of the build bridge and the Build VM tinyproxy (`claude-sandbox-tinyproxy@<Incus project>-build`) | Deleted |
| tinyproxy, and the per-environment tinyproxy (systemd unit `claude-sandbox-tinyproxy@<Incus project>`; configuration and allowlist in `/etc/tinyproxy/claude-sandbox/`) | The environment's tinyproxy is stopped and disabled, and its configuration and allowlist are deleted. **The package and the unit template (`/etc/systemd/system/claude-sandbox-tinyproxy@.service`) remain** |
| The package's default `tinyproxy.service` is stopped and disabled (its port would clash with the per-environment tinyproxy) | **Not reverted** |
| Incus daemon proxy settings (`core.proxy_*`, when `claude_incus_sandbox_upstream_proxy` is set) | **Not reverted by default**. With `-e claude_incus_sandbox_teardown_unset_daemon_proxy=true` they are unset (previous values are not restored) |
| `net.ipv4.ip_forward=1` (persisted in `/etc/sysctl.conf`) | **Not reverted** |
| Additions to the dnsmasq AppArmor local profile (`/etc/apparmor.d/local/usr.sbin.dnsmasq`) | **Not reverted** |
| The source directory (`claude_incus_sandbox_project_src`) | Kept |

In particular:

- If the host already uses tinyproxy (the package's `tinyproxy.service`) for something else, that service is stopped. Its configuration file (`/etc/tinyproxy/tinyproxy.conf`) is not changed.
- Revert the items that teardown does not revert by hand if needed.

## Setup

1. Edit `group_vars/all.yml` for your environment (at least `claude_incus_sandbox_project_src`, `claude_incus_sandbox_storage_pool`, and `claude_incus_sandbox_upstream_proxy`).
2. Run the playbook (`-K` asks for the sudo password).

```bash
ansible-playbook -i inventory.yml site.yml -K
```

The playbook is idempotent. Run the same command again after changing the settings.

## Usage

### Starting Claude Code

```bash
incus --project claude-sandbox exec claude-dev -- su - dev -c "cd /workspace && claude"
```

Log in to Claude Code on the first start.

### Builds

`/workspace` (`claude_incus_sandbox_project_src` on the host) can hold several projects, one per directory. A project directory with a `.builder-targets` file can be built with `ssh builder`. `.builder-targets` lists the make targets that may run on build-vm, one per line (`#` starts a comment).

```
# /workspace/<project>/.builder-targets
build
test
clean
```

Running `ssh builder <project> <target...>` in claude-dev runs `<claude_incus_sandbox_build_tool> <target...>` as the builder user in `/workspace/<project>` on build-vm (e.g. `ssh builder ansible-setup-incus-for-claude lint syntax` → `make lint syntax` in `/workspace/ansible-setup-incus-for-claude`). `ssh builder` without arguments prints the usage and the projects and targets that can be built.

- By default builder cannot use sudo. Install the packages that builds need on build-vm from the host (e.g. register a key for root with `./scripts/build-vm-add-ssh-key.sh` and configure build-vm with another Ansible playbook). Allow passwordless sudo with `claude_incus_sandbox_build_sudo: true` only in environments whose builds need root (such as this repository's integration test).
- Build output is owned by builder, whose UID is the same as dev in claude-dev, so claude-dev can edit and delete it.
- Adding a project or changing targets needs no playbook run: adding or editing `.builder-targets` takes effect immediately.
- Directories without `.builder-targets`, symlinked directories, and targets not in `.builder-targets` are rejected.
- claude-dev can also edit `.builder-targets`. Because it can edit the Makefile as well, the allowlist does not restrict what a build does (including `sudo` in the Makefile). CLAUDE.md instructs Claude not to change `.builder-targets` without the user's instruction (see also "Security model and limitations").
- `~/.claude/CLAUDE.md` in claude-dev already tells Claude how to use `ssh builder`.

### Example: a C "Hello World" app

This example builds and runs a C app that prints `hello world` with `ssh builder`. The playbook installs `build-essential` (gcc, make) on build-vm, so no extra packages are needed.

1. Create the project directory `hello-c` in the source directory on the host (`claude_incus_sandbox_project_src`) with the two files below. claude-dev sees it as `/workspace/hello-c` (you can also let Claude in claude-dev create them).

   `hello-c/hello.c`

   ```c
   #include <stdio.h>

   int main(void)
   {
       printf("hello world\n");
       return 0;
   }
   ```

   `hello-c/Makefile` (recipe lines start with a tab)

   ```make
   CC        = gcc
   CFLAGS    = -Wall -Wextra -O2
   # Build outside /workspace: binaries on the shared folder cannot be executed on build-vm
   BUILD_DIR = /var/tmp/hello-c-build

   .PHONY: build run clean

   build: $(BUILD_DIR)/hello

   $(BUILD_DIR)/hello: hello.c
   	mkdir -p $(BUILD_DIR)
   	$(CC) $(CFLAGS) -o $@ $<

   run: $(BUILD_DIR)/hello
   	$(BUILD_DIR)/hello

   clean:
   	rm -rf $(BUILD_DIR)
   ```

   The output goes to the local disk of build-vm (`/var/tmp/hello-c-build`), not to `/workspace`: `/workspace` on build-vm is a folder shared with the host, and executables on it cannot be run on build-vm (they fail with `Bad address`).

2. Put `hello-c/.builder-targets`, listing the targets allowed to run, in the same directory. No playbook run is needed.

   ```
   build
   run
   clean
   ```

3. Run it from claude-dev.

   ```console
   $ ssh builder hello-c build run
   mkdir -p /var/tmp/hello-c-build
   gcc -Wall -Wextra -O2 -o /var/tmp/hello-c-build/hello hello.c
   /var/tmp/hello-c-build/hello
   hello world
   ```

Run `ssh builder hello-c clean` to delete the output.

## Operations

| Purpose | Command |
| --- | --- |
| Restore build-vm to its initial state | `make restore-baseline` (in the repository directory; runs `incus --project claude-sandbox snapshot restore build-vm clean-baseline`) |
| Log in to build-vm (for investigation; uses `incus exec`, not SSH) | `./scripts/build-vm-shell.sh` (as builder; `./scripts/build-vm-shell.sh root` for root) |
| Allow SSH from the host to build-vm (e.g. to configure build-vm with another Ansible playbook) | `./scripts/build-vm-add-ssh-key.sh` (registers the host's `~/.ssh/id_ed25519.pub` or similar for root and prints the address and an inventory example; `-u builder` registers it for another user. `make restore-baseline` removes it, so run it again after a restore) |
| Recreate the build-vm snapshot (after changing the build-vm configuration) | `ansible-playbook -i inventory.yml site.yml -K -e claude_incus_sandbox_build_refresh_snapshot=true` |
| Update Claude Code | `ansible-playbook -i inventory.yml site.yml -K -e claude_incus_sandbox_claude_code_update=true` |
| Delete the whole environment (the source code is kept) | `ansible-playbook -i inventory.yml site.yml --tags teardown -e claude_incus_sandbox_state=absent -K` |

For an environment created from a variables file in `envs/` (see "[Multiple environments](#multiple-environments-one-per-project)"), select it as follows:

- playbook: add `-e @envs/<name>.yml` (teardown too)
- `make restore-baseline`: `make restore-baseline BASELINE_PROJECT=<Incus project>`
- scripts: `INCUS_PROJECT=<Incus project> ./scripts/build-vm-shell.sh` (same for `build-vm-add-ssh-key.sh`)

To enlarge the disk of an existing build-vm, change `claude_incus_sandbox_build_disk_size` and run the playbook again. The playbook also grows the partition and file system inside build-vm. A running VM may not see the enlarged disk right away. If the disk does not grow inside build-vm (check with `lsblk` after `./scripts/build-vm-shell.sh`), restart build-vm (`incus --project <Incus project> restart build-vm`) and run the playbook again. Then recreate the snapshot with `-e claude_incus_sandbox_build_refresh_snapshot=true`.

The root disk of an existing build-vm cannot shrink (the playbook stops if the setting is smaller than the current size). To use a smaller root disk, delete build-vm (`incus --project <Incus project> delete --force build-vm`) and run the playbook again. The build data disk (next section) survives the deletion of build-vm.

### Build data disk (`/build`)

`/workspace` is a folder shared with the host (virtiofs), which is very slow for builds that handle many small files, such as bitbake (Yocto / Isar). When `claude_incus_sandbox_build_data_size` is set, the playbook creates a dedicated block device for build-vm (the Incus custom storage volume `<build-vm name>-data`), attaches it, formats it with ext4, and mounts it at `/build` (`claude_incus_sandbox_build_data_path`). The mount point is owned by builder. Put build directories and caches there (e.g. bitbake `TMPDIR`, `SSTATE_DIR`, `DL_DIR`).

- **Not safe against power loss**: the disk is meant for data that can be regenerated, and trades safety for speed. The ext4 mount options are `noatime,data=writeback,barrier=0,commit=60`, and the Incus disk uses `io.cache=unsafe` (flushes are ignored on the host). After a host crash or power loss the file system may be corrupted. If fsck cannot repair it, delete the volume and run the playbook again (`incus --project <Incus project> config device remove build-vm builddata`, then `incus --project <Incus project> storage volume delete <pool> <build-vm name>-data`). For the usual crash-safe behavior, set `claude_incus_sandbox_build_data_mount_options: "defaults"` and `claude_incus_sandbox_build_data_io_cache: "none"`.
- **Size**: it can only grow. Increase the setting and run the playbook to grow the volume and the file system. A running build-vm may not see a data disk that was just added or grown. If the playbook stops because it cannot find the disk, or `/build` does not grow (check with `df -h /build`), restart build-vm (`incus --project <Incus project> restart build-vm`) and run the playbook again. If the storage driver cannot grow a volume in use, stop build-vm and run the playbook again.
- **Snapshots**: the volume is not part of the build-vm snapshots. `make restore-baseline` keeps the contents of `/build` (caches such as sstate). When the playbook changes `/etc/fstab` (e.g. when the disk is added), it recreates the `clean-baseline` snapshot.
- **Teardown**: deletes the custom volumes of the Incus project as well (the contents of the data disk are lost).
- When the mount options change, the playbook unmounts `/build` and mounts it again. It stops if `/build` is in use (e.g. during a build); stop the build or restart build-vm and run it again.

Teardown runs only when both `--tags teardown` and `-e claude_incus_sandbox_state=absent` are given (to prevent accidents). See "[Warning: changes to the host](#warning-changes-to-the-host)" for what it reverts.

## Multiple environments (one per project)

One host can run several environments (a claude-dev and build-vm pair each). With one environment per project, Claude in an environment sees only that environment's `/workspace`. The OS and resources of build-vm can also differ per environment.

Per environment: Incus project, claude-dev and build-vm, bridges, Network ACL, tinyproxy (with its allowlist), firewall rules, the `/workspace` mount source, and the build-vm snapshot.

Shared by all environments: the settings in `group_vars/all.yml` (upstream proxy, storage pool, etc.), the Incus daemon proxy settings, `net.ipv4.ip_forward`, and the dnsmasq AppArmor settings.

1. Copy `envs/example.yml` to `envs/<name>.yml` and set the Incus project, mount source, bridge names, address ranges, and ACL name to values not used by any other environment.
2. Create the mount source directory and put the project repository in it (e.g. `/srv/claude-myproject/myproject`). The repository needs a `.builder-targets` file to be built.
3. Run the playbook.

   ```bash
   ansible-playbook -i inventory.yml site.yml -K -e @envs/<name>.yml
   ```

4. Start Claude Code of that environment.

   ```bash
   incus --project <Incus project> exec claude-dev -- su - dev -c "cd /workspace && claude"
   ```

Without `-e @envs/<name>.yml`, the playbook targets the environment of `group_vars/all.yml` and the defaults (Incus project `claude-sandbox`).

The playbook prevents mixing up environments:

- It records the owning environment (Incus project name) on the bridges and the Network ACL. If a bridge or ACL with the same name belongs to another environment, it stops without changing anything.
- It also stops if the address range of a bridge overlaps another Incus network.
- It also stops if the `/workspace` mount source of existing instances differs from the setting (see `claude_incus_sandbox_allow_workspace_switch` in "Variables").

## Tests (checking the playbook on build-vm)

With this repository under `claude_incus_sandbox_project_src` (`/workspace/ansible-setup-incus-for-claude`), you can test the playbook from claude-dev with `ssh builder ansible-setup-incus-for-claude <target...>`.

| Target | Description |
| --- | --- |
| `make help` | List the targets |
| `make build` | Run `lint` and `syntax` |
| `make lint` | `yamllint`, `ansible-lint`, and the template syntax check (`make templates`) |
| `make templates` | Parse `roles/*/templates/*.j2` with Jinja2 (ansible-lint does not check template contents) |
| `make syntax` | `ansible-playbook --syntax-check` |
| `make integration` | Install Incus in build-vm, build one environment (`tests/integration_vars.yml`) with the playbook, run it again, check that nothing is changed or failed (idempotency), and check the egress restrictions of the nested environment (`tests/check_egress.sh`: no direct connection from build-vm, allowed / refused domains through its tinyproxy, no resolution of external names, permissions of the tinyproxy configuration). With `make integration IT_ENVS=2` it also builds a second environment (`tests/integration_env2.yml` on top of the first) and checks that it does not change the first one (two nested VMs) |
| `make integration-teardown` | Tear down the environments created by the integration test |
| `make restore-baseline` | **Run on the host.** Restore build-vm to the `clean-baseline` snapshot and wait for sshd (refuses to run inside build-vm) |
| `make integration-status` | Show the state of the integration test environment (for investigation) |
| `make clean` | Delete the work directory `/var/tmp/ansible-test` |

Pass the targets as arguments, e.g. `ssh builder ansible-setup-incus-for-claude lint integration`. Only the targets in this repository's `.builder-targets` can run.

Notes:

- The tests download tools and dependencies from pip, Ansible Galaxy, apt, and the Incus image server, so build-vm accesses external networks.
- When the outbound traffic of build-vm is restricted (the default), the environment that runs the tests needs these domains in `claude_incus_sandbox_build_allowed_domains`, in addition to the apt repositories (Ubuntu / Debian):

  ```yaml
  - '^pypi\.org$'                       # pip
  - '^files\.pythonhosted\.org$'
  - '^galaxy\.ansible\.com$'             # Ansible Galaxy (API)
  - '^ansible-galaxy-ng\.s3\.dualstack\.us-east-1\.amazonaws\.com$'  # Ansible Galaxy (collection tarballs)
  - '^(.*\.)?images\.linuxcontainers\.org$'  # Incus images and their mirrors
  - '^deb\.nodesource\.com$'             # Node.js and Claude Code in the nested claude-dev
  - '^registry\.npmjs\.org$'
  ```

- The integration test runs `sudo` in build-vm, so it needs `claude_incus_sandbox_build_sudo: true` in the environment that runs it.
- To leave no root-owned files in `/workspace`, the tests copy the source to `/var/tmp/ansible-test/src` and run there. Logs are kept in `/var/tmp/ansible-test/logs`. The playbook runs with the `ansible.posix.profile_tasks` callback, so the logs show the duration of each task.
- The integration test creates a VM with the playbook, so build-vm needs nested virtualization (`/dev/kvm`).
- The integration test changes build-vm itself (Incus, tinyproxy, firewall, etc.). Afterwards, run `make restore-baseline` in the repository on the host to restore build-vm.
- The integration test targets (`integration`, `integration-teardown`) run only inside build-vm, because the integration test changes the machine it runs on (tinyproxy, firewall, etc.).
- The integration test overrides the Incus project (`claude-sandbox-it`), storage pool (`ansible-it`, created inside build-vm by `make integration`), and workspace (`/var/tmp/ansible-test/workspace`) with dedicated values in `tests/integration_vars.yml`. It passes them with `-e @file`, so they always take precedence over the values in `group_vars/all.yml`.

## Variables

The defaults are in `roles/claude_incus_sandbox/defaults/main.yml`. Override the values for your environment in `group_vars/all.yml`.

| Variable | Default | Description |
| --- | --- | --- |
| `claude_incus_sandbox_project_src` | `/tmp/claude-workspace` | Source directory on the host |
| `claude_incus_sandbox_build_tool` | `/usr/bin/make` | Command (full path) that `ssh builder <project> <target...>` runs as builder, with the targets appended |
| `claude_incus_sandbox_build_targets_file` | `.builder-targets` | Name of the per-project file listing the allowed targets |
| `claude_incus_sandbox_storage_pool` | `default` | Storage pool for the root disks of the instances |
| `claude_incus_sandbox_upstream_proxy` | `""` | Upstream HTTP proxy. Direct connection if empty |
| `claude_incus_sandbox_custom_ca_cert_src` | `""` | CA certificate of a TLS-intercepting proxy (path on the host) |
| `claude_incus_sandbox_allowed_domains` | Anthropic, GitHub, npm, NodeSource, Ubuntu | Regular expressions of the FQDNs claude-dev may connect to |
| `claude_incus_sandbox_build_restrict_egress` | `true` | Restrict the outbound traffic of build-vm to `claude_incus_sandbox_build_allowed_domains` (Network ACL on the build bridge and a dedicated tinyproxy). `false`: unrestricted through NAT |
| `claude_incus_sandbox_build_allowed_domains` | Ubuntu, Debian | Regular expressions of the FQDNs build-vm may connect to (HTTP, and HTTPS on port 443 only). Add what the builds download (e.g. `pypi.org`, `files.pythonhosted.org`, `galaxy.ansible.com`) |
| `claude_incus_sandbox_build_connect_ports` | `[443]` | Ports build-vm may open tunnels to (HTTP CONNECT) through its tinyproxy: HTTPS, and the SSH ports of `claude_incus_sandbox_build_ssh_via_proxy_hosts` (e.g. `22`, `29418`). Plain HTTP works on any port |
| `claude_incus_sandbox_build_ssh_via_proxy_hosts` | `[]` | ssh_config Host patterns (e.g. `*.corp.example`) that SSH in build-vm, such as `git clone` over SSH, reaches through its tinyproxy (`ProxyCommand nc -X connect`). The names must also be in `claude_incus_sandbox_build_allowed_domains` |
| `claude_incus_sandbox_upstream_bypass_domains` | `[]` | Domains the host tinyproxy instances connect to directly instead of through the upstream proxy (tinyproxy `upstream none`), e.g. `.corp.example` for internal servers. The host must resolve and reach them. Add them to the allowlists too |
| `claude_incus_sandbox_build_acl_name` | `<claude_incus_sandbox_acl_name>-build` | Name of the Network ACL of the build bridge |
| `claude_incus_sandbox_dns_local_only` | `true` | The dnsmasq of the bridges resolves only local names (the build bridge only when its egress is restricted) |
| `claude_incus_sandbox_allow_workspace_switch` | `false` | When the workspace mount source of existing instances differs from `claude_incus_sandbox_project_src`, `false` stops with an error. Set `true` only to switch the mount source on purpose |
| `claude_incus_sandbox_host_uid` | `""` (detected) | UID of the dev / builder users. If empty, the owner UID of `claude_incus_sandbox_project_src` |
| `claude_incus_sandbox_claude_language` | `""` | Response language of Claude Code (`language` in `~/.claude/settings.json` in claude-dev), e.g. `japanese`. Not set if empty |
| `claude_incus_sandbox_claude_code_version` | `latest` | Claude Code version to install |
| `claude_incus_sandbox_claude_code_update` | `false` | `true` reinstalls Claude Code |
| `claude_incus_sandbox_build_refresh_snapshot` | `false` | `true` recreates the `clean-baseline` snapshot |
| `claude_incus_sandbox_claude_cpu` / `claude_incus_sandbox_claude_memory` | `4` / `8GiB` | Resource limits of claude-dev |
| `claude_incus_sandbox_build_cpu` / `claude_incus_sandbox_build_memory` / `claude_incus_sandbox_build_disk_size` | none (**required**) | CPU, memory, and root disk size of build-vm (e.g. `4` / `8GiB` / `40GiB`). Set them in `group_vars/all.yml` or an `envs/` file; the playbook stops without them. The disk can only grow |
| `claude_incus_sandbox_build_data_size` | `""` (none) | Size of the build data disk of build-vm (ext4 block volume), e.g. `200GiB`. It can only grow. See "[Build data disk](#build-data-disk-build)" |
| `claude_incus_sandbox_build_data_path` | `/build` | Mount point of the build data disk (absolute path outside `/workspace`) |
| `claude_incus_sandbox_build_data_pool` / `claude_incus_sandbox_build_data_volume` | `claude_incus_sandbox_storage_pool` / `<build-vm name>-data` | Storage pool and volume name of the build data disk |
| `claude_incus_sandbox_build_data_mount_options` | `noatime,data=writeback,barrier=0,commit=60` | ext4 mount options of the build data disk (`nofail` etc. are added). Fast but not safe against power loss |
| `claude_incus_sandbox_build_data_io_cache` | `unsafe` | Incus `io.cache` of the build data disk (`none` / `writeback` / `unsafe`) |
| `claude_incus_sandbox_build_image_alias` | same as `claude_incus_sandbox_image_alias` | Image of build-vm (Debian / Ubuntu family), to build on another OS than claude-dev |
| `claude_incus_sandbox_build_extra_config` | `{}` | Extra Incus config keys of build-vm, merged over `limits.cpu` / `limits.memory` (e.g. `{"security.secureboot": "false"}` to boot a self-built, unsigned kernel). Changes to boot-related keys take effect after build-vm restarts |
| `claude_incus_sandbox_build_sudo` | `false` | Allow builder passwordless sudo. With `false`, builds cannot change build-vm itself. Needed to run this repository's integration test |
| `claude_incus_sandbox_build_snapshot` | `true` | Take the `clean-baseline` snapshot of build-vm (used by `make restore-baseline`). `false` in the integration test to save space |
| `claude_incus_sandbox_manage_host_firewall` | `true` | Configure coexistence with UFW / Docker (DOCKER-USER chain) |
| `claude_incus_sandbox_incus_project` | `claude-sandbox` | Name of the dedicated Incus project |

Change the network addresses (`claude_incus_sandbox_*_cidr`, `claude_incus_sandbox_*_gw`, `claude_incus_sandbox_build_vm_ip`) if they overlap existing networks.

### Behind a corporate proxy

Set `claude_incus_sandbox_upstream_proxy` (and `claude_incus_sandbox_custom_ca_cert_src` for a TLS-intercepting proxy). Both tinyproxy instances of the environment forward the allowed requests to the upstream proxy; claude-dev and build-vm never talk to it directly. The tinyproxy configuration files (which hold the upstream proxy URL, including credentials if any) are readable only by root and tinyproxy.

Internal servers that the corporate proxy does not reach (usually in `no_proxy`), reached over HTTP(S) or `git clone` over SSH from build-vm:

```yaml
claude_incus_sandbox_upstream_bypass_domains:
  - ".corp.example"                    # tinyproxy connects to these directly, not through the upstream proxy
claude_incus_sandbox_build_allowed_domains:
  # ... the Internet domains builds need ...
  - '^(.*\.)?corp\.example$'           # allow the internal servers
claude_incus_sandbox_build_connect_ports: [443, 22]   # add 29418 for Gerrit, etc.
claude_incus_sandbox_build_ssh_via_proxy_hosts:
  - "*.corp.example"                   # SSH goes through the build-vm tinyproxy (nc -X connect)
```

- The host resolves the internal names and connects to them, so the host needs the internal DNS and routes. build-vm and claude-dev do not resolve them.
- SSH keys and host keys for the internal git servers are set up in build-vm by the user (e.g. a read-only deploy key for builder). Do not give claude-dev keys that can push.
- `ConnectPort` applies to every allowed domain, so adding 22 also lets build-vm open SSH tunnels to the other allowed domains (the upstream proxy may still refuse them).

## Security model and limitations

- **claude-dev**: outbound traffic is rejected by default with an Incus Network ACL. Only SSH to build-vm and tinyproxy on the host are allowed, and tinyproxy rejects connections to anything but `claude_incus_sandbox_allowed_domains`. The Claude Code sandbox (bubblewrap) is enabled as well.
- **build-vm traffic**: builds run the `Makefile` etc. in `/workspace`, which Claude can change, as builder (and as root with `claude_incus_sandbox_build_sudo: true`). By default (`claude_incus_sandbox_build_restrict_egress: true`) an Incus Network ACL rejects all egress of the build bridge except the Build VM tinyproxy, which allows only `claude_incus_sandbox_build_allowed_domains`, so a modified build cannot send data to arbitrary servers. Keep that list to the download sites builds need, and avoid general-purpose storage domains (`*.amazonaws.com`, `storage.googleapis.com`, etc.), where anyone can upload. Domains refused by the proxy appear in its log (`journalctl -u claude-sandbox-tinyproxy@<Incus project>-build | grep -i filtered`). With `false`, build-vm reaches the Internet freely through NAT, and only CLAUDE.md (an operational control) keeps builds from communicating externally.
- **DNS**: with `claude_incus_sandbox_dns_local_only: true` (default), the dnsmasq of the bridges answers only local names (`.incus`, `.claude`) and does not forward other queries, so DNS queries cannot carry data out. Clients reach external hosts through tinyproxy, which resolves names on the host.
- **No push credentials**: do not put credentials that can write to external services (GitHub SSH keys, tokens) into claude-dev. CLAUDE.md tells Claude never to `git push`; review the commits and push them from the host.
- **Data leaving through allowed domains**: data can be sent to allowed domains such as GitHub. CLAUDE.md forbids it, but it is not a technical restriction.
- **Owner of build output**: builds run as builder, so files they create in `/workspace` are owned by builder (the same UID as dev in claude-dev). In environments that allow sudo, files a build creates with `sudo` are owned by root, and claude-dev cannot change or delete them.

## Directory layout

```
.
├── site.yml                      # the playbook
├── inventory.yml                 # localhost only
├── group_vars/all.yml            # environment-specific settings (shared by all environments)
├── envs/example.yml              # example variables for one environment (claude-dev and build-vm pair)
├── requirements.yml              # required Ansible collections
├── Makefile                      # tests on build-vm (ssh builder → make)
├── scripts/build-vm-shell.sh     # log in to build-vm from the host (incus exec)
├── scripts/build-vm-add-ssh-key.sh # register an SSH public key of the host on build-vm
├── scripts/lib.sh                # shared code of the scripts
├── .builder-targets              # targets allowed through ssh builder
├── tests/integration_vars.yml    # override variables for the integration test (environment 1)
├── tests/integration_env2.yml    # environment 2 of the integration test (on top of environment 1)
├── tests/check_idempotent.sh     # idempotency check of the integration test
├── tests/check_templates.py      # template syntax check (make templates)
├── .ansible-lint / .yamllint     # lint settings
└── roles/claude_incus_sandbox/
    ├── defaults/main.yml         # variable defaults
    ├── tasks/
    │   ├── 00_project.yml        # Incus project and profile
    │   ├── 01_host_network.yml   # bridges, DNS, tinyproxy, Network ACL
    │   ├── 01b_host_firewall.yml # UFW / Docker coexistence
    │   ├── 02_instances.yml      # container, VM, and build data volume
    │   ├── 03_claude_dev.yml     # claude-dev configuration
    │   ├── 04_build_vm.yml       # build-vm configuration and snapshot
    │   ├── _*.yml                # shared by 03 and 04 (bootstrap, corporate CA, users)
    │   └── 99_teardown.yml       # teardown
    └── templates/                # CLAUDE.md, settings.json, tinyproxy configuration, etc.
```

## License

MIT License. See [LICENSE](LICENSE).
