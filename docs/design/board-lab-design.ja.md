# 組み込みボードの検証環境 (board-lab) の設計メモ

英語版は `board-lab-design.md` です。チケット ansible-setup-incus-for-claude#1 の設計メモです。2026-12-21 にユーザーが判断しました (最後の「決定」)。

test-vm と Raspberry Pi で組み込みボードをデバッグする環境のうち、この playbook が受け持つ部分の設計です。Pi 自体の設定 (PiKVM、シリアル、キャプチャ) は別のプロジェクト board-lab が受け持ちます。

## 構成

```
ホスト
├── sshd-claude
│     testctl  強制コマンド claude-testctl   test-vm の操作と、ボードの電源 (新規)
│                └── 電源スクリプト (ユーザーが用意、認証情報もホストだけ) ──> 家庭 LAN の電源スイッチ
├── work ブリッジ
│     └── work-vm ── ssh pi-board-lab (ProxyJump test-vm) ──┐
├── test ブリッジ (外への通信なし)                           │
│     └── test-vm ───────────────────────────────────────────┘
│           └── USB-Ethernet アダプタ (attach-usb で渡す)
│                 └── board-lab ネットワーク (専用。どこにもつながない)
│                       ├── Pi (PiKVM)  HDMI キャプチャ、USB ガジェット、シリアル
│                       └── ボード      (電源は家庭 LAN のスイッチのコンセント)
└── USB-Ethernet アダプタ (ホストの USB。普段はホストが持つ)
```

- Pi とボードにつながる経路は、test-vm を経由する SSH だけです。
- test-vm は外へ通信できません。Pi とボードも外へ出られません。
- 電源スイッチは家庭 LAN にあるので、ホストの testctl から操作します。Pi やボードからは操作しません。

## 前提

- Pi の Wi-Fi は止めます。Pi の有線は USB-Ethernet アダプタだけにつなぎ、家庭 LAN にはつなぎません。
- Pi にはデフォルトゲートウェイを設定しません。
- Claude は test-vm で root を使えます。test-vm の中の制限 (sshd の PermitOpen など) は境界になりません。境界は物理的な配線と、test ブリッジの ACL です。

## 1. work-vm から Pi への SSH

既存の `claude_incus_sandbox_ssh_hosts` の項目に `via: test-vm` を足せるようにします。

```yaml
claude_incus_sandbox_ssh_hosts:
  - {alias: pi-board-lab, hostname: 10.10.150.2, port: 4022, user: pi,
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

- まず `nc -z -w 5` で test-vm の 22 番を確かめます。つながれば `exec nc %h %p` で中継します。
- つながらなければ、`ssh testctl status` の結果を標準エラーに出して終わります。
- `ssh pi-board-lab` も test-vm を経由するので、同じ表示が出ます。Pi やボードの故障と見分けられます。

## 3. test-vm の USB-Ethernet アダプタ

### アドレス

変数 `claude_incus_sandbox_test_links` で、アダプタの MAC アドレスとアドレスを指定します。既定は空で、今の動きを変えません。

```yaml
claude_incus_sandbox_test_links:
  - {mac: "ec:1a:c3:01:68:77", address: 10.10.150.1/24}
```

- 値は testctl の設定ファイル (`/etc/claude-incus-sandbox/<project>.conf`) に `LINK=<mac> <address>` として入ります。
- testctl が `start`、`reset`、`attach-usb` のあとに、test-vm に netplan の設定 (`/etc/netplan/60-claude-test-links.yaml`) を `incus file push` で書き、`netplan generate` と `networkctl reload` を流します。MAC で一致させ、アドレスだけを付けます。ゲートウェイと DNS は付けません。
- test-vm の中の再起動 (`restart`) では、書いた設定が残ります。`reset` で消えても、testctl がまた書きます。
- MAC は機器ごとに違うので、値は env/home にだけ置きます。
- `clean` スナップショットに入れる案は採りません。今の 05_test_vm.yml は初回の構築のあと test-vm に触りません。`clean` を作り直すと、止めてある test-vm の状態 (`start` で再開するもの) が消えるからです。

### 自動で渡す

`claude_incus_sandbox_test_usb_devices` の項目に `attach: auto` を足せるようにします。

- `ssh testctl start` と `reset` のあとに、`attach: auto` の機器を渡します。
- ホストに機器がなければ、警告を出して続けます。
- `stop` は今までどおり、すべての USB 機器をホストに戻します。

## 4. board-lab ネットワークのアドレス

192.168.3.0/24 (家庭 LAN と同じ範囲) をやめて、専用の 10.10.150.0/24 にします (2026-12-21 決定)。

- test-vm: 10.10.150.1、Pi: 10.10.150.2、ボード: 10.10.150.10〜
- 理由: 家庭 LAN と同じ範囲だと、Pi を家庭 LAN につないだままの誤りや、アドレスの打ち間違いに気づきにくいからです。work bridge (10.10.130.0/24) と test bridge (10.10.140.0/24) とも重なりません。
- この範囲は変数の値で、env/home にだけ置きます。next の既定には入れません。
- Pi のアドレスの変更は、board-lab 側の作業です。手順は、今のアドレスで test-vm 経由で入り、新しいアドレスを足し、新しいアドレスで入れることを確かめてから古いアドレスを消す、の順です。失敗しても、HDMI とキーボードで Pi の画面から戻せます。

## 5. ボードの電源 (testctl)

### コマンド

```
ssh testctl power-list                       操作できるコンセントと、今の状態
ssh testctl power <name> on|off|cycle|status
```

### 変数

```yaml
# ホストのスクリプト。空なら電源の操作はなし (既定)
claude_incus_sandbox_test_power_command: ""
# 操作してよいコンセント (名前だけ。コンセントの番号はスクリプトの設定に書く)
claude_incus_sandbox_test_power_outlets: []        # 例: [{name: imx8, desc: "i.MX8MP EVK"}]
claude_incus_sandbox_test_power_cycle_seconds: 5
```

### ホストのスクリプトの呼び方

- testctl (root) が `<command> <name> on|off|status` で呼びます。`<name>` は許可したコンセントの名前だけです。
- スクリプトは root の持ち物で、ほかの人が書けないことを確かめてから呼びます (設定ファイルと同じ確認)。
- 戻り値: 0 は成功、それ以外は失敗。`status` は標準出力に `on` か `off` を 1 行出します。
- 30 秒で打ち切ります。
- `cycle` は testctl が `off`、待ち、`on` の順に呼びます。
- 機種に依存する部分 (API の形、アドレス、認証情報) は、すべてスクリプトとその設定ファイルに置きます。汎用の playbook はスクリプトを配りません。この環境のスクリプトは env/home に置きます (決定 5)。
- docs に、Web API で操作するスイッチの例を載せます (認証情報は別ファイル、root だけが読める)。
- 操作は journal に残します (`logger -t claude-testctl`。誰が、どのコンセントを、結果)。

### test-vm の操作とボードの電源

| 操作 | ボードの電源 |
| --- | --- |
| `stop` | すべてのコンセントを切る (2026-12-14 決定) |
| 期限切れの自動停止 | 切る (2026-12-21 決定。止まった test-vm の先でボードが動き続けないように) |
| `reset` | 切る (2026-12-21 決定。新しい試験をボードの電源が切れた状態から始める) |
| `start`、`restart` | 変えない |

- 電源を切るのに失敗しても、test-vm の操作は続けます。`last stop` に失敗したことを書きます。
- Pi は PoE で給電されているので、この操作の対象外です。

## 6. Pi への更新

チケットでは「test-vm の apt リポジトリから入れる」としていましたが、Pi が PiKVM OS (Arch Linux ARM) になったので合いません。

更新のときだけ、Pi を家庭の Wi-Fi に一時的につなぎます (2026-12-21 決定)。playbook は変えません。手順は board-lab の README にあります。

- ユーザーが Pi で Wi-Fi のパスフレーズを入れ、Claude が `pacman -Syu` を流し、最後に Wi-Fi の設定を消して Wi-Fi を止めます。
- その間は、Claude がシェルを使える Pi から外に届きます。頻度を月 1 回程度にし、時間を短くすることで受け入れます。
- 採らなかった案:
  - Wi-Fi を常につなぎ、Claude のコマンドを制限する: Claude は Pi で root を持つ (設定の適用に必要) ので、Pi の上の制限は外せてしまいます。家庭 LAN の機器にも届きます。
  - work-vm で `pacman -Sw` で集めて送る: 許可リストに `mirror.archlinuxarm.org` と `files.pikvm.org` が要り、aarch64 用の設定も保守が要ります。

## 7. board-lab 側と env/home の後片付け

- env/home: 第 1 段階の許可 (78cab6a) を外します。
  - `allowed_domains` の `^192\.168\.3\.199$`
  - `claude_tickets_host_allowed_domains_exclude` の同じ項目
  - `ssh_hosts` の pi-board-lab は、`via: test-vm` の項目に置き換えます。
- board-lab: `board_power` ロールは Pi からスイッチに届かなくなるので外します。Pi の `/etc/kvmd/board-power.conf` (スイッチの認証情報) を消します。Web UI の GPIO メニューの電源ボタンも消えます。

## 8. ホストから Pi への経路

ユーザーがホストから Pi の SSH と Web UI を使えるようにします (2026-12-21 決定)。test-vm を `incus exec` で中継します。ACL と配線は変えません。

- playbook は、`claude_incus_sandbox_test_links` が空でないとき、ホストに中継のスクリプト `/usr/local/bin/claude-test-vm-relay-<project>` を置きます。
  - `claude-test-vm-relay-<project> <host> <port>` は `incus --project <project> exec <test-vm> -- nc <host> <port>` を実行します。
  - 引数は、アドレスとポート番号の形だけを受け付けます。
  - test-vm が止まっていれば、`ssh testctl status` と同じ情報を出して終わります。
  - 使えるのは、Incus を操作できるホストのユーザー (incus-admin グループ) です。
- ホストの ssh 設定の例を docs に載せます。

  ```
  Host pi-board-lab
    HostName 10.10.150.2
    Port 4022
    User pi
    ProxyCommand /usr/local/bin/claude-test-vm-relay-claude-sandbox %h %p
  ```

- Web UI は、SSH のポート転送で使います: `ssh -N -L 18443:localhost:443 pi-board-lab` のあと、ブラウザーで `https://localhost:18443` を開きます。
- 安全性:
  - 中継する test-vm では、Claude が root を持っています。test-vm の中の nc は信用しません。
  - Pi のホスト鍵をホストの known_hosts に固定するので、中継は通信を読めず、変えられません。Web UI も SSH の中を通るので同じです。
  - Pi とボードからホストへの経路はできません。中継はホストが始める接続だけです。
- 制約: test-vm が動いていて、アダプタを渡している間だけ使えます (`attach: auto` なので、`start` と `reset` のあとは渡っています)。止まっているときは、Pi の画面とキーボード (HDMI) を使います。
- Pi の `authorized_keys` へのユーザーの鍵の登録は、board-lab 側で行います。

## テスト

- molecule: `via: test-vm` の ssh 設定、`claude-test-vm-connect` (test-vm を止めて表示を確かめる)、testctl が書く netplan の設定、`attach: auto` (機器がないときの警告)、`claude-test-vm-relay` (test-vm の中のポートにつながること、引数の拒否、止まっているときの表示)。
- 電源: 偽のスクリプト (状態をファイルに書く) で、`power`、`power-list`、許可していない名前の拒否、`stop` / `reset` / 自動停止で切ること、スクリプトの失敗と時間切れを確かめます。
- 実機: ユーザーの playbook の適用のあと、`ssh testctl reset`、`ssh pi-board-lab`、`ssh testctl power imx8 cycle` を試します。

## 決定 (2026-12-21)

1. board-lab ネットワークは 10.10.150.0/24 に移す。
2. 期限切れの自動停止と `reset` でも、ボードの電源を切る。
3. アダプタはほぼ常に test-vm に渡す方針。`start` / `reset` で自動で渡す (`attach: auto`)。
4. Pi の更新は後で行う。このチケットからは外す。(同日、一時的に Wi-Fi につなぐ方式に決定。6 章)
5. 電源スクリプトは env/home に、お使いのスイッチ用のものを入れる (認証情報なし)。playbook の汎用部分 (next) はスクリプトを配らず、変数でパスを受け取るだけにする。認証情報はホストの root だけが読めるファイルに、ユーザーが書く。
6. ホストから Pi へは、test-vm を `incus exec` で中継する (8 章)。
