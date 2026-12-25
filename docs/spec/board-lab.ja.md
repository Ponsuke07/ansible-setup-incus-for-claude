# 仕様: 組み込みボードの検証環境 (board-lab)

英語版は `board-lab.md` です。使い方は [../reference/board-lab.ja.md](../reference/board-lab.ja.md) にあります。

[3 層構成](three-tier.ja.md) の任意の拡張で、既定では無効です。test-vm と Raspberry Pi で組み込みボードをデバッグする環境のうち、この playbook が受け持つ部分の仕様です。Pi 自体の設定 (PiKVM のような KVM over IP、シリアル、キャプチャ) は playbook の外で行います。

## 構成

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

- Pi とボードにつながる経路は、test-vm を経由する SSH だけです。
- test-vm は外へ通信できません。Pi とボードも外へ出られません。
- ボードの電源は、(A) ホストから届くスイッチを testctl が操作するか、(B) board-lab ネットワークの PDU を Claude が操作するかのどちらかです (5 章)。

## 前提

- Pi の Wi-Fi は止めます。Pi の有線は USB-Ethernet アダプタだけにつなぎ、ほかの LAN にはつなぎません。
- Pi にはデフォルトゲートウェイを設定しません。
- Claude は test-vm で root を使えます。test-vm の中の制限 (sshd の PermitOpen など) は境界になりません。境界は物理的な配線と、test ブリッジの ACL です。

## 1. work-vm から Pi への SSH

既存の `claude_incus_sandbox_ssh_hosts` の項目に `via: test-vm` を書けます。

```yaml
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.170.2, port: 22, user: pi,
     identity_file: /build/pi-ssh/id_ed25519, via: test-vm}
```

- `via: test-vm` の項目は、ProxyCommand (tinyproxy) の代わりに `ProxyJump test-vm` を書きます。
- 許可リスト (`allowed_domains`) には入れません。tinyproxy を通らないからです。
- 管理設定の `ssh <alias> *` の許可と、ssh / scp のガードは今のまま使えます。ProxyJump は ssh_config に書くので、コマンドラインの `-J` は今までどおり拒否します。
- Pi のホスト鍵は今までどおり `~/.ssh/known_hosts` で固定します。
- test-vm の sshd は Ubuntu の既定で TCP 転送を許可しているので、変更しません。

## 2. test-vm が止まっているときの表示

`Host test-vm` の接続に、小さなスクリプト `claude-test-vm-connect` (work-vm の /usr/local/bin) を挟みます。

```
Host test-vm
  ProxyCommand /usr/local/bin/claude-test-vm-connect %h %p
```

- `nc` で中継します。nc が接続の失敗を報告したときだけ、`ssh testctl status` の出力を標準エラーに出します。
- 先に 22 番を確かめることはしません。test-vm の sshd (OpenSSH 10) は、認証のない接続を接続元ごとに数えます (PerSourcePenalties)。確認の接続を重ねると、scp を続けたときに work-vm が拒否されることがあります。
- `ssh pi-board-lab` も test-vm を経由するので、同じ表示が出ます。test-vm が止まっているのを、Pi やボードの故障と取り違えずに済みます。

## 3. test-vm の USB-Ethernet アダプタ

### アドレス

変数 `claude_incus_sandbox_test_links` に、アダプタの MAC アドレスとアドレスを書きます。既定は空で、何も変わりません。

```yaml
claude_incus_sandbox_test_links:
  - {mac: "00:11:22:33:44:55", address: 10.10.170.1/24}
```

- 値は testctl の設定 (`/etc/claude-incus-sandbox/<project>.conf`) に `LINK=<mac> <address>` として入ります。
- testctl は `start`、`reset`、`attach-usb` のあと、netplan の設定 (`/etc/netplan/60-claude-test-links.yaml`) を `incus file push` で test-vm に書き、`netplan generate` と `networkctl reload` を流します。MAC で照合してアドレスだけを付けます。ゲートウェイと DNS は付けません。起動時にこのリンクを待つことはしません。
- `netplan apply` は使いません。test bridge 側の test-vm 自身のリンクから、アドレスが外れたからです。
- umask 077 は設定ファイルを書くときだけにします。systemd-networkd は systemd-network ユーザーで動くので、`netplan generate` が作るファイルを読める必要があります。
- このファイルは、test-vm の中での再起動 (`restart`) では残ります。`reset` で消えますが、testctl がまた書きます。
- このファイルを `clean` スナップショットに入れる方法は採りません。05_test_vm.yml は最初の構築のあと test-vm に触れないうえ、`clean` を撮り直すと、`start` で戻る停止時の状態が失われるからです。

### 自動で渡す

`claude_incus_sandbox_test_usb_devices` の項目に `attach: auto` を書けます。

- `ssh testctl start` と `reset` のあと、testctl が `attach: auto` の機器を渡します。
- その機器がホストにないとき、または同じ ID の機器がホストに 2 つ以上あるとき (Incus がどちらを取るか決まらない) は、警告を出して続けます。
- `stop` では、今までどおりすべての USB 機器をホストに戻します。
- playbook を流しても、testctl が渡した USB 機器はそのまま残します。instance モジュールは test-vm の機器を書いたとおりに揃えるので、流すたびにアダプタを取り上げてしまっていました。

## 4. board-lab ネットワークのアドレス

家庭や社内の LAN とは別の、専用の範囲を使います。

- 理由: ほかの LAN と同じ範囲だと、Pi をその LAN につないだままにしたときや、アドレスを打ち間違えたときに気づきにくいからです。
- playbook のブリッジと重ねないでください。work ブリッジ `10.10.130.0/24`、test ブリッジ `10.10.140.0/24`、チケットを使うなら `10.10.150.0/24` (コンテナの Forgejo) と `10.10.160.0/24` (ホストのランナーの VM) です。
- link が work ブリッジか test ブリッジと重なると、playbook は止まります。test-vm が work-vm (または自分のブリッジ) への返事を、アダプタから出してしまうからです。
- 例では `10.10.170.0/24` を使います。test-vm は `.1`、Pi は `.2`、PDU は `.3`、ボードは `.10` からです。
- 範囲は変数の値で、既定値はありません。

## 5. ボードの電源

スイッチの置き方は 2 通りあり、検証環境に合わせて選びます。

| | (A) ホストから届くスイッチ | (B) board-lab ネットワークの PDU |
| --- | --- | --- |
| 操作するもの | ホストの testctl (ユーザーのスクリプト) | Claude (test-vm から) |
| Claude が操作できるコンセント | 許可したものだけ | PDU のすべて |
| スイッチの認証情報 | ホストだけ | Claude も知る |
| test-vm の停止、reset、期限切れで切る | 切る | 切らない |
| ホストに置くもの | スクリプトとその設定 | なし |

(B) は、ボードだけに給電する PDU のための置き方です。そうであれば PDU のコンセントはすべてボードのもので、Claude に操作させてはいけないものがありません。ほかの機器にも給電するスイッチは (A) にします。

### (A) コマンド

```
ssh testctl power-list                       操作できるコンセントとその状態
ssh testctl power <name> on|off|status
ssh testctl power <name> cycle [<seconds>]   切る、待つ (1〜60 秒。既定は下の変数)、入れる
```

### (A) 変数

```yaml
# ホストのスクリプト。空なら電源の操作はしない (既定)
claude_incus_sandbox_test_power_command: ""
# 操作してよいコンセント (名前だけ。どのコンセントかはスクリプト側の設定で対応付ける)
claude_incus_sandbox_test_power_outlets: []        # 例: [{name: board1, desc: "the board under test"}]
claude_incus_sandbox_test_power_cycle_seconds: 5     # 1〜60
```

### (A) ホストのスクリプトの呼び方

- testctl (root) が `<command> <name> on|off|status` を呼びます。`<name>` は許可したコンセントの名前だけです。
- スクリプトと、その上のすべてのディレクトリ (シンボリックリンクの先も) が root の持ち物で、ほかの誰も書けないときだけ呼びます。
- 終了コード 0 が成功、それ以外は失敗です。`status` は `on` か `off` を 1 行で出します。
- 30 秒で打ち切ります。
- `cycle` は testctl が `off`、待つ、`on` の順に呼んで実現します。スクリプトに `cycle` は要りません。切っておく時間はボードによって違うので、待つ秒数は呼ぶたびに指定できます。待つ間は testctl のロックを持つので、上限は 60 秒にします。
- スイッチの機種に依存する部分 (API の形、アドレス、認証情報) は、すべてスクリプトとその設定ファイルに閉じ込めます。playbook はスクリプトを配らず、パスを変数で受け取るだけです。
- 操作はすべて journal に残します (`logger -t claude-testctl`。誰が、どのコンセントを、結果)。

### (A) test-vm の操作とボードの電源

| 操作 | ボードの電源 |
| --- | --- |
| `stop` | すべてのコンセントを切る |
| 期限切れの自動停止 | 切る (止まった test-vm の先でボードが動き続けないように) |
| `reset` | 切る (新しい試験をボードの電源が切れた状態から始める) |
| `start`、`restart` | 変えない |
| test-vm が自分で止まったとき (中での poweroff、クラッシュ) | タイマーが一度だけ切る |

- `power on` と `cycle` は、test-vm が動いているときだけ使えます。
- 切るのに失敗しても test-vm の操作は続け、失敗を `last stop` に残します。

### (B) board-lab ネットワークの PDU

- playbook には何も足しません。`claude_incus_sandbox_test_power_command` は空のままです。Claude は、ネットワーク上のほかの機器と同じように test-vm から PDU を操作します (HTTP の API なら `ssh test-vm curl ...`、SSH を持つ PDU なら `via: test-vm` の項目)。
- 切る操作を test-vm の中に移す方法 (testctl が止める前にスクリプトを test-vm に送って動かす) は採りません。結局、認証情報が test-vm に入るうえ、test-vm が自分で止まったときには切れないからです。(B) では、切るのはセッションの役目です。

## 6. Pi の更新

board-lab ネットワークは外へ出られないので、Pi はそこでは更新できません。playbook はこれを変えません。

- 更新のときだけ、Pi をインターネットにつながるネットワークに一時的につなぐのがいちばん簡単です。その間は Claude がシェルを持つ機器がそのネットワークに届くので、短く済ませます。
- 採らなかった方法:
  - 常につないだまま、Claude のコマンドを制限する: Claude は Pi で root を持ち (設定の適用に必要)、制限を外せます。Pi がそのネットワークの機器に届くことにもなります。
  - test-vm に apt リポジトリを置く: ほかのディストリビューションで動く Pi (たとえば Arch Linux ARM ベースの PiKVM OS) には合いません。work-vm でパッケージを集めるにも、そのミラーを許可リストに入れる必要があります。

## 7. ホストから Pi へ

ユーザーが、ホストから Pi の SSH と Web UI を使えるようにします。ホストは `incus exec` で test-vm を経由して中継します。ACL と配線は変えません。

- `claude_incus_sandbox_test_links` が空でなければ、ホストに中継スクリプト `/usr/local/bin/claude-test-vm-relay-<project>` を入れます。
  - `claude-test-vm-relay-<project> <host> <port>` は `incus --project <project> exec <test-vm> -- nc <host> <port>` を動かします。
  - 引数は、アドレスとポート番号の形のものだけを受け付けます。
  - test-vm が止まっていれば、`ssh testctl status` と同じ内容を出して失敗します。
  - 使えるのは、Incus を操作できるホストのユーザー (incus-admin グループ) です。
- 文書に、ホストの ssh の設定例を載せます。
- Web UI は、SSH のポート転送で使います: `ssh -N -L 18443:localhost:443 pi-board-lab` のあと、ブラウザで `https://localhost:18443` を開きます (8443 はホストの Incus の API が使っていることが多いからです)。
- 安全性:
  - 中継する test-vm では Claude が root を持っています。test-vm の中の nc は信用しません。
  - Pi のホスト鍵をホストの known_hosts に固定するので、中継は通信を読めず、変えられません。Web UI も SSH の中を通るので同じです。
  - Pi とボードからホストへの経路はできません。中継が運ぶのは、ホストが開いた接続だけです。
- 制限: 使えるのは、test-vm が動いていてアダプタを渡している間だけです (`attach: auto` なら、`start` と `reset` のあとは渡っています)。止まっているときは、Pi の画面とキーボード (HDMI) を使います。

## 試験

`tests/check_sandbox.sh` (統合テスト) は、存在しないアダプタと、状態をファイルに書く偽の電源スクリプトで、次を確かめます。

- testctl が書く netplan の設定、`attach: auto` の機器がないときの警告、`via: test-vm` の SSH (ProxyJump)、コマンドラインの `-J` の拒否。
- ホストの中継: test-vm の中のポートにつながること、不正な引数を拒否すること。
- (A) の電源: `power-list`、`on`、`status`、`cycle` (秒数の指定と、範囲外の拒否も)、許可していないコンセントや操作の拒否、journal、期限切れの自動停止と `stop` で切ること、test-vm が止まっているときの `on` の拒否、スクリプトが失敗しても `stop` が続くこと (と `last stop` の表示)。

実機では、playbook の適用のあとに `ssh testctl reset`、`ssh pi-board-lab`、ボードの電源の操作 (A: `ssh testctl power board1 cycle`、B: test-vm から PDU を操作) を確かめます。
