# Embedded board lab

The Japanese version is `board-lab.ja.md`.

test-vm can get a USB-Ethernet adapter to an isolated network with a Raspberry Pi (e.g. a KVM over
IP such as PiKVM: HDMI capture, USB keyboard, mouse and storage, serial) and the boards to debug.
Claude reaches the Pi through test-vm. Everything is off by default. A walkthrough with a
Raspberry Pi 4, from the hardware on, is in [tutorial-board-lab.md](../tutorial/tutorial-board-lab.md).

The power of the boards can be switched in one of two ways (see "Board power"):

- **A switch that the host reaches** (e.g. on the home LAN): the host runs your script for
  `ssh testctl power`. Claude can switch only the allowed outlets, and testctl switches them off
  when test-vm stops.
- **A PDU on the board-lab network**: Claude switches it directly from test-vm. Nothing is
  installed on the host, but nothing switches the boards off when test-vm stops.

```
A switch that the host reaches:

host ── testctl power ──> power switch (e.g. home LAN) ──> outlets of the boards
 └── test-vm ── USB-Ethernet adapter ── isolated switch ── Pi, boards
        ^
 work-vm: ssh <pi alias> (ProxyJump test-vm)

A PDU on the board-lab network:

host
 └── test-vm ── USB-Ethernet adapter ── isolated switch ── Pi, boards, PDU ──> outlets of the boards
        ^
 work-vm: ssh <pi alias> (ProxyJump test-vm), ssh test-vm <command for the PDU>
```

## Wiring

- Connect the adapter to a USB port of the host, and the Pi and the boards (and the PDU, if it is
  there) to it, directly or through a small switch of their own. Nothing else on that network: no
  uplink, no Wi-Fi on the Pi, no default gateway on the Pi.
- The Pi's power should not depend on the boards (e.g. PoE), and a cable from the Pi's USB-C to a
  board needs a VBUS blocker. Otherwise a board that switches off can take the Pi down.
- With a PDU on the board-lab network, plug only the boards into it: not the Pi, not the host or
  anything else that Claude should not switch off.

## Variables (group_vars/all.yml)

```yaml
claude_incus_sandbox_test_usb_devices:
  - {vid: "0bda", pid: "8153", name: "USB-Ethernet (board lab)", attach: auto}
claude_incus_sandbox_test_links:
  - {mac: "00:11:22:33:44:55", address: 10.10.170.1/24}   # the adapter's MAC
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.170.2, port: 22, user: pi,
     identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
# Only for a switch that the host reaches:
claude_incus_sandbox_test_power_command: /usr/local/sbin/board-power
claude_incus_sandbox_test_power_outlets:
  - {name: board1, desc: "the board under test"}
```

- The MAC of the adapter: `ip link` in test-vm after `ssh testctl attach-usb <vid:pid>` (the
  interface `enx<mac>`), or `ip link` on the host before.
- Choose a range that is used nowhere else: not the home or office LAN, and not the bridges of
  the playbook (work bridge `10.10.130.0/24`, test bridge `10.10.140.0/24`, and with the tickets
  `10.10.150.0/24` and `10.10.160.0/24`). This page uses `10.10.170.0/24`: test-vm `.1`, Pi `.2`,
  PDU `.3`, boards from `.10`.
- The key of `identity_file` is Claude's: create it in work-vm and add its public key to the Pi.
  Pin the Pi's host key in work-vm's `~/.ssh/known_hosts` (compare the fingerprint with the Pi's
  console).

## What testctl does

- `start` / `reset`: attach the `attach: auto` devices (a warning if one is missing), then write
  `/etc/netplan/60-claude-test-links.yaml` into test-vm and run `netplan generate` and
  `networkctl reload`. `attach-usb` writes it again.
- With `claude_incus_sandbox_test_power_command`: `stop`, `reset` and the automatic stop switch
  every outlet off before test-vm stops. A failure is shown and kept in `last stop`; the test-vm
  operation goes on.
- `power-list`, `power <name> on|off|status`, `power <name> cycle [<seconds>]`: only the outlets
  in `claude_incus_sandbox_test_power_outlets`. `cycle` switches off, waits, and switches on; the
  pause is `<seconds>` (1 to 60) or else `claude_incus_sandbox_test_power_cycle_seconds`.
- Each call of the script is logged: `journalctl -t claude-testctl`.

## Board power

### A switch that the host reaches: the power script

The playbook does not install it: it depends on the switch. testctl runs it as root:

```
<claude_incus_sandbox_test_power_command> <name> on|off|status
```

- `<name>` is always an allowed outlet; the script maps it to the switch's outlet.
- Exit status 0 on success. `status` prints `on` or `off`.
- It is killed after 30 seconds and runs with an empty environment (PATH only).
- It and every directory above it (also where a symlink leads) must be owned by root and
  writable only by root; otherwise testctl refuses
  to run it.
- Keep the switch's address and credentials in a file that only root can read, never in work-vm.

An example for a switch with an HTTP API (the requests are made up; use those of your switch):

```bash
#!/bin/bash
# /usr/local/sbin/board-power <name> on|off|status
# /etc/board-power.conf (root 0600):  server=192.0.2.10  auth=user:password  outlet.board1=1
set -eu
declare -A outlet
while IFS='=' read -r key value; do
  case "$key" in
    server) server=$value ;;
    auth) auth=$value ;;
    outlet.*) outlet[${key#outlet.}]=$value ;;
  esac
done < /etc/board-power.conf
p=${outlet[$1]:?unknown outlet}
api() {  # the password goes through stdin, not the command line
  printf 'user = "%s"\n' "$auth" | curl -sS --fail --max-time 10 -K - "$@"
}
case "$2" in
  on|off) api -X POST "http://$server/api/outlets/$p/$2" >/dev/null ;;
  status) api "http://$server/api/outlets/$p" | grep -oE '"state": *"(on|off)"' | grep -oE 'on|off' ;;
  *) exit 2 ;;
esac
```

### A PDU on the board-lab network

Leave `claude_incus_sandbox_test_power_command` empty. Claude switches the PDU from test-vm, which
is on the same network: with `ssh test-vm curl ...` for an HTTP API, or through an entry with
`via: test-vm` in `claude_incus_sandbox_ssh_hosts` for a PDU with SSH.

- Claude gets the PDU's credentials and can switch any of its outlets. That is fine only because
  the PDU powers nothing but the boards (see "Wiring").
- Nothing switches the boards off when test-vm stops, is reset or stops at its deadline: the host
  does not reach the PDU. Switch them off before `ssh testctl stop` when it matters.
- The generated CLAUDE.md does not mention the PDU. Describe it (address, outlets, how to switch
  them) where Claude reads it, e.g. in the CLAUDE.md of the project of the boards, together with a
  small script there. Keep the credentials out of the repository (e.g. in a file under `/build`).
- Turn off what the PDU offers beyond the outlets (cloud service, NTP, e-mail): the network has
  no uplink anyway.

## From the host to the Pi

With `claude_incus_sandbox_test_links`, the host gets `/usr/local/bin/claude-test-vm-relay-<project>`.
It runs `nc` inside test-vm with `incus exec`, for a host user that may use Incus. In the host
user's `~/.ssh/config`:

```
Host pi-board-lab
  HostName 10.10.170.2
  User pi
  ProxyCommand /usr/local/bin/claude-test-vm-relay-claude-sandbox %h %p
```

- The web UI: `ssh -N -L 18443:localhost:443 pi-board-lab`, then `https://localhost:18443`
  (not 8443: the Incus API of the host may listen there).
- Claude is root in test-vm, the relay. Pin the Pi's host key in the host's known_hosts and send
  everything else through SSH (as above), so that the relay can neither read nor change it.
- It works while test-vm runs and holds the adapter. Otherwise use the Pi's own screen and
  keyboard.

## Updates of the Pi

The board-lab network has no way out, so the Pi cannot download updates there. The playbook does
not handle them. Either connect the Pi to a network with Internet access for the update only (and
disconnect it again: meanwhile a device that Claude controls reaches that network), or copy the
packages to it.

---

The specification, for changing the playbook: [../spec/board-lab.md](../spec/board-lab.md).
