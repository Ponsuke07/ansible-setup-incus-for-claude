# Design memo: the embedded board lab (board-lab)

The Japanese version is `board-lab-design.ja.md`. This is the design memo of ticket
ansible-setup-incus-for-claude#1. The user decided on it on 2026-12-21 (see "Decisions" at the end).

It covers the part of the board lab (test-vm and a Raspberry Pi that debug an embedded board) that
this playbook provides. The Pi itself (PiKVM, serial, capture) belongs to the separate project
board-lab.

## Layout

```
host
├── sshd-claude
│     testctl  forced command claude-testctl   test-vm operations and board power (new)
│                └── power script (provided by the user; credentials only on the host) ──> power switch on the home LAN
├── work bridge
│     └── work-vm ── ssh pi-board-lab (ProxyJump test-vm) ──┐
├── test bridge (no egress)                                  │
│     └── test-vm ───────────────────────────────────────────┘
│           └── USB-Ethernet adapter (passed with attach-usb)
│                 └── board-lab network (dedicated; connected to nothing else)
│                       ├── Pi (PiKVM)  HDMI capture, USB gadget, serial
│                       └── board       (powered from an outlet of the switch on the home LAN)
└── USB-Ethernet adapter (host USB; the host holds it when it is not attached)
```

- The only path to the Pi and the board is SSH through test-vm.
- test-vm has no egress. Neither the Pi nor the board can reach outside.
- The power switch is on the home LAN, so the host's testctl operates it. The Pi and the board
  do not.

## Assumptions

- The Pi's Wi-Fi is off. Its wired port is cabled to the USB-Ethernet adapter only, never to the
  home LAN.
- The Pi has no default gateway.
- Claude is root in test-vm. Restrictions inside test-vm (such as PermitOpen of its sshd) are not a
  boundary. The boundary is the cabling and the ACL of the test bridge.

## 1. SSH from work-vm to the Pi

An entry of the existing `claude_incus_sandbox_ssh_hosts` may set `via: test-vm`.

```yaml
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.150.2, port: 4022, user: pi,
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

- It first checks port 22 of test-vm with `nc -z -w 5`. If that works, it relays with
  `exec nc %h %p`.
- Otherwise it prints the output of `ssh testctl status` to standard error and fails.
- `ssh pi-board-lab` goes through test-vm too, so it shows the same hint. A stopped test-vm is no
  longer mistaken for a broken Pi or board.

## 3. The USB-Ethernet adapter of test-vm

### Address

The variable `claude_incus_sandbox_test_links` gives the MAC address of the adapter and its
address. The default is empty and changes nothing.

```yaml
claude_incus_sandbox_test_links:
  - {mac: "ec:1a:c3:01:68:77", address: 10.10.150.1/24}
```

- The values go into the testctl configuration (`/etc/claude-incus-sandbox/<project>.conf`) as
  `LINK=<mac> <address>`.
- After `start`, `reset` and `attach-usb`, testctl writes a netplan file
  (`/etc/netplan/60-claude-test-links.yaml`) into test-vm with `incus file push` and runs
  `netplan generate` and `networkctl reload`. It matches the MAC and sets the address only: no gateway, no DNS.
- The file survives a reboot inside test-vm (`restart`). `reset` removes it, and testctl writes it
  again.
- MAC addresses differ per device, so the values stay in env/home.
- Putting the file into the `clean` snapshot is rejected. 05_test_vm.yml does not touch test-vm
  after the first provisioning, and retaking `clean` would discard the stopped state that `start`
  resumes.

### Attaching automatically

An entry of `claude_incus_sandbox_test_usb_devices` may set `attach: auto`.

- After `ssh testctl start` and `reset`, testctl attaches the `attach: auto` devices.
- If such a device is not on the host, it warns and goes on.
- `stop` still returns every USB device to the host.

## 4. Addresses of the board-lab network

Leave 192.168.3.0/24 (the range of the home LAN) for a dedicated 10.10.150.0/24 (decided
2026-12-21).

- test-vm: 10.10.150.1, Pi: 10.10.150.2, boards: 10.10.150.10 and up.
- Why: with the range of the home LAN, a Pi left on the home LAN or a mistyped address is hard to
  notice. It does not overlap the work bridge (10.10.130.0/24) or the test bridge
  (10.10.140.0/24).
- The range is a variable value, kept in env/home only. It is not a default on next.
- Changing the Pi's address is board-lab work. Log in through test-vm with the old address, add
  the new one, check a login with it, then remove the old one. If that fails, the Pi's own screen
  and keyboard (HDMI) can undo it.

## 5. Board power (testctl)

### Commands

```
ssh testctl power-list                       outlets that may be operated, and their state
ssh testctl power <name> on|off|cycle|status
```

### Variables

```yaml
# Script on the host. Empty: no power operations (default)
claude_incus_sandbox_test_power_command: ""
# Outlets that may be operated (names only; the script's own configuration maps them to outlets)
claude_incus_sandbox_test_power_outlets: []        # e.g. [{name: imx8, desc: "i.MX8MP EVK"}]
claude_incus_sandbox_test_power_cycle_seconds: 5
```

### Calling the host script

- testctl (root) runs `<command> <name> on|off|status`. `<name>` is always an allowed outlet.
- It runs the script only if root owns it and nobody else can write it (the same check as for
  the configuration).
- Exit status 0 means success; anything else is a failure. `status` prints `on` or `off` as one
  line.
- It is killed after 30 seconds.
- testctl implements `cycle` as `off`, a pause, then `on`.
- Everything specific to the switch model (API, address, credentials) lives in the script and its
  own configuration. The generic playbook does not install the script; the script of this environment lives
  in env/home (decision 5).
- The docs show an example for a switch with a web API (credentials in a separate file that only
  root can read).
- Each operation is logged to the journal (`logger -t claude-testctl`: who, which outlet, result).

### test-vm operations and board power

| Operation | Board power |
| --- | --- |
| `stop` | all outlets off (decided 2026-12-14) |
| automatic stop at the deadline | off (decided 2026-12-21: the board should not keep running behind a stopped test-vm) |
| `reset` | off (decided 2026-12-21: a new test starts with the board off) |
| `start`, `restart` | unchanged |

- If switching off fails, the test-vm operation still goes on, and `last stop` records the
  failure.
- The Pi is powered over PoE and is not affected.

## 6. Updates of the Pi

The ticket planned an apt repository on test-vm. The Pi now runs PiKVM OS (Arch Linux ARM), so
that does not fit.

For updates only, the Pi joins the home Wi-Fi for a while (decided 2026-12-21). The playbook does
not change; the steps are in the README of board-lab.

- The user types the Wi-Fi passphrase on the Pi, Claude runs `pacman -Syu`, then removes the Wi-Fi
  settings and turns Wi-Fi off again.
- Meanwhile the Pi, where Claude has a shell, reaches outside. This is accepted for a short
  window about once a month.
- Rejected:
  - A permanent Wi-Fi link with restricted commands for Claude: Claude is root on the Pi (needed to
    apply its configuration) and could undo any restriction there; the Pi would also reach the
    devices of the home LAN.
  - Collecting packages with `pacman -Sw` in work-vm: needs `mirror.archlinuxarm.org` and
    `files.pikvm.org` in the allowlist and an aarch64 configuration to maintain.

## 7. Cleaning up board-lab and env/home

- env/home: remove the first-stage entries (78cab6a).
  - `^192\.168\.3\.199$` in `allowed_domains`
  - the same entry in `claude_tickets_host_allowed_domains_exclude`
  - the pi-board-lab entry of `ssh_hosts` becomes a `via: test-vm` entry.
- board-lab: remove the `board_power` role, which can no longer reach the switch from the Pi.
  Delete `/etc/kvmd/board-power.conf` (the switch credentials) from the Pi. The power buttons in
  the GPIO menu of the web UI go away too.

## 8. From the host to the Pi

The user can reach the Pi's SSH and web UI from the host (decided 2026-12-21). The host relays
through test-vm with `incus exec`. The ACLs and the cabling stay as they are.

- When `claude_incus_sandbox_test_links` is not empty, the playbook installs a relay script on
  the host, `/usr/local/bin/claude-test-vm-relay-<project>`.
  - `claude-test-vm-relay-<project> <host> <port>` runs
    `incus --project <project> exec <test-vm> -- nc <host> <port>`.
  - It accepts only the form of an address and of a port number.
  - If test-vm is stopped, it prints what `ssh testctl status` shows and fails.
  - It is for host users that may use Incus (group incus-admin).
- The docs show an example of the host's ssh configuration:

  ```
  Host pi-board-lab
    HostName 10.10.150.2
    Port 4022
    User pi
    ProxyCommand /usr/local/bin/claude-test-vm-relay-claude-sandbox %h %p
  ```

- The web UI goes through SSH port forwarding: `ssh -N -L 18443:localhost:443 pi-board-lab`, then
  open `https://localhost:18443` in a browser.
- Security:
  - Claude is root in test-vm, the relay. nc inside test-vm is not trusted.
  - The Pi's host key is pinned in the host's known_hosts, so the relay can neither read nor change
    the traffic. The web UI goes inside SSH, so the same holds.
  - The Pi and the boards get no path to the host. The relay only carries connections that the
    host opens.
- Limit: it works while test-vm runs and holds the adapter (with `attach: auto`, it does after
  `start` and `reset`). When it is stopped, use the Pi's own screen and keyboard (HDMI).
- Adding the user's key to the Pi's `authorized_keys` is board-lab work.

## Tests

- molecule: the ssh configuration of `via: test-vm`, `claude-test-vm-connect` (stop test-vm and
  check the hint), the netplan file written by testctl, `attach: auto` (a warning when the device
  is missing), `claude-test-vm-relay` (it reaches a port inside test-vm, refuses bad arguments,
  and shows the hint when test-vm is stopped).
- Power, with a fake script that writes its state to a file: `power`, `power-list`, refusing an
  outlet that is not allowed, switching off on `stop` / `reset` / the automatic stop, a failing
  script and a timeout.
- Real hardware, after the user applies the playbook: `ssh testctl reset`, `ssh pi-board-lab`,
  `ssh testctl power imx8 cycle`.

## Decisions (2026-12-21)

1. The board-lab network moves to 10.10.150.0/24.
2. The board is switched off on the automatic stop and on `reset` as well.
3. The adapter is passed to test-vm almost all the time: `start` / `reset` attach it
   automatically (`attach: auto`).
4. Updates of the Pi come later, outside this ticket. (The same day: a short Wi-Fi window,
   section 6.)
5. env/home carries the power script for the user's switch (without credentials). The generic
   playbook (next) does not install a script; it only takes its path from a variable. The user
   writes the credentials into a file on the host that only root can read.
6. The host reaches the Pi through test-vm with `incus exec` (section 8).
