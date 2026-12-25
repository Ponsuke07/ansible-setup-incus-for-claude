# Embedded board lab

The Japanese version is `board-lab.ja.md`. The design and its reasons are in
[../design/board-lab-design.md](../design/board-lab-design.md).

test-vm can get a USB-Ethernet adapter to an isolated network with a Raspberry Pi (e.g. PiKVM:
HDMI capture, USB keyboard, mouse and storage, serial) and the boards to debug. Claude reaches the
Pi through test-vm and switches the boards' power through `ssh testctl`. Everything is off by
default.

```
host ── testctl power ──> power switch (home LAN) ──> outlets of the boards
 └── test-vm ── USB-Ethernet adapter ── isolated switch ── Pi, boards
        ^
 work-vm: ssh <pi alias> (ProxyJump test-vm)
```

## Wiring

- Connect the adapter to a USB port of the host, and the Pi and the boards to it (directly or
  through a small switch of their own). Nothing else on that network: no uplink, no Wi-Fi on the
  Pi, no default gateway on the Pi.
- The Pi's power should not depend on the boards (e.g. PoE), and a cable from the Pi's USB-C to a
  board needs a VBUS blocker. Otherwise a board that switches off can take the Pi down.

## Variables (group_vars/all.yml)

```yaml
claude_incus_sandbox_test_usb_devices:
  - {vid: "0bda", pid: "8153", name: "USB-Ethernet (board lab)", attach: auto}
claude_incus_sandbox_test_links:
  - {mac: "00:11:22:33:44:55", address: 10.10.150.1/24}   # the adapter's MAC
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.150.2, port: 22, user: pi,
     identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
claude_incus_sandbox_test_power_command: /usr/local/sbin/board-power
claude_incus_sandbox_test_power_outlets:
  - {name: imx8, desc: "i.MX8MP EVK"}
```

- The MAC of the adapter: `ip link` in test-vm after `ssh testctl attach-usb <vid:pid>` (the
  interface `enx<mac>`), or `ip link` on the host before.
- Choose a range that is not used elsewhere (not the home LAN's).
- The key of `identity_file` is Claude's: create it in work-vm and add its public key to the Pi.
  Pin the Pi's host key in work-vm's `~/.ssh/known_hosts` (compare the fingerprint with the Pi's
  console).

## What testctl does

- `start` / `reset`: attach the `attach: auto` devices (a warning if one is missing), then write
  `/etc/netplan/60-claude-test-links.yaml` into test-vm and run `netplan generate` and `networkctl reload`. `attach-usb`
  writes it again.
- `stop`, `reset` and the automatic stop switch every outlet off before test-vm stops. A failure
  is shown and kept in `last stop`; the test-vm operation goes on.
- `power-list`, `power <name> on|off|cycle|status`: only the outlets in
  `claude_incus_sandbox_test_power_outlets`. `cycle` is off, `claude_incus_sandbox_test_power_cycle_seconds`, on.
- Each call of the script is logged: `journalctl -t claude-testctl`.

## The power script

The playbook does not install it: it depends on the switch. testctl runs it as root:

```
<claude_incus_sandbox_test_power_command> <name> on|off|status
```

- `<name>` is always an allowed outlet; the script maps it to the switch's outlet.
- Exit status 0 on success. `status` prints `on` or `off`.
- It is killed after 30 seconds and runs with an empty environment (PATH only).
- It and its directory must be owned by root and writable only by root; otherwise testctl refuses
  to run it.
- Keep the switch's address and credentials in a file that only root can read, never in work-vm.

Example for a switch with an HTTP API:

```bash
#!/bin/bash
# /usr/local/sbin/board-power <name> on|off|status
# /etc/board-power.conf (root 0600):  server=192.0.2.10  auth=user:password  outlet.imx8=P63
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
  printf 'user = "%s"\n' "$auth" | curl -sS --fail --max-time 10 -K - "http://$server/$1"
}
case "$2" in
  on) api "Set.cmd?CMD=SetPower+$p=1" >/dev/null ;;
  off) api "Set.cmd?CMD=SetPower+$p=0" >/dev/null ;;
  status) api "Set.cmd?CMD=GetPower" | grep -oi "$p=[01]" | sed 's/.*=1/on/; s/.*=0/off/' | grep . ;;
  *) exit 2 ;;
esac
```

## From the host to the Pi

With `claude_incus_sandbox_test_links`, the host gets `/usr/local/bin/claude-test-vm-relay-<project>`.
It runs `nc` inside test-vm with `incus exec`, for a host user that may use Incus. In the host
user's `~/.ssh/config`:

```
Host pi-board-lab
  HostName 10.10.150.2
  User pi
  ProxyCommand /usr/local/bin/claude-test-vm-relay-claude-sandbox %h %p
```

- The web UI: `ssh -N -L 18443:localhost:443 pi-board-lab`, then `https://localhost:18443`
  (not 8443: the Incus API of the host may listen there).
- Claude is root in test-vm, the relay. Pin the Pi's host key in the host's known_hosts and send
  everything else through SSH (as above), so that the relay can neither read nor change it.
- It works while test-vm runs and holds the adapter. Otherwise use the Pi's own screen and
  keyboard.
