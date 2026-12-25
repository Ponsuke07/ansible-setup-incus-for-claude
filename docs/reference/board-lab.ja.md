# 組み込みボードの検証環境

英語版は `board-lab.md` です。設計とその理由は [../design/board-lab-design.ja.md](../design/board-lab-design.ja.md) にあります。

test-vm に USB-Ethernet アダプタを渡し、隔離したネットワークで Raspberry Pi (たとえば PiKVM。HDMI キャプチャ、USB のキーボード・マウス・ストレージ、シリアル) とボードにつなげます。Claude は test-vm を経由して Pi に入り、`ssh testctl` でボードの電源を操作します。どれも既定では無効です。

```
ホスト ── testctl power ──> 電源スイッチ (家庭 LAN) ──> ボードのコンセント
 └── test-vm ── USB-Ethernet アダプタ ── 専用のスイッチ ── Pi、ボード
        ^
 work-vm: ssh <Pi の別名> (ProxyJump test-vm)
```

## 配線

- アダプタをホストの USB につなぎ、Pi とボードをその先につなぎます (直結か、専用の小さなスイッチ)。このネットワークには、ほかに何もつなぎません。上流への接続、Pi の Wi-Fi、Pi のデフォルトゲートウェイはなしにします。
- Pi の電源はボードに左右されないもの (PoE など) にします。Pi の USB-C とボードをつなぐケーブルには、VBUS を切るパワーブロッカーを挟みます。挟まないと、ボードの電源を切ったときに Pi が落ちることがあります。

## 変数 (group_vars/all.yml)

```yaml
claude_incus_sandbox_test_usb_devices:
  - {vid: "0bda", pid: "8153", name: "USB-Ethernet (board lab)", attach: auto}
claude_incus_sandbox_test_links:
  - {mac: "00:11:22:33:44:55", address: 10.10.150.1/24}   # アダプタの MAC
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.150.2, port: 22, user: pi,
     identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
claude_incus_sandbox_test_power_command: /usr/local/sbin/board-power
claude_incus_sandbox_test_power_outlets:
  - {name: imx8, desc: "i.MX8MP EVK"}
```

- アダプタの MAC は、`ssh testctl attach-usb <vid:pid>` のあとに test-vm で `ip link` を見ると分かります (インターフェース名 `enx<mac>`)。渡す前なら、ホストの `ip link` でも分かります。
- アドレスの範囲は、ほかで使っていないもの (家庭 LAN 以外) にします。
- `identity_file` の鍵は Claude のものです。work-vm で作り、公開鍵を Pi に登録します。Pi のホスト鍵は work-vm の `~/.ssh/known_hosts` に登録します (指紋は Pi のコンソールで確かめます)。

## testctl がすること

- `start` / `reset`: `attach: auto` の機器を渡し (ホストになければ警告)、test-vm に `/etc/netplan/60-claude-test-links.yaml` を書いて `netplan generate` と `networkctl reload` を流します。`attach-usb` のあとにも書き直します。
- `stop`、`reset`、期限切れの自動停止: test-vm を止める前に、すべてのコンセントを切ります。失敗したら表示して `last stop` に残し、test-vm の操作は続けます。
- `power-list`、`power <name> on|off|cycle|status`: `claude_incus_sandbox_test_power_outlets` のコンセントだけを操作します。`cycle` は、切る、`claude_incus_sandbox_test_power_cycle_seconds` 秒待つ、入れる、の順です。
- スクリプトの呼び出しは journal に残ります: `journalctl -t claude-testctl`。

## 電源スクリプト

スイッチによって違うので、playbook は配りません。testctl が root で次のように呼びます。

```
<claude_incus_sandbox_test_power_command> <name> on|off|status
```

- `<name>` は許可したコンセントの名前だけです。スクリプトが、スイッチのコンセントに対応付けます。
- 成功なら終了コード 0 を返します。`status` は `on` か `off` を出します。
- 30 秒で打ち切ります。環境変数は PATH だけです。
- スクリプトとそのディレクトリは、root の持ち物で、root だけが書けるようにします。そうでなければ testctl は呼びません。
- スイッチのアドレスと認証情報は、root だけが読めるファイルに置きます。work-vm には置きません。

HTTP の API を持つスイッチの例です。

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
api() {  # パスワードはコマンドラインではなく標準入力で渡す
  printf 'user = "%s"\n' "$auth" | curl -sS --fail --max-time 10 -K - "http://$server/$1"
}
case "$2" in
  on) api "Set.cmd?CMD=SetPower+$p=1" >/dev/null ;;
  off) api "Set.cmd?CMD=SetPower+$p=0" >/dev/null ;;
  status) api "Set.cmd?CMD=GetPower" | grep -oi "$p=[01]" | sed 's/.*=1/on/; s/.*=0/off/' | grep . ;;
  *) exit 2 ;;
esac
```

## ホストから Pi へ

`claude_incus_sandbox_test_links` を設定すると、ホストに `/usr/local/bin/claude-test-vm-relay-<project>` が入ります。`incus exec` で test-vm の中の `nc` を動かす中継です。Incus を使えるホストのユーザーが使えます。ホストのユーザーの `~/.ssh/config` に次のように書きます。

```
Host pi-board-lab
  HostName 10.10.150.2
  User pi
  ProxyCommand /usr/local/bin/claude-test-vm-relay-claude-sandbox %h %p
```

- Web UI: `ssh -N -L 18443:localhost:443 pi-board-lab` のあと、`https://localhost:18443` を開きます (8443 はホストの Incus の API が使っていることがあるので避けます)。
- 中継する test-vm では、Claude が root を持っています。Pi のホスト鍵をホストの known_hosts に固定し、ほかの通信は (上のように) SSH の中を通します。そうすれば、中継は通信を読めず、変えられません。
- 使えるのは、test-vm が動いていてアダプタを渡している間だけです。それ以外のときは、Pi の画面とキーボードを使います。
