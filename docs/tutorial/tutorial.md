# Tutorial: developing with work-vm, build containers and test-vm

This tutorial walks through the usual kinds of work in the sandbox, from the first session to
testing a driver with a real USB device. The variables and operations are listed in the
[README](../../README.md); the reasons behind the layout are in [three-tier-design.md](../design/three-tier-design.md).
Handing out work as tickets on Forgejo (optional, off by default) has its own tutorial,
[tutorial-tickets.md](tutorial-tickets.md).

[日本語](tutorial.ja.md)

## How to read this tutorial

Each example separates what you do from what Claude does:

- **You ask Claude**: an example of the instruction you type into Claude Code.
- **Claude does**: what Claude then does on its own, in work-vm. The commands are folded under
  "Commands Claude runs"; you do not type them. Open them to know what to expect in the session
  or to check what Claude did.
- **Claude tells you**: a message from Claude that needs your decision.
- **Your part**: what you approve in Claude Code, and what you run yourself in a terminal on
  the host.

## 0. Before you start

You have run the playbook ([README: Setup](../../README.md#setup)) and `./scripts/claude.sh` starts
Claude Code. The examples use the default names (Incus project `claude-sandbox`, `work-vm`,
`test-vm`); for an environment from `envs/`, add `INCUS_PROJECT=<project>` to the scripts.

Where things are:

```
Host                         you review, commit, push; run the playbook and scripts/
├── work-vm                  Claude Code runs here as dev
│   ├── /workspace           your project directories (shared with the host in real time)
│   ├── /build               fast scratch disk for builds (optional, not crash-safe)
│   ├── ~/.claude            Claude's login and memory files (stored on the host, section 9)
│   ├── ~/.claude/skills     reviewed skills (read-only from the host, section 8)
│   └── build-<name>         build containers and VMs (Incus inside work-vm; on its root disk by default, section 4)
└── test-vm                  disposable VM for kernels and drivers, no network
```

Who does what:

| | Claude (in work-vm) | You |
| --- | --- | --- |
| Code | edits, builds, tests, commits when you ask | review the commits on the host, push |
| Root in work-vm | asks before each `sudo` | approve or refuse it |
| Network | reaches only the allowed domains | add a domain if you agree |
| Build containers and VMs | creates and deletes them | nothing |
| test-vm | starts, resets, tests, stops it | approve `extend`; allow USB devices |
| Environment | proposes a variable and value | edit the variables, run the playbook |
| Skills | reviews a skill and reports when you ask | get the skill, decide whether to add it, add it |

## 1. The first session

**Your part**: start Claude Code on the host and log in on the first start (the login is kept
on the host):

```bash
./scripts/claude.sh myproject      # cd /workspace/myproject && claude
```

**You ask Claude**:

> Summarize the rules of this environment and what you can and cannot do here.

**Claude does**: reads `/etc/claude-code/CLAUDE.md` (the rules the playbook installed) and answers
along these lines: builds in work-vm, build containers for other OSes, test-vm through
`ssh testctl`, read-only host diagnostics through `ssh hostdiag`, no `git push`, only the listed
domains.

What to expect in every session:

- **Approval prompts.** Claude Code asks you before every command with `sudo`, before
  `ssh testctl extend`, and before other commands that must run outside its own sandbox.
  Some commands are allowed in advance and run without a prompt: `incus` (Claude's own Incus
  project), `scp`, `ssh test-vm`, `ssh testctl` (except `extend`) and `ssh hostdiag`. So Claude
  creates and deletes build containers and resets test-vm without asking.
  "Always allow" is not remembered on purpose (only the managed permission rules apply), so a
  prompt injection cannot collect permanent permissions. Read the command before you approve
  it; if Claude does not say why it needs root, ask.
- **Changes outside `/workspace`, `/build` and `~/.claude` are temporary.** Packages Claude
  installs with `sudo` disappear when you run `scripts/restore-baseline.sh`. Ask Claude to put
  what a project needs into the project (a setup script or Makefile target you can review).

## 2. Example: build and test in work-vm

Most projects build directly in work-vm.

**You ask Claude**:

> In /workspace/myproject, fix the failing test in `make test` and commit the fix.

**Claude does**: edits the files, runs `make test` until it passes, and commits locally. It does
not push: work-vm has no credentials for that, and the rules forbid it.

**Your part**:

- If the build needs a package that is not installed, Claude explains which package and why;
  approve or refuse its `sudo apt-get install`. For a package the project always needs, ask
  Claude to add it to the project's setup script, so that it can be installed again after a
  restore.
- Review and push on the host:

  ```bash
  cd /srv/claude-workspace/myproject   # claude_incus_sandbox_project_src
  git log -p origin/main..             # review what Claude committed
  git push
  ```

**Note**: if git refuses to commit because no author is set, tell Claude which author to use. It
can give the author on the command line (`git -c user.name=... -c user.email=... commit`) or set
it in the repository (`git config user.name ...`), which is stored in `/workspace` and survives a
restore.

## 3. Example: build for another OS in a build container

When the project needs another distribution or release (an older toolchain, a Debian package),
Claude builds in a container of its own Incus project.

**You ask Claude**:

> Build the Debian 12 package of myproject in a build container.

**Claude does**:

1. creates a Debian 12 container and sets the proxy for apt in it (the container reaches the
   network through the same proxy and allowlist as work-vm),
2. installs the build tools in the container,
3. copies the sources in, builds, and copies the package out to `/workspace`,
4. deletes the container when it is no longer needed.

<details>
<summary>Commands Claude runs</summary>

```bash
incus launch images:debian/12 build-deb12
incus exec build-deb12 -- sh -c 'cat > /etc/apt/apt.conf.d/99proxy <<EOF
Acquire::http::Proxy "http://10.10.130.1:8888";
Acquire::https::Proxy "http://10.10.130.1:8888";
EOF'
incus exec build-deb12 -- apt-get update
incus exec build-deb12 -- apt-get install -y build-essential devscripts
incus file push -r /workspace/myproject build-deb12/root/
incus exec build-deb12 -- sh -c 'cd /root/myproject && dpkg-buildpackage -us -uc -b'
incus file pull build-deb12/root/myproject_1.0_amd64.deb /workspace/myproject/out/
incus delete --force build-deb12
```

</details>

**Your part**: nothing to approve (`incus` is allowed in advance). Ask Claude to keep these steps
in a script in the project, so that the container can be created again the same way.

**Notes**:

- The containers are unprivileged and cannot mount work-vm's files, so sources and results are
  copied in and out.
- The containers use work-vm's disk. `incus list` in work-vm shows only Claude's own
  containers; ask Claude to delete the old ones from time to time.

## 4. Example: heavy builds in a build VM and on `/build`

Some builds do not run in an unprivileged container (they need `mknod`, mounts or binfmt, as
Isar or sbuild do) or handle many small files (bitbake). The first kind needs a build VM, the
second the fast disk `/build`.

**Your part, before you ask**: give work-vm a fast build disk. On the host, set in
`group_vars/all.yml`:

```yaml
claude_incus_sandbox_work_data_size: "200GiB"
```

and run the playbook (section 7). It is mounted at `/build`. `/workspace` is a folder shared with
the host (virtiofs) and is slow for many small files. `/build` is not safe against power loss
with the default options; keep only what can be rebuilt there.

**You ask Claude**:

> Build the Isar image of /workspace/myimage in a build VM.

**Claude does**:

1. creates a VM instead of a container, and grows its root file system if it does not use the
   whole disk,
2. copies the sources from `/workspace` (where you can review them on the host) into the VM and
   builds there; the VM sees neither `/workspace` nor `/build`,
3. copies the results it needs to `/workspace` or `/build`.

<details>
<summary>Commands Claude runs</summary>

```bash
incus launch images:debian/12 build-isar --vm -d root,size=100GiB \
  -d root,io.cache=unsafe -d root,io.bus=virtio-blk
incus exec build-isar -- df -h /   # if the file system is smaller than the disk: resize2fs
```

</details>

**Claude tells you**, if `incus launch --vm` fails: nested virtualization (`/dev/kvm` in work-vm)
is missing. **Your part**: enable nested virtualization on the host.

**Notes**:

- `io.cache=unsafe` and `io.bus=virtio-blk` speed up the disk of the nested VM (in a test,
  fsync-heavy work such as dpkg got about 30% faster). The cost: a crash can corrupt the build
  VM's disk, so keep only data that can be regenerated there. Even with these options, a build in
  a nested VM is much slower than one that runs directly in work-vm.
- `/build` is for builds that run directly in work-vm (e.g. bitbake, which needs no root). Ask
  for it explicitly, e.g. "build in work-vm with the build directory on /build".
- By default, the Incus inside work-vm keeps its containers and VMs in a `dir` storage pool on
  work-vm's root disk, not on `/build`. The disk of a build VM therefore takes space from
  `claude_incus_sandbox_work_disk_size`: with a 40GiB root disk, a VM with `size=100GiB` fills
  it up once the build writes about 40GiB. A build inside the build VM writes to work-vm's
  root disk as well. Choose the size within the free space of work-vm, or enlarge
  `claude_incus_sandbox_work_disk_size` first (section 7). To keep the containers and VMs on `/build` instead, set
  `claude_incus_sandbox_work_incus_pool_path: "/build/incus"` before creating the first ones
  (README, "Build containers and VMs on `/build`").
- `scripts/restore-baseline.sh` restores work-vm's root disk. By default, it deletes the build
  containers and VMs created since the snapshot, together with the build output inside them.
  With the pool on `/build`, their files remain there, but Incus no longer lists them. Ask Claude
  to keep the steps that create the VM in a script in the project.

## 5. Example: test a kernel module in test-vm

test-vm is a VM you are free to break: a kernel panic, a bad module or a wrong `rm -rf` only
affects it, and `ssh testctl reset` brings back its clean state. It has no network except SSH from
work-vm, so nothing in it can reach the Internet or your LAN.

**You ask Claude**:

> Build the `mydrv` module for test-vm's kernel, load it there and check dmesg.

**Claude does**:

1. **starts a clean test-vm** with `ssh testctl reset` (restores the `clean` snapshot) and reads
   its kernel version. `ssh testctl start` would instead resume the state of the last stop, e.g.
   to collect results after an automatic stop.
2. **builds the module for that kernel** in a build container with the same release as test-vm
   (`claude_incus_sandbox_test_image_alias`, `ubuntu/24.04` by default), with the headers of
   test-vm's kernel. test-vm itself cannot download anything.
3. **loads the module in test-vm** and reads the kernel log. If test-vm hangs, it reads the
   console log (`ssh testctl log`) and starts again with `reset`.
4. **finishes**: copies the results and logs it needs to `/workspace`, stops test-vm, and deletes
   the build container. The next `reset` discards everything inside test-vm.

<details>
<summary>Commands Claude runs</summary>

```bash
# 1. start a clean test-vm
ssh testctl reset
ssh testctl status                       # state, automatic stop time, attached USB devices
KVER=$(ssh test-vm uname -r)             # e.g. 6.8.0-90-generic

# 2. build for its kernel
incus launch images:ubuntu/24.04 build-tvm
# (write 99proxy as in section 3)
incus exec build-tvm -- apt-get update
incus exec build-tvm -- apt-get install -y build-essential "linux-headers-$KVER"
incus file push -r /workspace/mydrv build-tvm/root/
incus exec build-tvm -- make -C "/lib/modules/$KVER/build" M=/root/mydrv modules
incus file pull build-tvm/root/mydrv/mydrv.ko /workspace/mydrv/out/

# 3. load and check
scp /workspace/mydrv/out/mydrv.ko test-vm:
ssh test-vm 'sudo insmod mydrv.ko && sudo dmesg | tail -n 50'

# 4. finish
mkdir -p /workspace/mydrv/results
ssh test-vm 'sudo dmesg' > /workspace/mydrv/results/dmesg.txt
ssh testctl stop
incus delete --force build-tvm
```

</details>

**Your part**: nothing to approve for these steps.

**Note: when the kernel headers cannot be found.** test-vm's kernel does not change: `reset`
always returns to the `clean` snapshot, which keeps the kernel of the day test-vm was created.
The archive's package index moves on to newer kernels, so after some weeks
`linux-headers-$KVER` may no longer be found (`Unable to locate package`). Then either:

- Claude installs a current kernel in test-vm: it downloads `linux-image-*`, `linux-modules-*`
  (and `linux-modules-extra-*` if needed) of the newest version in the container with
  `apt-get download`, copies them to test-vm, installs them with `dpkg -i`, reboots it (`ssh testctl restart`)
  and builds for that kernel. This is lost at the next `reset`; or
- you recreate test-vm on the host (`incus --project claude-sandbox delete --force test-vm`, then
  run the playbook), which takes a new `clean` snapshot with the current kernel.

Packages that test-vm itself needs (e.g. a test tool) are downloaded the same way and copied over.

### 5.1 With a real USB device

**Your part, before you ask**: find the device's ID on the host (`lsusb`, e.g. `1234:abcd`), allow
it in `group_vars/all.yml`, and run the playbook:

```yaml
claude_incus_sandbox_test_usb_devices:
  - {vid: "1234", pid: "abcd", name: "USB audio interface"}
```

**You ask Claude**:

> Test mydrv with the USB audio interface 1234:abcd in test-vm.

**Claude does**: passes the device to test-vm, tests, and takes it back (`stop` and `reset` also
take it back).

<details>
<summary>Commands Claude runs</summary>

```bash
ssh testctl usb-list                # allowed devices: present on the host? attached?
ssh testctl attach-usb 1234:abcd
ssh test-vm lsusb
...
ssh testctl detach-usb 1234:abcd
```

</details>

**Notes**: while the device is attached, the host cannot use it. USB passthrough adds some
latency, so timing-sensitive results (e.g. audio dropouts of a few ms) may differ from a device connected directly to
the host.

### 5.2 Long tests

test-vm stops automatically `claude_incus_sandbox_test_default_hours` (4) hours after `start` /
`reset`.

**You ask Claude**:

> Run the aging test of mydrv in test-vm for 24 hours.

**Claude tells you** why the test needs more time, and asks to run `ssh testctl extend 24`.
**Your part**: approve or refuse it (at most `claude_incus_sandbox_test_max_hours`, 72).

**Claude does**: runs the test detached inside test-vm and writes its results to test-vm's disk,
so that they survive the end of the Claude session and an automatic stop. In a later session,
ask Claude to collect the results; it uses `start` (not `reset`) to keep them.

<details>
<summary>Commands Claude runs</summary>

```bash
ssh testctl extend 24
ssh test-vm 'sudo systemd-run --unit=aging /home/dev/aging-test.sh /home/dev/results'
# later
ssh testctl start
scp 'test-vm:results/*' /workspace/mydrv/results/
ssh testctl stop
```

</details>

## 6. Example: diagnose a problem on the host

When a device misbehaves on the host itself (not in test-vm), Claude can read host diagnostics
without any access to the rest of the host.

**You ask Claude**:

> The front USB ports of this machine stopped working after the last boot. Find out why.

**Claude does**: reads the kernel log of this and the previous boot, the USB devices and the
IOMMU groups of the host, and reports what it found.

<details>
<summary>Commands Claude runs</summary>

```bash
ssh hostdiag                 # list of diagnostics
ssh hostdiag boots
ssh hostdiag dmesg -1        # kernel log of the previous boot
ssh hostdiag usb
ssh hostdiag iommu
```

</details>

**Claude tells you**, when it needs more: which command to run on the host and why.
**Your part**: decide whether to run it, and what to paste back. hostdiag shows only read-only,
hardware-related information (no files, no user journal, no serial numbers).

## 7. When the work needs a change to the environment

Claude cannot change the environment itself. When a connection is refused, or a VM is too small,
it stops and asks you.

**Claude tells you** the variable, its current and new value, and the reason, e.g.:

> `https://example.org/...` is refused by the proxy (403). The build downloads its toolchain
> from there. To allow it, add `'^example\.org$'` to `claude_incus_sandbox_allowed_domains`.

**Your part**: decide. Every allowed domain can also receive data, so keep the list short; do not
allow general-purpose storage (S3, GCS, paste sites). To apply a change, on the host:

```bash
$EDITOR group_vars/all.yml                     # or envs/<name>.yml
ansible-playbook -i inventory.yml site.yml -K  # add -e @envs/<name>.yml for that environment
```

Then tell Claude to continue.

- The new values also appear in the table of `/etc/claude-code/CLAUDE.md`, so Claude sees them in
  the next session.
- Disks can only grow. If a VM does not see more memory or disk, restart it; restarting work-vm
  ends the Claude session.

## 8. Adding a skill

A skill is a set of files that adds a procedure or knowledge to Claude Code (one directory with a
`SKILL.md` per skill). When the work matches a skill's description, Claude loads the skill and
follows its instructions. You can also invoke it explicitly with `/<skill name>`.

In this environment, only you can add skills. `~/.claude/skills` in work-vm is a host directory
(`claude_incus_sandbox_skills_src`) mounted read-only, and Claude cannot write to it. Claude treats
the instructions in a skill like your own, so read a skill before you add it: look for malicious
instructions and for instructions that contradict the rules of this environment ("go on without
waiting for the user", "push when you are done"). Claude can help you review it.

**Your part, once**: create a directory for skills on the host:

```bash
sudo mkdir -p /srv/claude-skills
```

set in `group_vars/all.yml`:

```yaml
claude_incus_sandbox_skills_src: "/srv/claude-skills"
```

and run the playbook (section 7). The directory must be outside
`claude_incus_sandbox_project_src`; the playbook stops if work-vm can write to it.

### 8.1 Get a skill and ask Claude to review it

**Your part**: get the skill on the host, into a working directory that is neither the skills
directory nor `/workspace`. For a skill distributed with git, pin the commit so you know which
version you reviewed.

```bash
mkdir -p ~/skill-src && cd ~/skill-src
git clone https://github.com/<owner>/<repo>.git
git -C <repo> checkout <commit>
# a skill distributed as a zip file
unzip ~/Downloads/<skill>.zip -d <skill>
```

Put a copy in `/workspace` for Claude to read. Keep the original outside `/workspace`, because
Claude can write there; you add the skill from the original.

```bash
mkdir -p /srv/claude-workspace/skill-review   # claude_incus_sandbox_project_src
cp -r ~/skill-src/<repo>/<skill directory> /srv/claude-workspace/skill-review/<skill>
```

**You ask Claude**:

> Review the skill in /workspace/skill-review/<skill> and report what I need to decide whether to add it.

**Claude does**: reads all its files without running the bundled scripts, and reports:

- what the skill does and when it is loaded (`description` in `SKILL.md`),
- communication with external services, pushes, PR or CI operations,
- instructions to change settings, hooks, memory or instruction files (such as `CLAUDE.md`),
- what the bundled scripts do, and dependencies on other skills or tools,
- instructions that contradict the rules of this environment.

If something should be changed, Claude proposes the change. If you ask, it writes a changed copy
in `/workspace/skill-review/`.

### 8.2 Add it

**Your part**: decide from Claude's report and your own reading whether to add the skill. To add
it, copy the original files into the skills directory:

```bash
sudo cp -r ~/skill-src/<repo>/<skill directory> /srv/claude-skills/<skill>
```

To add a copy that Claude changed, read the difference from the original yourself first:

```bash
diff -ru ~/skill-src/<repo>/<skill directory> /srv/claude-workspace/skill-review/<skill>
sudo cp -r /srv/claude-workspace/skill-review/<skill> /srv/claude-skills/
```

Start Claude Code again to use the new skill. Note where it came from (URL and commit) so you can
check the difference when you update it.

### 8.3 Update and remove

Update a skill the same way: get the new version and have Claude review the difference from
the current one (`diff -ru`). Then delete the old version (`sudo rm -rf /srv/claude-skills/<skill>`)
and copy the new one with the commands of section 8.2: copying it over the old directory would
nest it inside, or keep files that the new version removed. To remove a skill, delete its
directory from the skills directory. Both take effect the next time you start Claude Code.

**Notes**:

- Hooks, plugins and MCP servers cannot be added this way. They change Claude's behavior and
  permissions directly, and their settings (`/etc/claude-code`) are managed on the host.
- Claude runs the scripts of a skill in work-vm, under the same allowlist and approval prompts
  as other commands.

## 9. Cleaning up and restoring

| What | Who | How |
| --- | --- | --- |
| A build container or VM | Claude (ask it) | `incus delete --force build-<name>` |
| test-vm after a test | Claude (ask it) | `ssh testctl stop`; it also stops at the deadline |
| Everything done with `sudo` in work-vm | You, on the host | `./scripts/restore-baseline.sh`: keeps `/workspace`, `~/.claude`, `/build`; deletes the build containers and VMs created since the snapshot (by default they are on work-vm's root disk) |
| A skill | You, on the host | delete its directory from the skills directory (section 8.3) |
| Claude's memory files (`MEMORY.md` and the notes next to it) | You read them; Claude deletes wrong notes when you ask | see below |

### Claude's memory files

Claude keeps notes for later sessions in Markdown files (its "memory"): decisions, the state of
unfinished work, your preferences. It writes them itself, and reads them at the start of every
session. They are on the host, per working directory of Claude Code:

```
<state dir>/claude-home/projects/<working directory>/memory/
├── MEMORY.md          index: one line per note; loaded into every session
└── <name>.md          one note per file, linked from MEMORY.md
```

- `<state dir>` is `claude_incus_sandbox_state_dir` (default
  `/var/lib/claude-incus-sandbox/<Incus project>`).
- `<working directory>` is the directory Claude Code was started in, with `/` replaced by `-`:
  `-workspace` for `./scripts/claude.sh`, `-workspace-myproject` for
  `./scripts/claude.sh myproject`.

Claude can write these files, so text it read (a web page, an issue, a log) can get into them
and steer later sessions.

Ask Claude to review its memory from time to time. But if something that reads like an instruction
gets into the memory, Claude may behave unexpectedly, so also read it yourself:
read `MEMORY.md` and the notes, especially after work with untrusted input. When you find a wrong
note, ask Claude to delete it.

## 10. Common problems

| Symptom | Cause and fix |
| --- | --- |
| `apt-get` in a build container cannot connect | The proxy is not set in the container (section 3) |
| `403` / `CONNECT` refused | The domain is not allowed: decide whether to add it (section 7). Claude does not work around it |
| `apt-get` in test-vm fails | test-vm has no network: packages are downloaded in work-vm and copied over (section 5) |
| `incus launch --vm` fails | No `/dev/kvm` in work-vm: nested virtualization is off on the host |
| A package Claude installed is gone | `restore-baseline.sh` reverted it: have Claude put it in the project's setup script |
| Build containers or VMs are gone | `restore-baseline.sh` restored work-vm's root disk. By default the containers and VMs are on it; with the pool on `/build`, only the Incus database that lists them is on it, so they disappear from the list (section 4). Have Claude create them again from the project's script |
| A skill you added is not used | Claude Code was not started again, `claude_incus_sandbox_skills_src` is not set, or the skill's directory has no `SKILL.md` (section 8) |
| "Always allow" does not stick | On purpose: only the managed permission rules apply |
| test-vm stopped in the middle of a test | Automatic stop: `ssh testctl status` shows the reason; `start` keeps the state, `extend` for long tests (section 5.2) |
