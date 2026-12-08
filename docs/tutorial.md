# Tutorial: developing with work-vm, build containers and test-vm

This tutorial walks through the usual kinds of work in the sandbox, from the first session to
testing a driver with a real USB device. It shows for each step what you ask Claude, what Claude
runs, and what you approve or do on the host. The variables and operations are listed in the
[README](../README.md); the reasons behind the layout are in [three-tier-design.md](three-tier-design.md).

[日本語](tutorial.ja.md)

## 0. Before you start

You have run the playbook ([README: Setup](../README.md#setup)) and `./scripts/claude.sh` starts
Claude Code. The examples use the default names (Incus project `claude-sandbox`, `work-vm`,
`test-vm`); for an environment from `envs/`, add `INCUS_PROJECT=<project>` to the scripts.

Where things are:

```
Host                         you review, commit, push; run the playbook and scripts/
├── work-vm                  Claude Code runs here as dev
│   ├── /workspace           your project directories (shared with the host in real time)
│   ├── /build               fast scratch disk for builds (optional, not crash-safe)
│   ├── ~/.claude            Claude's login and memory (stored on the host)
│   └── build-<name>         build containers and VMs (Incus inside work-vm, on its root disk)
└── test-vm                  disposable VM for kernels and drivers, no network
```

Who does what:

| | Claude (in work-vm) | You (on the host) |
| --- | --- | --- |
| Code | edits, builds, tests, commits when you ask | reviews the commits, pushes |
| Root in work-vm | asks for each `sudo` | approves or refuses it |
| Network | only the allowed domains | adds a domain if you agree |
| test-vm | starts, resets, tests, stops it | approves `extend`; allows USB devices |
| Environment | proposes a variable and value | edits the variables, runs the playbook |

## 1. The first session

```bash
./scripts/claude.sh myproject      # cd /workspace/myproject && claude
```

Log in on the first start; the login is kept on the host. Then ask Claude what it may do:

> Summarize the rules of this environment and what you can and cannot do here.

Claude reads `/etc/claude-code/CLAUDE.md` (the rules the playbook installed) and should answer
along these lines: builds in work-vm, build containers for other OSes, test-vm through `ssh
testctl`, read-only host diagnostics through `ssh hostdiag`, no `git push`, only the listed domains.

What you will see while working:

- **Approval prompts.** Commands with `sudo`, `ssh testctl extend`, and other commands that
  must run outside Claude Code's own sandbox ask you every time. The exceptions are allowed in
  advance and run outside the sandbox without a prompt: `incus` (Claude's own Incus project),
  `scp`, `ssh test-vm`, `ssh testctl` (other operations than `extend`) and `ssh hostdiag`. So
  Claude creates and deletes build containers and resets test-vm without asking.
  "Always allow" is not remembered on purpose (only the managed permission rules apply), so a
  prompt injection cannot collect permanent permissions. Read the command before you approve
  it; if Claude does not say why it needs root, ask.
- **Changes outside `/workspace`, `/build` and `~/.claude` are temporary.** Packages Claude
  installs with `sudo` disappear when you run `scripts/restore-baseline.sh`. Ask Claude to put what a
  project needs into the project (a setup script or Makefile target you can review).

## 2. Example: build and test in work-vm

Most projects build directly in work-vm.

> In /workspace/myproject, fix the failing test in `make test` and commit the fix.

Claude edits the files, runs `make test`, and commits locally. It does not push: work-vm has no
credentials for that, and the rules forbid it. On the host:

```bash
cd /srv/claude-workspace/myproject   # claude_incus_sandbox_project_src
git log -p origin/main..             # review what Claude committed
git push
```

When the build needs a package that is not installed, Claude explains which package and why, and
asks before it runs `sudo apt-get install`. For a package the project always needs, have Claude
add it to the project's setup script, so that it can be installed again after a restore.

If git refuses to commit because no author is set, give the author on the command line
(`git -c user.name=... -c user.email=... commit`) or set it in the repository (`git config
user.name ...`), which is stored in `/workspace` and survives a restore.

## 3. Example: build for another OS in a build container

When the project needs another distribution or release (an older toolchain, a Debian package),
Claude creates a build container in its own Incus project. No `sudo` is needed.

> Build the Debian 12 package of myproject in a build container.

What Claude runs, roughly:

```bash
incus launch images:debian/12 build-deb12
# apt in the container goes through the same proxy and allowlist as work-vm
incus exec build-deb12 -- sh -c 'cat > /etc/apt/apt.conf.d/99proxy <<EOF
Acquire::http::Proxy "http://10.10.130.1:8888";
Acquire::https::Proxy "http://10.10.130.1:8888";
EOF'
incus exec build-deb12 -- apt-get update
incus exec build-deb12 -- apt-get install -y build-essential devscripts
incus file push -r /workspace/myproject build-deb12/root/
incus exec build-deb12 -- sh -c 'cd /root/myproject && dpkg-buildpackage -us -uc -b'
incus file pull build-deb12/root/myproject_1.0_amd64.deb /workspace/myproject/out/
incus delete --force build-deb12       # when it is no longer needed
```

Points to know:

- The containers are unprivileged and cannot mount work-vm's files; copy sources in and results
  out with `incus file push` / `pull` (or a disk device).
- Ask Claude to keep these steps in a script in the project, so that the container can be
  rebuilt the same way.
- `incus list` in work-vm shows only Claude's own containers. Delete old ones from time to
  time; they use work-vm's disk.

## 4. Example: heavy builds in a build VM and on `/build`

Some builds do not run in an unprivileged container (they need `mknod`, mounts or binfmt, as
Isar or sbuild do) or handle many small files (bitbake). For those:

1. Give work-vm a fast build disk (on the host, in `group_vars/all.yml`, then run the playbook):

   ```yaml
   claude_incus_sandbox_work_data_size: "200GiB"
   ```

   It is mounted at `/build`. `/workspace` is a folder shared with the host (virtiofs) and is
   slow for many small files. `/build` is not safe against power loss with the default options;
   keep only what can be rebuilt there.

2. Claude creates a VM instead of a container:

   ```bash
   incus launch images:debian/12 build-isar --vm -d root,size=100GiB
   # if its root file system does not use the whole disk, grow it (resize2fs on the root partition)
   incus exec build-isar -- df -h /
   ```

   This needs nested virtualization (`/dev/kvm` in work-vm). If `incus launch --vm` fails because
   of it, Claude tells you; enable nested virtualization on the host.

   The Incus inside work-vm keeps its containers and VMs in a `dir` storage pool on work-vm's
   root disk, not on `/build`. The disk of a build VM therefore takes space from
   `claude_incus_sandbox_work_disk_size`: with a 40GiB root disk, a VM with `size=100GiB` fills
   it up as soon as the build writes that much. Choose the size within the free space of work-vm,
   or enlarge `claude_incus_sandbox_work_disk_size` first (section 7).

3. Keep the sources in `/workspace` (so you can review them on the host). Put the build
   directory on `/build` when the build runs in work-vm; a build inside the build VM writes to
   the VM's disk, i.e. to work-vm's root disk.

4. `scripts/restore-baseline.sh` restores work-vm's root disk, so it deletes the build containers
   and VMs created since the snapshot, together with the build output inside them. Copy results
   you need to `/workspace` or `/build`, and keep the steps that create the VM in a script in the
   project, so that it can be created again.

## 5. Example: test a kernel module in test-vm

test-vm is a VM that can be broken freely: a kernel panic, a bad module or a wrong `rm -rf` only
affects it, and `ssh testctl reset` brings back its clean state. It has no network except SSH from
work-vm, so nothing in it can reach the Internet or your LAN.

> Build the `mydrv` module for test-vm's kernel, load it there and check dmesg.

### 5.1 Start a clean test-vm

```bash
ssh testctl reset       # restore the clean snapshot and start
ssh testctl status      # state, automatic stop time, attached USB devices
ssh test-vm uname -r    # e.g. 6.8.0-90-generic
```

Use `reset` before each new test. `start` keeps the state of the last stop, e.g. to collect
results after an automatic stop.

### 5.2 Build for its kernel

test-vm cannot download anything, so the module is built in work-vm or in a build container with
the same release as test-vm (`claude_incus_sandbox_test_image_alias`, `ubuntu/24.04` by default),
with the headers of test-vm's kernel:

```bash
KVER=$(ssh test-vm uname -r)            # e.g. 6.8.0-90-generic
incus launch images:ubuntu/24.04 build-tvm
# write 99proxy as in section 3, then:
incus exec build-tvm -- apt-get update
incus exec build-tvm -- apt-get install -y build-essential "linux-headers-$KVER"
incus file push -r /workspace/mydrv build-tvm/root/
incus exec build-tvm -- make -C "/lib/modules/$KVER/build" M=/root/mydrv modules
incus file pull build-tvm/root/mydrv/mydrv.ko /workspace/mydrv/out/
```

test-vm's kernel does not change: `reset` always returns to the `clean` snapshot, which keeps the
kernel of the day test-vm was created. The archive's package index moves on to newer kernels,
so after some weeks `linux-headers-$KVER` may no longer be found (`Unable to locate package`).
Then either:

- install a current kernel in test-vm: download `linux-image-*`, `linux-modules-*` (and
  `linux-modules-extra-*` if needed) of the newest version in the container with
  `apt-get download`, copy them to test-vm, install them with `dpkg -i`, reboot
  (`ssh testctl restart`), and build for that kernel. This is lost at the next `reset`; or
- have the user recreate test-vm on the host (`incus --project claude-sandbox delete --force
  test-vm`, then run the playbook), which takes a new `clean` snapshot with the current kernel.

Packages that test-vm itself needs (e.g. a test tool) are fetched in work-vm or a container with
`apt-get download` and copied over.

### 5.3 Load and check

```bash
scp /workspace/mydrv/out/mydrv.ko test-vm:
ssh test-vm 'sudo insmod mydrv.ko && sudo dmesg | tail -n 50'
```

If test-vm hangs or does not boot after installing a kernel, `ssh testctl log` shows the console
log, and `ssh testctl reset` starts again from the clean state.

### 5.4 With a real USB device

1. Find the device's ID on the host (`lsusb`, e.g. `1234:abcd`) and allow it, then run the playbook:

   ```yaml
   claude_incus_sandbox_test_usb_devices:
     - {vid: "1234", pid: "abcd", name: "USB audio interface"}
   ```

2. Claude passes it to test-vm and takes it back:

   ```bash
   ssh testctl usb-list                # allowed devices: present? attached?
   ssh testctl attach-usb 1234:abcd
   ssh test-vm lsusb
   ...
   ssh testctl detach-usb 1234:abcd    # also done by stop and reset
   ```

   While the device is attached, the host cannot use it. USB passthrough adds some latency, so
   timing-sensitive results (e.g. audio dropouts of a few ms) may differ from the real host.

### 5.5 Long tests

test-vm stops automatically `claude_incus_sandbox_test_default_hours` (4) hours after `start` /
`reset`. For a longer test, Claude explains why and asks you to approve:

```bash
ssh testctl extend 24
```

Long tests should run detached inside test-vm and write their results to its disk, so that they
survive the end of the Claude session and an automatic stop:

```bash
ssh test-vm 'sudo systemd-run --unit=aging /home/dev/aging-test.sh /home/dev/results'
```

### 5.6 Finish

```bash
mkdir -p /workspace/mydrv/results
scp test-vm:results/* /workspace/mydrv/results/
ssh test-vm 'sudo dmesg' > /workspace/mydrv/results/dmesg.txt
ssh testctl stop
incus delete --force build-tvm
```

Ask Claude to keep the results it needs in the project before it stops test-vm; the next `reset`
discards everything inside test-vm.

## 6. Example: diagnose a problem of the host

When a device misbehaves on the host itself (not in test-vm), Claude can read host diagnostics
without any access to the rest of the host:

> The front USB ports of this machine stopped working after the last boot. Find out why.

```bash
ssh hostdiag                 # list of diagnostics
ssh hostdiag boots
ssh hostdiag dmesg -1        # kernel log of the previous boot
ssh hostdiag usb
ssh hostdiag iommu
```

hostdiag shows only read-only, hardware-related information (no files, no user journal, no
serial numbers). When Claude needs more, it tells you which command to run on the host and why;
you decide whether to run it and what to paste back.

## 7. When the work needs a change of the environment

Claude cannot change the environment itself. When a connection is refused, or the VM is too
small, Claude names the variable, its current and new value, and the reason:

> `https://example.org/...` is refused by the proxy (403). The build downloads its toolchain
> from there. To allow it, add `'^example\.org$'` to `claude_incus_sandbox_allowed_domains`.

You decide. Every allowed domain can also receive data, so keep the list short; do not allow
general-purpose storage (S3, GCS, paste sites). To apply a change:

```bash
$EDITOR group_vars/all.yml                     # or envs/<name>.yml
ansible-playbook -i inventory.yml site.yml -K  # add -e @envs/<name>.yml for that environment
```

- The new values also appear in the table of `/etc/claude-code/CLAUDE.md`, so Claude sees them in
  the next session.
- Disks can only grow. If a VM does not see more memory or disk, restart it; restarting work-vm
  ends the Claude session.

## 8. Cleaning up and restoring

| What | How |
| --- | --- |
| A build container or VM | Claude: `incus delete --force build-<name>` |
| test-vm after a test | Claude: `ssh testctl stop` (it also stops at the deadline) |
| Everything done with `sudo` in work-vm | Host: `./scripts/restore-baseline.sh` (keeps `/workspace`, `~/.claude`, `/build`; deletes the build containers and VMs, which are on work-vm's root disk) |
| Claude's memory | Review it on the host in `<state dir>/claude-home/projects/`; delete what is wrong |

Memory is writable by Claude and can be poisoned by text it read. Look at it from time to time,
especially after work with untrusted input.

## 9. Common problems

| Symptom | Cause and fix |
| --- | --- |
| `apt-get` in a build container cannot connect | The proxy is not set in the container (section 3) |
| `403` / `CONNECT` refused | The domain is not allowed: decide whether to add it (section 7). Claude does not work around it |
| `apt-get` in test-vm fails | test-vm has no network: download in work-vm and `scp` the packages |
| `incus launch --vm` fails | No `/dev/kvm` in work-vm: nested virtualization is off on the host |
| A package Claude installed is gone | `restore-baseline.sh` reverted it: put it in the project's setup script |
| Build containers or VMs are gone | `restore-baseline.sh` restored work-vm's root disk, where they are (section 4): create them again from the project's script |
| "Always allow" does not stick | On purpose: only the managed permission rules apply |
| test-vm stopped in the middle of a test | Automatic stop: `ssh testctl status` shows the reason; `start` keeps the state, `extend` for long tests |
