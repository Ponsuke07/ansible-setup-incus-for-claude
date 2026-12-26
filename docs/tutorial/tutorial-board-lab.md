# Tutorial: embedded boards on the board-lab network of test-vm

The board lab is optional and off by default. Read [tutorial.md](tutorial.md) first: this
tutorial assumes a working environment and uses the same conventions (**You ask Claude**,
**Claude does**, **Claude tells you**, **Your part**).

[日本語](tutorial-board-lab.ja.md)

test-vm gets a USB-Ethernet adapter to an isolated network with a Raspberry Pi 4 and the boards.
Claude reaches the Pi through test-vm and watches the boards through a serial console and an HDMI
capture device on the Pi. This tutorial installs Raspberry Pi OS Lite (64-bit) on a Pi 4 and goes
from the hardware to Claude taking a boot log of a board. The variables and what testctl does are
listed in [board-lab.md](../reference/board-lab.md).

The steps are the same on an Ubuntu 26.04 host.

## 0. Before you start

What you build:

```mermaid
flowchart LR
  subgraph host["host"]
    workvm["work-vm<br>Claude Code"]
    testctl["testctl power<br>(way A)"]
    testvm["test-vm<br>10.10.170.1"]
    adapter["USB-Ethernet adapter<br>(passed to test-vm)"]
  end
  switchA["power switch<br>(way A; e.g. on the home LAN)"]
  subgraph lab["board-lab network 10.10.170.0/24 (no way out)"]
    sw["dedicated switch"]
    pi["Raspberry Pi 4<br>10.10.170.2"]
    board["boards<br>10.10.170.10 and up"]
    pdu["PDU<br>(way B)<br>10.10.170.3"]
  end
  workvm -- "ssh pi-board-lab<br>(ProxyJump test-vm)" --> testvm
  workvm -- "ssh testctl power" --> testctl
  testvm --- adapter --- sw
  sw --- pi
  sw --- board
  sw --- pdu
  pi -- "USB serial" --- board
  pi -- "HDMI capture" --- board
  testctl --> switchA -. "power" .-> board
  pdu -. "power" .-> board
```

The examples use these names and values; use your own:

| What | Example |
| --- | --- |
| Board-lab network | `10.10.170.0/24` (test-vm `.1`, Pi `.2`, PDU `.3`, boards from `.10`) |
| USB-Ethernet adapter | `0bda:8153` (one with an RTL8153) |
| SSH alias and user of the Pi | `pi-board-lab`, `pi` |
| Claude's key | `/build/pi-ssh/id_ed25519` in work-vm |
| Outlet of the board | `board1` |

Pick an address range that is not used elsewhere: not the home or office LAN, nor the bridges of
the playbook (`10.10.130.0/24`, `10.10.140.0/24`, and with the tickets `10.10.150.0/24` and
`10.10.160.0/24`).

Who does what:

| | Claude (work-vm) | You |
| --- | --- | --- |
| SSH key for the Pi | creates it and shows the public key | adds it to the Pi |
| OS and setup of the Pi | nothing | write the SD card, do the first setup |
| Isolation and security | checks that the network is isolated | set it up on the Pi, follow the rules for the wiring |
| Wiring | nothing | connect the adapter, switch, Pi, boards and power |
| Variables | proposes variables and values | edit the variables and run the playbook |
| Host key of the Pi | fetches it through test-vm and shows the fingerprint | compare it with the one noted on the Pi's console |
| Boards | power, serial console, HDMI capture | decide which way the power is switched |
| Updates of the Pi | nothing | connect it to the internet only for that, e.g. once a month |

## 1. The hardware

**Your part**: get the following.

- **A Raspberry Pi 4** (2 GB of memory or more) and a microSD card (16 GB or more).
- **Power for the Pi** that does not depend on the boards: a PoE HAT and a switch with PoE, or a
  USB-C supply on an outlet other than the boards'. Do not put it on the switch or PDU of the boards.
- **A USB-Ethernet adapter** (for the host). It is passed to test-vm, so do not use it for
  anything else on the host.
- **A small Ethernet switch**, only for the board-lab network.
- **A USB serial adapter** for the debug UART of the board, matching its voltage (often 3.3 V).
- **A USB HDMI capture device** (optional) that supports UVC (seen as `/dev/video0`).
- **Something to switch the power of the boards**, one of (chapters 5 and 9):
  - A: a switch that the host reaches (a smart plug or a PDU on the home LAN, for example).
  - B: a PDU on the board-lab network.
- For the first setup of the Pi: a monitor (micro HDMI) and a USB keyboard, or a free port on the home LAN.

**Note**: if you connect the USB of a board to the Pi (USB gadget, USB boot), put a power blocker
that cuts VBUS in the cable. Without it, the board and the Pi feed each other over the 5 V of USB:
the board may not switch off fully, or the Pi may go down with it. A serial adapter and an HDMI
capture device alone do not need it.

## 2. Claude's key

The Pi is reached with a key of Claude. Your own keys stay out of work-vm.

**You ask Claude**:

> Create an SSH key for the Raspberry Pi in /build/pi-ssh and show me the public key

**Claude does**: creates a key without a passphrase and shows the public key.

<details>
<summary>Commands Claude runs</summary>

```bash
mkdir -p /build/pi-ssh && chmod 700 /build/pi-ssh
ssh-keygen -t ed25519 -N '' -C claude@work-vm -f /build/pi-ssh/id_ed25519
cat /build/pi-ssh/id_ed25519.pub
```

</details>

**Your part**: note the public key (`ssh-ed25519 AAAA... claude@work-vm`) for chapter 3.

**Note**: `/build` can lose data on a power failure. If the key is lost, have Claude create a new
one and replace its line in `~/.ssh/authorized_keys` on the Pi.

## 3. The OS of the Pi

**Your part**: write Raspberry Pi OS Lite (64-bit) to the microSD card, following the official
documentation of Raspberry Pi
(<https://www.raspberrypi.com/documentation/computers/getting-started.html>) or the way you are used to.

Whatever the way, the Pi should come up at its first boot as follows. Set what you cannot set while
writing the card when you first log in, in chapter 4.

- Host name `pi-board-lab`, user `pi`. The password is for the console; make it hard to guess.
- SSH enabled.
- `~/.ssh/authorized_keys` of `pi` holds Claude's public key from chapter 2 and your own public
  key (to reach the Pi from the host), one line each.

The settings that isolate the network come together in chapter 6.

## 4. First boot and setup

Only this once, the Pi is on the home LAN to get updates and tools. It stays there until the end of chapter 6.

**Your part**:

1. Put the card in the Pi, connect its Ethernet to the home LAN and power it on. Log in with the
   monitor and keyboard, or from the host with `ssh pi@pi-board-lab.local` (on a LAN without
   mDNS, look up its address on the router).
2. Update it and install the tools for the boards:

   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y picocom v4l-utils ffmpeg usbutils
   ```

3. Create two network profiles (Raspberry Pi OS uses NetworkManager):
   - `board-lab`: the fixed address on the board-lab network, used at boot.
   - `lan`: DHCP, only for updates, not used at boot (chapter 10).

   ```bash
   sudo nmcli con add type ethernet ifname eth0 con-name board-lab \
     ipv4.method manual ipv4.addresses 10.10.170.2/24 \
     connection.autoconnect yes connection.autoconnect-priority 10
   sudo nmcli con add type ethernet ifname eth0 con-name lan \
     ipv4.method auto connection.autoconnect no
   nmcli -t -f NAME con show | grep -qx 'Wired connection 1' && sudo nmcli con delete 'Wired connection 1'
   ```

   The current connection to the home LAN stays up; `board-lab` is used from the next boot.

4. Note the fingerprint of the Pi's host key. In chapter 8 you compare it with the key that Claude
   fetches through test-vm.

   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

5. Check that the user is in the `dialout` group, for the serial adapter. If not, add it with
   `sudo usermod -aG dialout pi` and log in again.

   ```bash
   id pi | grep -o dialout
   ```

## 5. Variables and the playbook

**Your part**:

1. Connect the USB-Ethernet adapter to a USB port of the host and find its MAC address: on the
   host, `ip -br link` shows it as an interface named `enx<MAC>` (`enx001122334455` is
   `00:11:22:33:44:55`). `lsusb` shows its ID.
2. Set in `group_vars/all.yml`:

   ```yaml
   claude_incus_sandbox_test_usb_devices:
     - {vid: "0bda", pid: "8153", name: "USB-Ethernet (board lab)", attach: auto}
   claude_incus_sandbox_test_links:
     - {mac: "00:11:22:33:44:55", address: 10.10.170.1/24}
   claude_incus_sandbox_ssh_hosts:
     - {alias: pi-board-lab, hostname: 10.10.170.2, port: 22, user: pi,
        identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
   ```

   Devices with `attach: auto` are passed to test-vm at each `ssh testctl start` / `reset`.
   testctl sets the addresses of `test_links` in test-vm. Claude may `ssh` to an alias with
   `via: test-vm` without a confirmation.

3. To switch the power of the boards the way A (a switch that the host reaches), put a power
   script on the host and add the variables. The rules for the script and an example are in
   [board-lab.md, Board power](../reference/board-lab.md#board-power).

   ```yaml
   claude_incus_sandbox_test_power_command: /usr/local/sbin/board-power
   claude_incus_sandbox_test_power_outlets:
     - {name: board1, desc: "the board under test"}
   ```

   With way B (a PDU on the board-lab network), leave both empty (section 9.2).

4. Run the playbook:

   ```bash
   ansible-playbook -i inventory.yml site.yml -K
   ```

5. Start Claude Code again. The new CLAUDE.md describes `ssh pi-board-lab` and (with way A)
   `ssh testctl power`.

## 6. Isolation and security

The board-lab network is meant to have no way out. Claude logs in to the Pi over SSH, and the first
user of Raspberry Pi OS can `sudo` without a password, so Claude has root on the Pi. If the Pi or
another device has another way out, Claude can use it to reach the LAN or the internet without
going through the allowlist. The settings of this chapter close those ways.

Do them before Claude can reach the Pi (the wiring of chapter 7). The Pi is still on the home LAN:
log in as in chapter 4.

| Setting | What it prevents |
| --- | --- |
| Wi-Fi and Bluetooth off, Wi-Fi profiles deleted (section 6.1) | The Pi joins a LAN or the internet over radio |
| No gateway and no DNS in `board-lab` (section 6.2) | The board-lab network behaving as if it had a way out |
| SSH with public keys only (section 6.3) | Logins to the Pi by guessing the password |
| Services that connect out stopped (section 6.4) | The Pi connecting to outside services by itself |
| `sudo` limited (optional, section 6.5) | Claude undoing the settings above |
| Rules for the wiring (section 6.6) | The board-lab network joined to another network; Claude switching off the Pi or the host |

### 6.1 Wi-Fi and Bluetooth off

**Your part**:

1. Delete the saved Wi-Fi profiles (including one set while writing the card):

   ```bash
   nmcli -t -f NAME,TYPE con show | awk -F: '$2 == "802-11-wireless" {print $1}' |
     while read -r c; do sudo nmcli con delete "$c"; done
   ```

2. Turn off the Wi-Fi and Bluetooth hardware: add these lines to the end of
   `/boot/firmware/config.txt` (they take effect at the next boot):

   ```bash
   printf 'dtoverlay=disable-wifi\ndtoverlay=disable-bt\n' | sudo tee -a /boot/firmware/config.txt
   ```

**Note**: do both. With 2 alone, Claude can restore `config.txt` with `sudo`, reboot and join
again with the saved profile. With 1 alone, Claude can join an open Wi-Fi network.

### 6.2 No way out of the board-lab network

**Your part**: give the `board-lab` profile no gateway, no DNS and no IPv6:

```bash
sudo nmcli con mod board-lab ipv4.gateway '' ipv4.dns '' ipv4.never-default yes ipv6.method disabled
```

### 6.3 SSH with public keys only

**Your part**:

1. Turn off password logins:

   ```bash
   printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' |
     sudo tee /etc/ssh/sshd_config.d/10-board-lab.conf
   sudo systemctl reload ssh
   sudo sshd -T | grep -E '^(passwordauthentication|kbdinteractiveauthentication) '   # both no
   ```

2. Check that `~/.ssh/authorized_keys` holds only two lines, Claude's key and yours:

   ```bash
   cat ~/.ssh/authorized_keys
   ```

### 6.4 Services that connect out

**Your part**: remove Raspberry Pi Connect (`rpi-connect`, `rpi-connect-lite`) if it is installed:

```bash
dpkg -l 'rpi-connect*' 2>/dev/null | grep '^ii' && sudo apt purge -y 'rpi-connect*'
```

Stop anything else you installed that connects to outside services (cloud agents, for example).

### 6.5 Limiting sudo (optional)

Claude has root on the Pi, so it can undo sections 6.1 to 6.4. To prevent that, remove the rule
that lets `pi` use `sudo` without a password.

**Your part**:

```bash
sudo grep -l NOPASSWD /etc/sudoers.d/*       # on Raspberry Pi OS usually 010_pi-nopasswd
sudo rm /etc/sudoers.d/010_pi-nopasswd
sudo -k; sudo true                           # now asks for the password
```

**Note**: Claude then cannot do root work on the Pi, such as installing packages (the serial
console, HDMI capture and reading the network need only the `dialout` and `video` groups). You do
root work on the console. Decide by what Claude needs to do on the Pi.

### 6.6 Rules for the wiring

Follow these rules in the wiring of chapter 7:

- Only the adapter of the host, the Pi, the boards and (with way B) the PDU go on the board-lab
  network. No uplink (home or office LAN, internet).
- A board with Wi-Fi or LTE has a way out. If you do not use it, turn it off on the board or remove the antenna.
- The PDU of way B powers the boards only. Claude can switch any of its outlets, so do not put
  anything there that must not lose power, such as the Pi or the host.

Finally, power off the Pi (`sudo poweroff`). At the next boot it comes up with the settings of
sections 6.1 and 6.2, at the fixed address of `board-lab`.

## 7. Wiring

**Your part**: connect it all following section 6.6.

1. Connect the USB-Ethernet adapter on the host to the switch of the board-lab network.
2. Move the Pi's Ethernet from the home LAN to the switch. Connect the Ethernet of the boards (if
   they have one), and the PDU with way B.
3. Connect the serial adapter to the debug UART of the board (GND, TX, RX; not the power pin) and
   to a USB port of the Pi, and the HDMI capture device to the HDMI of the board and a USB 3.0 port
   (blue) of the Pi.
4. Plug the power of the board into an outlet of the switch that the host reaches (A) or of the PDU (B).
5. Power on the Pi.

## 8. Checking that the Pi answers

**You ask Claude**:

> Reset test-vm and check that you can log in to pi-board-lab. Show me the fingerprint of the Pi's host key, and check that the isolation of chapter 6 works

**Claude does**:

1. Starts test-vm in its clean state: the adapter is passed and `10.10.170.1/24` is set.
2. Pings the Pi from test-vm.
3. Fetches the Pi's host key in test-vm, shows its fingerprint and asks you to confirm it.
4. Once you confirm, adds the host key to `~/.ssh/known_hosts` in work-vm and keeps a copy in
   `/build/pi-ssh/known_hosts`.
5. Logs in with `ssh pi-board-lab` and checks that the serial adapter and the HDMI capture device are there.
6. Checks the settings of chapter 6: no default route, no wireless interface and no Wi-Fi profile,
   and SSH accepting public keys only (`Permission denied (publickey)`). Tells you if one is not so.

<details>
<summary>Commands Claude runs</summary>

```bash
ssh testctl reset
ssh testctl usb-list                       # the adapter is attached
ssh test-vm ip -br addr                    # 10.10.170.1/24 on enx...
ssh test-vm ping -c 3 10.10.170.2
ssh test-vm ssh-keyscan -t ed25519 10.10.170.2 > /build/pi-ssh/known_hosts
ssh-keygen -lf /build/pi-ssh/known_hosts   # shown to you
# after you confirm
cat /build/pi-ssh/known_hosts >> ~/.ssh/known_hosts
ssh pi-board-lab 'uname -a; ls -l /dev/ttyUSB* /dev/video*; v4l2-ctl --list-devices'
# the isolation of chapter 6
ssh pi-board-lab 'ip route; ip -br link; nmcli -t -f NAME,TYPE con show'   # no default, no wlan0
ssh test-vm -- ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  -o PreferredAuthentications=password,keyboard-interactive pi@10.10.170.2 true
```

</details>

**Claude tells you**: "The fingerprint of the Pi's host key is `SHA256:...`. Check that it is the
one you noted on the Pi's console."

**Your part**: compare it with the fingerprint from chapter 4 and tell Claude if it matches. If it
does not, do not let Claude add it; check the wiring and the addresses (another device may answer
at that address).

**Note**: `scripts/restore-baseline.sh` resets `~/.ssh` in work-vm. After a restore, ask Claude to
add the line of `/build/pi-ssh/known_hosts` to `~/.ssh/known_hosts` again.

## 9. Example: a boot log of the board

### 9.1 Power through the host (A)

**You ask Claude**:

> Power-cycle board1 and take the boot log from its serial console for 60 seconds

**Claude does**:

1. Checks the outlets and their state.
2. Sets up the serial port on the Pi, starts reading, then power-cycles the board (off, 3 seconds, on).
3. Puts the log in `/workspace` and sums it up.
4. When the HDMI screen is needed too, grabs one frame from the capture device.

<details>
<summary>Commands Claude runs</summary>

```bash
ssh testctl power-list
ssh testctl power board1 status
ssh pi-board-lab 'stty -F /dev/ttyUSB0 115200 raw -echo && timeout 60 cat /dev/ttyUSB0' \
  > /workspace/myboard/logs/boot.log &
sleep 1
ssh testctl power board1 cycle 3
wait
ssh pi-board-lab 'ffmpeg -loglevel error -y -f v4l2 -i /dev/video0 -frames:v 1 /tmp/screen.jpg'
ssh pi-board-lab cat /tmp/screen.jpg > /workspace/myboard/logs/screen.jpg
```

</details>

**Your part**: nothing to approve (`ssh testctl` and `ssh pi-board-lab` are allowed in advance).

**Notes**:

- The pause of `cycle` is 1 to 60 seconds; without it, `claude_incus_sandbox_test_power_cycle_seconds`.
- `ssh testctl stop`, `reset` and the automatic stop switch all outlets off. When the board is
  needed after a `reset`, Claude switches it on again.
- The baud rate and the device name (`/dev/ttyUSB0`, `/dev/ttyACM0`) depend on the board and the
  serial adapter. Write them in the CLAUDE.md of the board's project, so that Claude does not look
  them up every time.

### 9.2 Power through a PDU on the board-lab network (B)

The API of a PDU depends on its model, so the generated CLAUDE.md does not describe it.

**Your part**:

1. Give the PDU a fixed address (e.g. `10.10.170.3`) and turn off its functions other than
   switching outlets (cloud services, NTP, mail).
2. Write in the CLAUDE.md of the board's project the address of the PDU, which outlet powers
   which board, and how to switch it (e.g. the URLs of its HTTP API). Keep the credentials out of
   the repository, in a file under `/build` in work-vm (e.g. `/build/pdu/curlrc`).

**You ask Claude**:

> Power-cycle board1 with the PDU and take the boot log from its serial console for 60 seconds

**Claude does**: the same steps as in section 9.1, with the power switched from test-vm through
the PDU. Ask it to put this in a small script, and it adds one to the board's project.

<details>
<summary>Commands Claude runs (a PDU with an HTTP API; the form of the requests is made up)</summary>

```bash
# /build/pdu/curlrc: user = "admin:password" (on standard input, not on the command line)
ssh test-vm curl -sS --fail --max-time 10 -K - -X POST http://10.10.170.3/api/outlets/1/off < /build/pdu/curlrc
sleep 3
ssh test-vm curl -sS --fail --max-time 10 -K - -X POST http://10.10.170.3/api/outlets/1/on < /build/pdu/curlrc
```

</details>

**Note**: with way B, stopping test-vm does not switch the boards off (the host does not reach the
PDU). To have them off, ask Claude to switch them off before `ssh testctl stop`.

## 10. Updating the Pi

The board-lab network does not reach the internet, so the Pi cannot update there. Connect it to the
home LAN only for that, e.g. once a month.

**Your part**:

1. Move the Pi's Ethernet cable from the board-lab switch to the home LAN.
2. On the Pi's console (monitor and keyboard), switch to the DHCP profile, update, and switch back
   to the fixed address:

   ```bash
   sudo nmcli con up lan
   sudo apt update && sudo apt full-upgrade -y
   sudo nmcli con up board-lab
   ```

3. Put the cable back on the board-lab switch. Reboot if the kernel was updated.

Section 6.1 deleted the Wi-Fi profiles and turned off the hardware, so the Pi stays on the wire
during the update. Afterwards, check that `dtoverlay=disable-wifi` and `dtoverlay=disable-bt` are
still in `/boot/firmware/config.txt`.

**Note**: while it is on the home LAN, a device that Claude holds a key for is on that LAN (Claude
itself cannot reach it from work-vm). Move it back as soon as you are done.

## 11. Cleaning up

| What | Who | How |
| --- | --- | --- |
| test-vm and the power of the boards after a test | Claude (when you ask) | `ssh testctl stop`. With way A the outlets go off too; with way B, switch them off through the PDU first |
| The Pi | You | It can stay connected. While test-vm is stopped, Claude does not reach it |
| Claude's key | Claude (when you ask) | Remove its line from `~/.ssh/authorized_keys` on the Pi, and delete `/build/pi-ssh` |
| The whole board lab | You (host) | Remove the variables of chapter 5 and run the playbook; the CLAUDE.md lines go too |

## 12. Common problems

| Symptom | Cause and fix |
| --- | --- |
| `ssh pi-board-lab` times out | test-vm is stopped (`ssh testctl status`), or the Pi is off or has another address |
| test-vm does not get `10.10.170.1` | The adapter is not attached (`ssh testctl usb-list`), or the MAC in `test_links` is not the adapter's |
| `Host key verification failed` | The Pi's host key was not added, or `restore-baseline.sh` removed it: add it again from `/build/pi-ssh/known_hosts` (chapter 8) |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | The Pi's OS was written again, or another device has the address. Check the fingerprint on the console before adding it again |
| `/dev/ttyUSB0`: `Permission denied` | The user on the Pi is not in `dialout` (chapter 4) |
| Garbage on the serial console | Wrong baud rate, TX and RX swapped, or GND not connected |
| The Pi goes down with the board, or the board does not switch off fully | The board and the Pi are connected through the 5 V of USB: put a power blocker in the cable (chapter 1) |
| `ssh testctl power` is refused | The outlet is not in `claude_incus_sandbox_test_power_outlets`, or the power script or a directory above it is writable by someone other than root ([board-lab.md](../reference/board-lab.md)) |
| `apt` fails on the Pi | The board-lab network does not reach the internet: update it as in chapter 10 |
| The check of chapter 8 shows a default route or `wlan0` | Sections 6.1 and 6.2 did not take effect. Keep the Pi off the home LAN, set them again on the console and reboot |
| Claude cannot install packages on the Pi | `sudo` was limited in section 6.5: install them yourself on the console |
