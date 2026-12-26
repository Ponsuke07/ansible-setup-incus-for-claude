# チュートリアル: test-vm の検証用ネットワークで組み込みボードを扱う

検証用ネットワーク（ボードラボ）は任意の機能で、既定では無効です。先に [tutorial.ja.md](tutorial.ja.md) を読んでください。
このチュートリアルは、環境が動いていることを前提にし、同じ書き方（**Claude への指示**、**Claude がすること**、
**Claude からの相談**、**ユーザーがすること**）を使います。

[English](tutorial-board-lab.md)

test-vm に USB-Ethernet アダプタを渡し、その先の隔離したネットワークに Raspberry Pi 4 とボードをつなぎます。
Claude は test-vm を経由して Pi に入り、Pi につないだシリアルコンソールや HDMI キャプチャでボードを見ます。
このチュートリアルでは、Pi 4 に Raspberry Pi OS Lite（64-bit）を入れ、機材の用意から、Claude がボードの
起動ログを取るところまでを順に説明します。変数と testctl の動きの一覧は [board-lab.ja.md](../reference/board-lab.ja.md)
にあります。

Ubuntu 26.04 のホストでも手順は同じです。

## 0. はじめに

できあがる構成:

```mermaid
flowchart LR
  subgraph host["ホスト"]
    workvm["work-vm<br>Claude Code"]
    testctl["testctl power<br>（A の方法）"]
    testvm["test-vm<br>10.10.170.1"]
    adapter["USB-Ethernet アダプタ<br>（test-vm に渡す）"]
  end
  switchA["電源スイッチ<br>（A の方法。家庭 LAN など）"]
  subgraph lab["検証用ネットワーク 10.10.170.0/24（外に出られない）"]
    sw["専用のスイッチ"]
    pi["Raspberry Pi 4<br>10.10.170.2"]
    board["ボード<br>10.10.170.10〜"]
    pdu["PDU<br>（B の方法）<br>10.10.170.3"]
  end
  workvm -- "ssh pi-board-lab<br>（ProxyJump test-vm）" --> testvm
  workvm -- "ssh testctl power" --> testctl
  testvm --- adapter --- sw
  sw --- pi
  sw --- board
  sw --- pdu
  pi -- "USB シリアル" --- board
  pi -- "HDMI キャプチャ" --- board
  testctl --> switchA -. "電源" .-> board
  pdu -. "電源" .-> board
```

例では次の名前と値を使います。お使いの環境に合わせて読み替えてください。

| もの | 例 |
| --- | --- |
| 検証用ネットワーク | `10.10.170.0/24`（test-vm は `.1`、Pi は `.2`、PDU は `.3`、ボードは `.10` から） |
| USB-Ethernet アダプタ | `0bda:8153`（RTL8153 を使ったもの） |
| Pi の SSH の別名、ユーザー | `pi-board-lab`、`pi` |
| Claude の鍵 | work-vm の `/build/pi-ssh/id_ed25519` |
| ボードのコンセント | `board1` |

アドレスの範囲は、家庭や社内の LAN、playbook のブリッジ（`10.10.130.0/24`、`10.10.140.0/24`、
チケットを使うなら `10.10.150.0/24` と `10.10.160.0/24`）と重ならないものにします。

役割分担:

| | Claude（work-vm） | ユーザー |
| --- | --- | --- |
| Pi の SSH 鍵 | 作って公開鍵を見せる | Pi に登録する |
| Pi の OS と設定 | なし | SD カードに書き、最初の設定をする |
| 隔離とセキュリティの設定 | 隔離されているか確かめる | Pi に設定し、配線の決まりを守る |
| 配線 | なし | アダプタ、スイッチ、Pi、ボード、電源をつなぐ |
| 変数 | 変数と値を提案する | 変数を編集して playbook を実行 |
| Pi のホスト鍵 | test-vm から取り、指紋を見せる | Pi のコンソールで控えた指紋と比べる |
| ボード | 電源、シリアル、HDMI キャプチャで操作する | 電源の操作をどちらの方法にするか決める |
| Pi の更新 | なし | 月に 1 回など、そのときだけ外につなぐ |

## 1. 機材を用意する

**ユーザーがすること**: 次のものを用意します。

- **Raspberry Pi 4**（メモリ 2GB 以上）と microSD カード（16GB 以上）。
- **Pi の電源**: ボードの電源に左右されないものにします。PoE HAT と PoE 給電のスイッチか、ボードとは別の
  コンセントにつないだ USB-C の電源です。ボードと同じスイッチや PDU のコンセントにはつなぎません。
- **USB-Ethernet アダプタ**（ホスト用）: test-vm に渡すので、ホストのほかの用途には使わないものにします。
- **小さなスイッチングハブ**: 検証用ネットワーク専用です。
- **USB シリアル変換**（ボードのデバッグ UART 用）: ボードの UART の電圧（多くは 3.3V）に合うものにします。
- **USB の HDMI キャプチャ**（任意）: UVC に対応したもの（`/dev/video0` として見えるもの）にします。
- **ボードの電源を切り替えるもの**: 次のどちらかです（5 章、9 章）。
  - A: ホストから届くスイッチ（家庭 LAN にあるスマートプラグや PDU など）。
  - B: 検証用ネットワークに置く PDU。
- Pi の最初の設定に使うモニタ（micro HDMI）と USB キーボード、または家庭 LAN の空きポート。

**補足**: ボードの USB を Pi につなぐ（USB ガジェットや USB ブートを使う）ときは、ケーブルに VBUS を切る
パワーブロッカーを挟みます。挟まないと、ボードと Pi が USB の 5V で互いに給電し、ボードの電源を切っても
落ちきらなかったり、Pi が落ちたりします。シリアル変換と HDMI キャプチャだけなら要りません。

## 2. Claude の鍵を作る

Pi に入るための鍵は、Claude のものを使います。ユーザーの鍵は work-vm に置きません。

**Claude への指示**:

> Raspberry Pi に入るための SSH 鍵を /build/pi-ssh に作って、公開鍵を見せて

**Claude がすること**: パスフレーズなしの鍵を作り、公開鍵を表示します。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
mkdir -p /build/pi-ssh && chmod 700 /build/pi-ssh
ssh-keygen -t ed25519 -N '' -C claude@work-vm -f /build/pi-ssh/id_ed25519
cat /build/pi-ssh/id_ed25519.pub
```

</details>

**ユーザーがすること**: 表示された公開鍵（`ssh-ed25519 AAAA... claude@work-vm`）を控えます。3 章で使います。

**補足**: `/build` は電源断に弱いディスクです。鍵が消えたら作り直し、Pi の `~/.ssh/authorized_keys` の
行を入れ替えます。

## 3. Pi の OS を書く

**ユーザーがすること**: microSD カードに Raspberry Pi OS Lite（64-bit）を書きます。書き方は、Raspberry Pi の
公式ドキュメント（<https://www.raspberrypi.com/documentation/computers/getting-started.html>）に従うか、
慣れた方法でかまいません。

どの方法でも、最初に起動したときに次の状態になるようにします。書き込むときに設定できない項目は、4 章で最初に
ログインしたときに設定します。

- ホスト名は `pi-board-lab`、ユーザーは `pi` です。パスワードはコンソールでのログイン用で、推測されないものにします。
- SSH が有効です。
- `pi` の `~/.ssh/authorized_keys` に、2 章で控えた Claude の公開鍵と、ユーザー自身の公開鍵（ホストから Pi に
  入るときのもの）が 1 行ずつ入っています。

ネットワークを隔離するための設定は、6 章でまとめて行います。

## 4. 最初の起動と設定

最初の 1 回だけ、Pi を家庭 LAN につないで、更新と道具の追加をします。Pi は 6 章の終わりまで家庭 LAN に置いておきます。

**ユーザーがすること**:

1. microSD カードを Pi に入れ、Pi の Ethernet を家庭 LAN につなぎ、電源を入れます。モニタとキーボードでログインするか、
   ホストから `ssh pi@pi-board-lab.local` で入ります（mDNS が使えない LAN では、ルーターの画面でアドレスを調べます）。
2. 更新して、ボードを扱う道具を入れます。

   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y picocom v4l-utils ffmpeg usbutils
   ```

3. ネットワークの設定を 2 つ作ります。Raspberry Pi OS は NetworkManager を使います。
   - `board-lab`: 検証用ネットワーク用の固定アドレス。起動時に使います。
   - `lan`: 更新のときだけ使う DHCP の設定。起動時には使いません（10 章）。

   ```bash
   sudo nmcli con add type ethernet ifname eth0 con-name board-lab \
     ipv4.method manual ipv4.addresses 10.10.170.2/24 \
     connection.autoconnect yes connection.autoconnect-priority 10
   sudo nmcli con add type ethernet ifname eth0 con-name lan \
     ipv4.method auto connection.autoconnect no
   nmcli -t -f NAME con show | grep -qx 'Wired connection 1' && sudo nmcli con delete 'Wired connection 1'
   ```

   いまは家庭 LAN につながっている設定のまま使い続けます。`board-lab` は次に起動したときに使われます。

4. Pi のホスト鍵の指紋を控えます。8 章で、Claude が test-vm から取った鍵と比べます。

   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

5. シリアル変換を使うユーザーが `dialout` グループに入っているか確かめます。入っていなければ `sudo usermod -aG dialout pi` で足し、ログインし直します。

   ```bash
   id pi | grep -o dialout
   ```

## 5. 変数を書いて playbook を実行する

**ユーザーがすること**:

1. USB-Ethernet アダプタをホストの USB につなぎ、MAC アドレスを調べます。ホストで `ip -br link` を見ると、
   `enx<MAC>` という名前のインターフェースがアダプタです（例: `enx001122334455` なら `00:11:22:33:44:55`）。
   ID は `lsusb` で分かります。
2. `group_vars/all.yml` に書きます。

   ```yaml
   claude_incus_sandbox_test_usb_devices:
     - {vid: "0bda", pid: "8153", name: "USB-Ethernet (board lab)", attach: auto}
   claude_incus_sandbox_test_links:
     - {mac: "00:11:22:33:44:55", address: 10.10.170.1/24}
   claude_incus_sandbox_ssh_hosts:
     - {alias: pi-board-lab, hostname: 10.10.170.2, port: 22, user: pi,
        identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
   ```

   `attach: auto` の機器は、`ssh testctl start` / `reset` のたびに test-vm に渡されます。`test_links` の
   アドレスは、testctl が test-vm に設定します。`via: test-vm` の別名には、Claude が確認なしで `ssh` できます。

3. ボードの電源を A の方法（ホストから届くスイッチ）で操作するときは、電源スクリプトをホストに置き、変数を足します。
   スクリプトの決まりと例は [board-lab.ja.md の「ボードの電源」](../reference/board-lab.ja.md#ボードの電源) にあります。

   ```yaml
   claude_incus_sandbox_test_power_command: /usr/local/sbin/board-power
   claude_incus_sandbox_test_power_outlets:
     - {name: board1, desc: "the board under test"}
   ```

   B の方法（検証用ネットワークの PDU）なら、この 2 つは空のままにします（9.2 節）。

4. playbook を実行します。

   ```bash
   ansible-playbook -i inventory.yml site.yml -K
   ```

5. Claude Code を起動し直します。新しい CLAUDE.md に、`ssh pi-board-lab` と（A なら）`ssh testctl power` の
   説明が入ります。

## 6. 隔離とセキュリティの設定

検証用ネットワークは、外に出られないことを前提にしています。Claude は Pi に SSH で入り、Raspberry Pi OS の
最初のユーザーはパスワードなしで `sudo` できるので、Claude は Pi の root を持ちます。Pi やほかの機器に別の出口が
あると、Claude はそこを通って、許可リストを通らずに LAN やインターネットに出られます。この章の設定で、その出口を
ふさぎます。

Claude が Pi に届くようになる（7 章の配線）前に済ませます。Pi はまだ家庭 LAN にいるので、4 章と同じ方法で入ります。

| 設定 | 防ぐこと |
| --- | --- |
| Wi-Fi と Bluetooth を止め、Wi-Fi の設定を消す（6.1 節） | Pi が無線で LAN やインターネットにつながる |
| `board-lab` にゲートウェイと DNS を持たせない（6.2 節） | 検証用ネットワークに出口があるかのように振る舞う |
| SSH を公開鍵だけにする（6.3 節） | パスワードを推測して Pi に入られる |
| 外につなぐサービスを止める（6.4 節） | Pi のほうから外のサービスにつなぐ |
| `sudo` を制限する（任意、6.5 節） | Claude が上の設定を元に戻す |
| 配線の決まり（6.6 節） | 検証用ネットワークがほかのネットワークにつながる。Claude が Pi やホストの電源を切る |

### 6.1 Wi-Fi と Bluetooth を止める

**ユーザーがすること**:

1. 保存されている Wi-Fi の設定を消します。OS を書くときに無線 LAN を設定した場合も、ここで消えます。

   ```bash
   nmcli -t -f NAME,TYPE con show | awk -F: '$2 == "802-11-wireless" {print $1}' |
     while read -r c; do sudo nmcli con delete "$c"; done
   ```

2. Wi-Fi と Bluetooth のハードウェアを止めます。`/boot/firmware/config.txt` の最後に足します（次の起動から効きます）。

   ```bash
   printf 'dtoverlay=disable-wifi\ndtoverlay=disable-bt\n' | sudo tee -a /boot/firmware/config.txt
   ```

**補足**: 1 と 2 の両方を行います。2 だけだと、Claude が `sudo` で `config.txt` を戻して再起動すれば、
保存された設定でつなぎ直せます。1 だけだと、パスワードの要らない Wi-Fi に Claude がつなげます。

### 6.2 検証用ネットワークに出口を作らない

**ユーザーがすること**: `board-lab` の設定に、ゲートウェイ、DNS、IPv6 を持たせません。

```bash
sudo nmcli con mod board-lab ipv4.gateway '' ipv4.dns '' ipv4.never-default yes ipv6.method disabled
```

### 6.3 SSH は公開鍵だけ

**ユーザーがすること**:

1. パスワードでのログインを止めます。

   ```bash
   printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' |
     sudo tee /etc/ssh/sshd_config.d/10-board-lab.conf
   sudo systemctl reload ssh
   sudo sshd -T | grep -E '^(passwordauthentication|kbdinteractiveauthentication) '   # どちらも no
   ```

2. `~/.ssh/authorized_keys` に、Claude の鍵とユーザーの鍵の 2 行だけがあることを確かめます。

   ```bash
   cat ~/.ssh/authorized_keys
   ```

### 6.4 外につなぐサービスを止める

**ユーザーがすること**: Raspberry Pi Connect（`rpi-connect`、`rpi-connect-lite`）が入っていれば消します。

```bash
dpkg -l 'rpi-connect*' 2>/dev/null | grep '^ii' && sudo apt purge -y 'rpi-connect*'
```

ほかに外のサービスにつなぐもの（クラウドのエージェントなど）を入れた場合も止めます。

### 6.5 sudo を制限する（任意）

Claude は Pi の root を持っているので、6.1〜6.4 の設定を元に戻せます。戻せないようにするには、`pi` が
パスワードなしで `sudo` できる設定を消します。

**ユーザーがすること**:

```bash
sudo grep -l NOPASSWD /etc/sudoers.d/*       # Raspberry Pi OS では多くは 010_pi-nopasswd
sudo rm /etc/sudoers.d/010_pi-nopasswd
sudo -k; sudo true                            # パスワードを聞かれることを確かめる
```

**補足**: そのかわり、Claude は Pi でパッケージを入れるなどの root の作業ができなくなります（シリアル、HDMI
キャプチャ、ネットワークの読み取りは `dialout` や `video` グループで足ります）。root の作業はユーザーがコンソールで
行います。どちらにするかは、Pi で Claude に何をさせるかで決めます。

### 6.6 配線の決まり

7 章の配線では、次の決まりを守ります。

- 検証用ネットワークにつなぐのは、ホストのアダプタ、Pi、ボード、（B の方法なら）PDU だけです。上流（家庭や社内の
  LAN、インターネット）にはつなぎません。
- ボードに Wi-Fi や LTE があれば、そこから外に出られます。使わないなら、ボードの側で止めるか、アンテナを外します。
- B の方法の PDU には、ボードだけをつなぎます。Claude は PDU のどのコンセントでも操作できるので、Pi やホストなど、
  電源を切られては困るものはつなぎません。

最後に、Pi の電源を切ります（`sudo poweroff`）。次に起動すると、6.1 と 6.2 の設定で、`board-lab` の固定アドレスで
立ち上がります。

## 7. 配線する

**ユーザーがすること**: 6.6 節の決まりに従ってつなぎます。

1. ホストにつないだ USB-Ethernet アダプタを、検証用ネットワークのスイッチにつなぎます。
2. Pi の Ethernet を家庭 LAN から外して、スイッチにつなぎます。ボードの Ethernet（あれば）と、B の方法なら PDU もつなぎます。
3. シリアル変換をボードのデバッグ UART（GND、TX、RX。電源のピンはつなぎません）と Pi の USB に、HDMI
   キャプチャをボードの HDMI と Pi の USB 3.0 ポート（青）につなぎます。
4. ボードの電源を、A ならホストから届くスイッチのコンセントに、B なら PDU のコンセントにつなぎます。
5. Pi の電源を入れます。

## 8. Pi に届くか確かめる

**Claude への指示**:

> test-vm を reset して、pi-board-lab に入れるか確かめて。Pi のホスト鍵の指紋も見せて。6 章の隔離の設定が効いているかも確かめて

**Claude がすること**:

1. test-vm を初期状態で起動します。アダプタが渡され、`10.10.170.1/24` が設定されます。
2. test-vm から Pi に ping が通るか確かめます。
3. test-vm で Pi のホスト鍵を取り、指紋を見せて、ユーザーに確認を求めます。
4. 確認がとれたら、ホスト鍵を work-vm の `~/.ssh/known_hosts` に登録し、`/build/pi-ssh/known_hosts` にも控えます。
5. `ssh pi-board-lab` で Pi に入り、シリアル変換と HDMI キャプチャが見えるか確かめます。
6. 6 章の設定が効いているか確かめます。デフォルトルートがない、無線のインターフェースと Wi-Fi の設定がない、
   SSH が公開鍵だけを受け付ける（`Permission denied (publickey)`）、の 3 つです。違っていれば知らせます。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
ssh testctl reset
ssh testctl usb-list                       # アダプタを渡しているか
ssh test-vm ip -br addr                    # enx... に 10.10.170.1/24
ssh test-vm ping -c 3 10.10.170.2
ssh test-vm ssh-keyscan -t ed25519 10.10.170.2 > /build/pi-ssh/known_hosts
ssh-keygen -lf /build/pi-ssh/known_hosts   # この指紋をユーザーに見せる
# ユーザーが確認したあと
cat /build/pi-ssh/known_hosts >> ~/.ssh/known_hosts
ssh pi-board-lab 'uname -a; ls -l /dev/ttyUSB* /dev/video*; v4l2-ctl --list-devices'
# 6 章の隔離
ssh pi-board-lab 'ip route; ip -br link; nmcli -t -f NAME,TYPE con show'   # default なし、wlan0 なし
ssh test-vm -- ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
  -o PreferredAuthentications=password,keyboard-interactive pi@10.10.170.2 true
```

</details>

**Claude からの相談**: 「Pi のホスト鍵の指紋は `SHA256:...` です。Pi のコンソールで控えた指紋と同じか確かめてください。」

**ユーザーがすること**: 4 章で控えた指紋と比べて、同じなら Claude に伝えます。違えば登録させず、配線と
アドレスを見直します（同じアドレスの別の機器が答えているかもしれません）。

**補足**: work-vm の `~/.ssh` は、`scripts/restore-baseline.sh` で元に戻ります。復元したあとは、
`/build/pi-ssh/known_hosts` の行を `~/.ssh/known_hosts` に足し直すよう Claude に頼みます。

## 9. 例: ボードの起動ログを取る

### 9.1 電源をホストから操作する（A）

**Claude への指示**:

> board1 の電源を入れ直して、シリアルコンソールに出る起動ログを 60 秒取って

**Claude がすること**:

1. 使えるコンセントと今の状態を確かめます。
2. Pi でシリアルポートを設定し、読み始めてから、電源を入れ直します（切って、3 秒待って、入れる）。
3. 取ったログを `/workspace` に置き、要点をまとめます。
4. HDMI の画面も要るときは、キャプチャから 1 枚取ります。

<details>
<summary>Claude が実行するコマンド</summary>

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

**ユーザーがすること**: 承認するものはありません（`ssh testctl` と `ssh pi-board-lab` はあらかじめ許可されています）。

**補足**:

- `cycle` の待ち時間は 1〜60 秒で、省くと `claude_incus_sandbox_test_power_cycle_seconds` です。
- `ssh testctl stop`、`reset`、自動停止では、testctl がすべてのコンセントを切ります。`reset` のあとで
  ボードが要るときは、Claude が電源を入れ直します。
- ボーレートやデバイス名（`/dev/ttyUSB0`、`/dev/ttyACM0`）はボードとシリアル変換によって違います。ボードの
  プロジェクトの CLAUDE.md に書いておくと、Claude が毎回調べずに済みます。

### 9.2 電源を検証用ネットワークの PDU で操作する（B）

PDU の API や操作のしかたは機種によって違うので、生成される CLAUDE.md には書かれません。

**ユーザーがすること**:

1. PDU に固定アドレス（例 `10.10.170.3`）を設定し、コンセントの操作以外の機能（クラウドサービス、NTP、メール）を切ります。
2. ボードのプロジェクトの CLAUDE.md に、PDU のアドレス、コンセントとボードの対応、操作のしかた（たとえば HTTP の API の
   URL）を書きます。認証情報はリポジトリに入れず、work-vm の `/build` の下のファイル（例 `/build/pdu/curlrc`）に置きます。

**Claude への指示**:

> PDU で board1 の電源を入れ直して、シリアルコンソールの起動ログを 60 秒取って

**Claude がすること**: 9.1 節と同じ手順で、電源の操作だけを test-vm から PDU に送ります。操作を小さなスクリプトに
まとめるよう頼むと、ボードのプロジェクトに置きます。

<details>
<summary>Claude が実行するコマンド（HTTP の API を持つ PDU の例。形は架空のものです）</summary>

```bash
# /build/pdu/curlrc: user = "admin:password"（パスワードはコマンドラインに出さず、標準入力で渡す）
ssh test-vm curl -sS --fail --max-time 10 -K - -X POST http://10.10.170.3/api/outlets/1/off < /build/pdu/curlrc
sleep 3
ssh test-vm curl -sS --fail --max-time 10 -K - -X POST http://10.10.170.3/api/outlets/1/on < /build/pdu/curlrc
```

</details>

**補足**: B の方法では、test-vm を止めても、ボードの電源は切れません（ホストから PDU に届かないため）。
切っておきたいときは、`ssh testctl stop` の前に切るよう Claude に頼みます。

## 10. Pi を更新する

検証用ネットワークは外に出られないので、Pi はそこでは更新できません。月に 1 回など、そのときだけ家庭 LAN に
つなぎます。

**ユーザーがすること**:

1. Pi の Ethernet ケーブルを、検証用ネットワークのスイッチから家庭 LAN に差し替えます。
2. Pi のコンソール（モニタとキーボード）で、DHCP の設定に切り替えて更新し、固定アドレスの設定に戻します。

   ```bash
   sudo nmcli con up lan
   sudo apt update && sudo apt full-upgrade -y
   sudo nmcli con up board-lab
   ```

3. ケーブルを検証用ネットワークのスイッチに戻します。カーネルが更新されたときは再起動します。

6.1 節で Wi-Fi の設定を消し、ハードウェアを止めているので、更新のあいだも Pi は有線だけでつながります。
更新のあとで `/boot/firmware/config.txt` の `dtoverlay=disable-wifi` と `dtoverlay=disable-bt` が残っているか確かめます。

**補足**: 家庭 LAN にいる間、Claude が鍵を持つ機器がその LAN にいることになります（Claude 自身は work-vm から
そこには届きません）。終わったらすぐに戻します。

## 11. 片付け

| 対象 | 誰が | 方法 |
| --- | --- | --- |
| テスト後の test-vm とボードの電源 | Claude（ユーザーが頼む） | `ssh testctl stop`。A ならコンセントも切れる。B なら先に PDU で切る |
| Pi | ユーザー | つないだままでかまいません。test-vm が止まっている間は、Claude は Pi に届きません |
| Claude の鍵 | Claude（ユーザーが頼む） | Pi の `~/.ssh/authorized_keys` から行を消し、`/build/pi-ssh` を消す |
| ボードラボ全体 | ユーザー（ホスト） | 5 章の変数を消して playbook を実行。CLAUDE.md の説明も消える |

## 12. よくあるつまずき

| 症状 | 原因と対処 |
| --- | --- |
| `ssh pi-board-lab` がタイムアウトする | test-vm が止まっている（`ssh testctl status`）。または Pi の電源が入っていない、固定アドレスが違う |
| test-vm に `10.10.170.1` が付かない | アダプタが渡されていない（`ssh testctl usb-list`）。`test_links` の MAC がアダプタと違う |
| `Host key verification failed` | Pi のホスト鍵を登録していない、または `restore-baseline.sh` で消えた。`/build/pi-ssh/known_hosts` から足し直す（8 章） |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | Pi の OS を書き直した、または別の機器が同じアドレスにいる。指紋をコンソールで確かめてから登録し直す |
| `/dev/ttyUSB0` が `Permission denied` | Pi のユーザーが `dialout` に入っていない（4 章） |
| シリアルが文字化けする | ボーレートが違う。または TX と RX が逆、GND がつながっていない |
| ボードの電源を切っても Pi が落ちる、ボードが落ちきらない | ボードと Pi が USB の 5V でつながっている。パワーブロッカーを挟む（1 章） |
| `ssh testctl power` が拒否される | コンセントの名前が `claude_incus_sandbox_test_power_outlets` にない。または電源スクリプトかその上のディレクトリが root 以外から書ける（[board-lab.ja.md](../reference/board-lab.ja.md)） |
| Pi で `apt` が失敗する | 検証用ネットワークは外に出られない。10 章の手順で更新する |
| 8 章の確認でデフォルトルートや `wlan0` が見える | 6.1 節、6.2 節の設定が効いていない。Pi を家庭 LAN から外したまま、コンソールで設定し直して再起動する |
| Claude が Pi でパッケージを入れられない | 6.5 節で `sudo` を制限した。ユーザーがコンソールで入れる |
