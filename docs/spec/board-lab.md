# Specification: the embedded board lab (board-lab)

The Japanese version is `board-lab.ja.md`. The setup is in
[../reference/board-lab.md](../reference/board-lab.md).

An optional extension of the [three-tier sandbox](three-tier.md), off by default. It covers the part of a board lab (test-vm and a Raspberry Pi that debug an embedded board) that
this playbook provides. The Pi itself (e.g. a KVM over IP such as PiKVM, serial, capture) is set up
outside the playbook.

## Layout

```
host
├── sshd-claude
│     testctl  forced command claude-testctl   test-vm operations and board power
│                └── power script (the user's; credentials only on the host) ──> power switch that the host reaches (A)
├── work bridge
│     └── work-vm ── ssh pi-board-lab (ProxyJump test-vm) ──┐
├── test bridge (no egress)                                  │
│     └── test-vm ───────────────────────────────────────────┘
│           └── USB-Ethernet adapter (passed with attach-usb)
│                 └── board-lab network (dedicated; connected to nothing else)
│                       ├── Pi          HDMI capture, USB gadget, serial
│                       ├── board       powered from an outlet of the switch (A) or of the PDU (B)
│                       └── PDU (B)     switched by Claude from test-vm
└── USB-Ethernet adapter (host USB; the host holds it when it is not attached)
```

- The only path to the Pi and the board is SSH through test-vm.
- test-vm has no egress. Neither the Pi nor the board can reach outside.
- The power of the boards: (A) a switch that the host reaches, operated by testctl, or (B) a PDU
  on the board-lab network, operated by Claude (section 5).

## Assumptions

- The Pi's Wi-Fi is off. Its wired port is cabled to the USB-Ethernet adapter only, never to
  another LAN.
- The Pi has no default gateway.
- Claude is root in test-vm. Restrictions inside test-vm (such as PermitOpen of its sshd) are not a
  boundary. The boundary is the cabling and the ACL of the test bridge.

## 1. SSH from work-vm to the Pi

An entry of the existing `claude_incus_sandbox_ssh_hosts` may set `via: test-vm`.

```yaml
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.170.2, port: 22, user: pi,
     identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
```

- For such an entry the playbook writes `ProxyJump test-vm` instead of the ProxyCommand through
  tinyproxy.
- It is not added to the allowlist (`allowed_domains`), because it does not go through tinyproxy.
- The `ssh <alias> *` rule of the managed settings and the ssh / scp guards work unchanged.
  ProxyJump is in ssh_config, so `-J` on the command line stays refused.
- The Pi's host key stays pinned in `~/.ssh/known_hosts`.
- The sshd of test-vm allows TCP forwarding by default on Ubuntu; it is not changed.

## 2. A hint when test-vm is stopped

The connection to `Host test-vm` goes through a small script, `claude-test-vm-connect`
(/usr/local/bin of work-vm).

```
Host test-vm
  ProxyCommand /usr/local/bin/claude-test-vm-connect %h %p
```

- It relays with `nc`. Only when nc reports a failed connect does it print the output of
  `ssh testctl status` to standard error.
- It does not probe port 22 first: the sshd of test-vm (OpenSSH 10) counts connections without
  authentication against the source (PerSourcePenalties), so a burst of scp could get work-vm
  refused.
- `ssh pi-board-lab` goes through test-vm too, so it shows the same hint. A stopped test-vm is not
  mistaken for a broken Pi or board.

## 3. The USB-Ethernet adapter of test-vm

### Address

The variable `claude_incus_sandbox_test_links` gives the MAC address of the adapter and its
address. The default is empty and changes nothing.

```yaml
claude_incus_sandbox_test_links:
  - {mac: "00:11:22:33:44:55", address: 10.10.170.1/24}
```

- The values go into the testctl configuration (`/etc/claude-incus-sandbox/<project>.conf`) as
  `LINK=<mac> <address>`.
- After `start`, `reset` and `attach-usb`, testctl writes a netplan file
  (`/etc/netplan/60-claude-test-links.yaml`) into test-vm with `incus file push` and runs
  `netplan generate` and `networkctl reload`. It matches the MAC and sets the address only: no
  gateway, no DNS. The link is optional at boot.
- Not `netplan apply`: it left test-vm's own link on the test bridge without an address.
- umask 077 applies only to writing the file: systemd-networkd runs as systemd-network and must
  read the files that `netplan generate` makes.
- The file survives a reboot inside test-vm (`restart`). `reset` removes it, and testctl writes it
  again.
- The file is not put into the `clean` snapshot. 05_test_vm.yml does not touch test-vm
  after the first provisioning, and retaking `clean` would discard the stopped state that `start`
  resumes.

### Attaching automatically

An entry of `claude_incus_sandbox_test_usb_devices` may set `attach: auto`.

- After `ssh testctl start` and `reset`, testctl attaches the `attach: auto` devices.
- If such a device is not on the host, or the host has more than one device with that ID (Incus
  would take any of them), it warns and goes on.
- `stop` still returns every USB device to the host.
- The playbook keeps the USB devices that testctl attached: the instance module sets the devices
  of test-vm exactly and would take the adapter away on every run.

## 4. Addresses of the board-lab network

Use a range of its own, not the one of the home or office LAN.

- Why: with the range of another LAN, a Pi left on that LAN or a mistyped address is hard to
  notice.
- It must not overlap the bridges of the playbook: work bridge `10.10.130.0/24`, test bridge
  `10.10.140.0/24`, and with the tickets `10.10.150.0/24` (Forgejo in a container) and
  `10.10.160.0/24` (VMs of the host runner).
- The playbook stops when a link overlaps the work or the test bridge: test-vm would send its
  answers to work-vm, or to its own bridge, through the adapter.
- The examples use `10.10.170.0/24`: test-vm `.1`, Pi `.2`, PDU `.3`, boards from `.10`.
- The range is a variable value; there is no default.

## 5. Board power

Two placements of the switch, for two kinds of lab:

| | (A) switch that the host reaches | (B) PDU on the board-lab network |
| --- | --- | --- |
| Who switches | testctl on the host, with the user's script | Claude, from test-vm |
| Outlets Claude can switch | the allowed ones only | all outlets of the PDU |
| Credentials of the switch | on the host only | known to Claude |
| Off when test-vm stops, resets or reaches its deadline | yes | no |
| Changes on the host | the script and its configuration | none |

(B) is for a PDU that powers nothing but the boards: then all of its outlets are the boards', and
there is nothing that Claude must not switch. A switch that also powers other devices belongs
to (A).

### (A) Commands

```
ssh testctl power-list                       outlets that may be operated, and their state
ssh testctl power <name> on|off|status
ssh testctl power <name> cycle [<seconds>]   off, a pause (1 to 60 s; default: the variable below), on
```

### (A) Variables

```yaml
# Script on the host. Empty: no power operations (default)
claude_incus_sandbox_test_power_command: ""
# Outlets that may be operated (names only; the script's own configuration maps them to outlets)
claude_incus_sandbox_test_power_outlets: []        # e.g. [{name: board1, desc: "the board under test"}]
claude_incus_sandbox_test_power_cycle_seconds: 5     # 1 to 60
```

### (A) Calling the host script

- testctl (root) runs `<command> <name> on|off|status`. `<name>` is always an allowed outlet.
- It runs the script only if root owns it and every directory above it, and nobody else can
  write them, on the configured path and where a symlink leads.
- Exit status 0 means success; anything else is a failure. `status` prints `on` or `off` as one
  line.
- It is killed after 30 seconds.
- testctl implements `cycle` as `off`, a pause, then `on`, so the script needs no `cycle` of its
  own. The pause can be given per call because boards differ in how long they must stay off;
  60 seconds at most, as testctl holds its lock meanwhile.
- Everything specific to the switch model (API, address, credentials) lives in the script and its
  own configuration. The playbook does not install a script; it only takes its path from a
  variable.
- Each operation is logged to the journal (`logger -t claude-testctl`: who, which outlet, result).

### (A) test-vm operations and board power

| Operation | Board power |
| --- | --- |
| `stop` | all outlets off |
| automatic stop at the deadline | off: the board should not keep running behind a stopped test-vm |
| `reset` | off: a new test starts with the board off |
| `start`, `restart` | unchanged |
| test-vm stopped by itself (poweroff inside, crash) | off, once, by the timer |

- `power on` and `cycle` need a running test-vm.
- If switching off fails, the test-vm operation still goes on, and `last stop` records the
  failure.

### (B) A PDU on the board-lab network

- The playbook has nothing for it: `claude_incus_sandbox_test_power_command` stays empty. Claude
  reaches the PDU from test-vm like any device on that network (`ssh test-vm curl ...`, or an
  entry with `via: test-vm` for a PDU with SSH).
- Moving the switching into test-vm (testctl pushing a script and running it there before a stop)
  is not done: it would put the credentials into test-vm anyway, and it could not switch off a
  test-vm that stopped by itself. With (B), switching off is the job of the session.

## 6. Updates of the Pi

The board-lab network has no egress, so the Pi cannot update itself there. The playbook does not
change this.

- A temporary link of the Pi to a network with Internet access, only for an update, is the
  simplest. Meanwhile a device where Claude has a shell reaches that network; keep it short.
- Alternatives not taken:
  - A permanent link with restricted commands for Claude: Claude is root on the Pi (needed to
    apply its configuration) and could undo any restriction there; the Pi would also reach the
    devices of that network.
  - An apt repository in test-vm: does not fit a Pi that runs another distribution (e.g. PiKVM
    OS on Arch Linux ARM), and collecting its packages in work-vm needs their mirrors in the
    allowlist.

## 7. From the host to the Pi

The user can reach the Pi's SSH and web UI from the host. The host relays through test-vm with
`incus exec`. The ACLs and the cabling stay as they are.

- When `claude_incus_sandbox_test_links` is not empty, the playbook installs a relay script on
  the host, `/usr/local/bin/claude-test-vm-relay-<project>`.
  - `claude-test-vm-relay-<project> <host> <port>` runs
    `incus --project <project> exec <test-vm> -- nc <host> <port>`.
  - It accepts only the form of an address and of a port number.
  - If test-vm is stopped, it prints what `ssh testctl status` shows and fails.
  - It is for host users that may use Incus (group incus-admin).
- The docs show an example of the host's ssh configuration.
- The web UI goes through SSH port forwarding: `ssh -N -L 18443:localhost:443 pi-board-lab`, then
  open `https://localhost:18443` in a browser (8443 is often the Incus API of the host).
- Security:
  - Claude is root in test-vm, the relay. nc inside test-vm is not trusted.
  - The Pi's host key is pinned in the host's known_hosts, so the relay can neither read nor change
    the traffic. The web UI goes inside SSH, so the same holds.
  - The Pi and the boards get no path to the host. The relay only carries connections that the
    host opens.
- Limit: it works while test-vm runs and holds the adapter (with `attach: auto`, it does after
  `start` and `reset`). When it is stopped, use the Pi's own screen and keyboard (HDMI).

## Tests

`tests/check_sandbox.sh` (integration test) checks, with an adapter that does not exist and a fake
power script that writes its state to a file:

- the netplan file that testctl writes, the warning for a missing `attach: auto` device, SSH with
  `via: test-vm` (ProxyJump), and `-J` refused on the command line;
- the host relay: it reaches a port inside test-vm and refuses bad arguments;
- (A) power: `power-list`, `on`, `status`, `cycle` (with a pause given, and refusing one out of
  range), refusing an outlet or action that is not
  allowed, the journal, switching off on the automatic stop and on `stop`, refusing `on` while
  test-vm is stopped, and a `stop` that goes on (and says so in `last stop`) when the script fails.

Real hardware, after the playbook is applied: `ssh testctl reset`, `ssh pi-board-lab`, and
switching a board (A: `ssh testctl power board1 cycle`; B: through the PDU from test-vm).
