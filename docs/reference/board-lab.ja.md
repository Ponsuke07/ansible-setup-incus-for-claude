# 組み込みボードの検証環境

英語版は `board-lab.md` です。

test-vm に USB-Ethernet アダプタを渡し、隔離したネットワークで Raspberry Pi (たとえば PiKVM のような KVM over IP。HDMI キャプチャ、USB のキーボード・マウス・ストレージ、シリアル) とボードにつなげます。Claude は test-vm を経由して Pi に入ります。どれも既定では無効です。Raspberry Pi 4 を使い、機材の用意から順に組む手順は [tutorial-board-lab.ja.md](../tutorial/tutorial-board-lab.ja.md) にあります。

ボードの電源は、次のどちらかで操作します (「ボードの電源」)。

- **ホストから届くスイッチ** (たとえば家庭 LAN にあるもの): `ssh testctl power` でホストがユーザーのスクリプトを動かします。Claude は許可したコンセントだけを操作でき、test-vm が止まるときは testctl が電源を切ります。
- **board-lab ネットワークの PDU**: Claude が test-vm から直接操作します。ホストには何も入れませんが、test-vm が止まってもボードの電源は切れません。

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

## 配線

- アダプタをホストの USB につなぎ、Pi とボード (PDU を置くなら PDU も) をその先につなぎます (直結か、専用の小さなスイッチ)。このネットワークには、ほかに何もつなぎません。上流への接続、Pi の Wi-Fi、Pi のデフォルトゲートウェイはなしにします。
- Pi の電源はボードに左右されないもの (PoE など) にします。Pi の USB-C とボードをつなぐケーブルには、VBUS を切るパワーブロッカーを挟みます。挟まないと、ボードの電源を切ったときに Pi が落ちることがあります。
- board-lab ネットワークに PDU を置くなら、つなぐのはボードだけにします。Pi やホストなど、Claude に電源を切られては困るものはつなぎません。

## 変数 (group_vars/all.yml)

```yaml
claude_incus_sandbox_test_usb_devices:
  - {vid: "0bda", pid: "8153", name: "USB-Ethernet (board lab)", attach: auto}
claude_incus_sandbox_test_links:
  - {mac: "00:11:22:33:44:55", address: 10.10.170.1/24}   # アダプタの MAC
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.170.2, port: 22, user: pi,
     identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
# ホストから届くスイッチのときだけ:
claude_incus_sandbox_test_power_command: /usr/local/sbin/board-power
claude_incus_sandbox_test_power_outlets:
  - {name: board1, desc: "the board under test"}
```

- アダプタの MAC は、`ssh testctl attach-usb <vid:pid>` のあとに test-vm で `ip link` を見ると分かります (インターフェース名 `enx<mac>`)。渡す前なら、ホストの `ip link` でも分かります。
- アドレスの範囲は、ほかで使っていないものにします。家庭や社内の LAN の範囲や、playbook のブリッジ (work ブリッジ `10.10.130.0/24`、test ブリッジ `10.10.140.0/24`、チケットを使うなら `10.10.150.0/24` と `10.10.160.0/24`) とは重ねません。このページでは `10.10.170.0/24` を使います。test-vm は `.1`、Pi は `.2`、PDU は `.3`、ボードは `.10` からです。
- `identity_file` の鍵は Claude のものです。work-vm で作り、公開鍵を Pi に登録します。Pi のホスト鍵は work-vm の `~/.ssh/known_hosts` に登録します (指紋は Pi のコンソールで確かめます)。

## testctl がすること

- `start` / `reset`: `attach: auto` の機器を渡し (ホストになければ警告)、test-vm に `/etc/netplan/60-claude-test-links.yaml` を書いて `netplan generate` と `networkctl reload` を流します。`attach-usb` のあとにも書き直します。
- `claude_incus_sandbox_test_power_command` を設定したとき: `stop`、`reset`、期限切れの自動停止では、test-vm を止める前にすべてのコンセントを切ります。失敗したら表示して `last stop` に残し、test-vm の操作は続けます。
- `power-list`、`power <name> on|off|status`、`power <name> cycle [<seconds>]`: `claude_incus_sandbox_test_power_outlets` のコンセントだけを操作します。`cycle` は、切る、待つ、入れる、の順です。待つ秒数は `<seconds>` (1〜60) で、省くと `claude_incus_sandbox_test_power_cycle_seconds` です。
- スクリプトの呼び出しは journal に残ります: `journalctl -t claude-testctl`。

## ボードの電源

### ホストから届くスイッチ: 電源スクリプト

スイッチによって違うので、playbook は配りません。testctl が root で次のように呼びます。

```
<claude_incus_sandbox_test_power_command> <name> on|off|status
```

- `<name>` は許可したコンセントの名前だけです。スクリプトが、スイッチのコンセントに対応付けます。
- 成功なら終了コード 0 を返します。`status` は `on` か `off` を出します。
- 30 秒で打ち切ります。環境変数は PATH だけです。
- スクリプトと、その上のすべてのディレクトリ (シンボリックリンクの先も) は、root の持ち物で、root だけが書けるようにします。そうでなければ testctl は呼びません。
- スイッチのアドレスと認証情報は、root だけが読めるファイルに置きます。work-vm には置きません。

HTTP の API を持つスイッチの例です (リクエストの形は架空のものです。お使いのスイッチの API に合わせてください)。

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
api() {  # パスワードはコマンドラインではなく標準入力で渡す
  printf 'user = "%s"\n' "$auth" | curl -sS --fail --max-time 10 -K - "$@"
}
case "$2" in
  on|off) api -X POST "http://$server/api/outlets/$p/$2" >/dev/null ;;
  status) api "http://$server/api/outlets/$p" | grep -oE '"state": *"(on|off)"' | grep -oE 'on|off' ;;
  *) exit 2 ;;
esac
```

### board-lab ネットワークの PDU

`claude_incus_sandbox_test_power_command` は空のままにします。Claude は、同じネットワークにいる test-vm から PDU を操作します。HTTP の API なら `ssh test-vm curl ...`、SSH を持つ PDU なら `claude_incus_sandbox_ssh_hosts` の `via: test-vm` の項目を使います。

- Claude は PDU の認証情報を知り、そのどのコンセントでも操作できます。それで問題ないのは、PDU がボードだけに給電しているからです (「配線」)。
- test-vm の停止、reset、期限切れの自動停止で、ボードの電源は切れません。ホストから PDU に届かないからです。切っておきたいときは、`ssh testctl stop` の前に切ります。
- 生成される CLAUDE.md には PDU のことは書かれません。PDU のアドレス、コンセント、操作のしかたは、Claude が読むところ (たとえばボードのプロジェクトの CLAUDE.md) に書き、操作用の小さなスクリプトもそこに置きます。認証情報はリポジトリに入れず、`/build` の下のファイルなどに置きます。
- PDU の、コンセントの操作以外の機能 (クラウドサービス、NTP、メール) は切っておきます。どのみちこのネットワークは外につながりません。

## ホストから Pi へ

`claude_incus_sandbox_test_links` を設定すると、ホストに `/usr/local/bin/claude-test-vm-relay-<project>` が入ります。`incus exec` で test-vm の中の `nc` を動かす中継です。Incus を使えるホストのユーザーが使えます。ホストのユーザーの `~/.ssh/config` に次のように書きます。

```
Host pi-board-lab
  HostName 10.10.170.2
  User pi
  ProxyCommand /usr/local/bin/claude-test-vm-relay-claude-sandbox %h %p
```

- Web UI: `ssh -N -L 18443:localhost:443 pi-board-lab` のあと、`https://localhost:18443` を開きます (8443 はホストの Incus の API が使っていることがあるので避けます)。
- 中継する test-vm では、Claude が root を持っています。Pi のホスト鍵をホストの known_hosts に固定し、ほかの通信は (上のように) SSH の中を通します。そうすれば、中継は通信を読めず、変えられません。
- 使えるのは、test-vm が動いていてアダプタを渡している間だけです。それ以外のときは、Pi の画面とキーボードを使います。

## Pi の更新

board-lab ネットワークは外へ出られないので、Pi はそこでは更新をダウンロードできません。playbook は更新を扱いません。更新のときだけ Pi をインターネットにつながるネットワークにつなぐ (終わったら外します。その間は Claude が操作できる機器がそのネットワークに届きます) か、パッケージを Pi にコピーします。

---

仕様 (playbook を直すとき向け): [../spec/board-lab.ja.md](../spec/board-lab.ja.md)
