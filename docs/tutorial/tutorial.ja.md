# チュートリアル: work-vm、ビルドコンテナ、test-vm を使った開発

このチュートリアルでは、サンドボックスでのよくある作業を、最初のセッションから、実機の USB
デバイスを使ったドライバのテストまで順に説明します。変数と操作の一覧は [README](../../README.md) に、
構成の理由は [three-tier-design.ja.md](../design/three-tier-design.ja.md) にあります。Forgejo のチケットで作業を頼む
機能（任意、既定では無効）は、別のチュートリアル [tutorial-tickets.ja.md](tutorial-tickets.ja.md) にあります。

[English](tutorial.md)

## このチュートリアルの読み方

各例では、ユーザーがすることと Claude がすることを分けて書きます。

- **Claude への指示**: Claude Code に入力する指示の例です。
- **Claude がすること**: その指示を受けて、Claude が work-vm で自分で行うことです。コマンドは
  「Claude が実行するコマンド」に折りたたんであります。ユーザーが入力するものではありません。
  セッションで何が起きるかを知りたいときや、Claude がしたことを確かめたいときに開いてください。
- **Claude からの相談**: ユーザーの判断が必要な、Claude からのメッセージです。
- **ユーザーがすること**: Claude Code で承認すること、ホストの端末でユーザー自身が実行することです。

## 0. はじめに

playbook を実行し終え（[README: Setup](../../README.md#setup)）、`./scripts/claude.sh` で Claude Code が
起動する状態を前提にします。例では既定の名前（Incus プロジェクト `claude-sandbox`、`work-vm`、
`test-vm`）を使います。`envs/` から作った環境では、スクリプトに `INCUS_PROJECT=<プロジェクト>` を付けます。

ファイルの置き場所:

```
ホスト                       ユーザーがレビュー、コミット、push。playbook と scripts/ を実行
├── work-vm                  Claude Code が dev として動く
│   ├── /workspace           プロジェクトのディレクトリ（ホストとリアルタイムに共有）
│   ├── /build               ビルド用の速いディスク（任意、電源断に弱い）
│   ├── ~/.claude            Claude のログイン情報とメモリファイル（実体はホスト、9 章）
│   ├── ~/.claude/skills     確認済みのスキル（実体はホスト、work-vm からは読み取り専用、8 章）
│   └── build-<名前>         ビルドコンテナとビルド用 VM（work-vm の中の Incus。既定では work-vm のルートディスク上、4 章）
└── test-vm                  カーネルとドライバのテスト用の使い捨て VM。ネットワークなし
```

役割分担:

| | Claude（work-vm） | ユーザー |
| --- | --- | --- |
| コード | 編集、ビルド、テスト、頼まれたらコミット | ホストでコミットをレビューして push |
| work-vm の root | `sudo` の前に毎回確認を求める | 承認するか拒否する |
| ネットワーク | 許可されたドメインだけに届く | 必要と判断すればドメインを追加する |
| ビルドコンテナ・ビルド用 VM | 作成と削除 | なし |
| test-vm | 起動、初期化、テスト、停止 | `extend` を承認、USB デバイスを許可 |
| 環境 | 変数と値を提案する | 変数を編集して playbook を実行 |
| スキル | 頼まれたら中身を確認して報告 | 取得、追加するかどうかの判断、追加 |

## 1. 最初のセッション

**ユーザーがすること**: ホストで Claude Code を起動し、初回はログインします（ログイン情報はホストに残ります）。

```bash
./scripts/claude.sh myproject      # cd /workspace/myproject && claude
```

**Claude への指示**:

> この環境のルールと、ここでできること・できないことをまとめて

**Claude がすること**: `/etc/claude-code/CLAUDE.md`（playbook が置いたルール）を読み、おおむね次のように
答えます。

- ビルドは work-vm で行い、別の OS 用にはビルドコンテナを使う
- test-vm は `ssh testctl` で操作し、ホストは `ssh hostdiag` で読み取り専用で診断する
- `git push` はしない
- 通信できるのは許可リストのドメインだけ

どのセッションにも共通すること:

- **承認の要求。** `sudo` を使うコマンド、`ssh testctl extend`、Claude Code 自身のサンドボックスの外で
  動かすその他のコマンドの前には、毎回確認が出ます。あらかじめ許可されていて確認なしで動くコマンドも
  あります。`incus`（Claude 専用の Incus プロジェクト）、`scp`、`ssh test-vm`、`ssh testctl`
  （`extend` 以外）、`ssh hostdiag` です。そのため、Claude はビルドコンテナの作成・削除や test-vm の
  初期化を、確認なしで行います。
  「常に許可」は、あえて記憶しないようにしています。有効なのは、管理された許可ルールだけです。
  プロンプトインジェクションによって恒久的な許可が積み重なるのを防ぐためです。承認する前にコマンドを読み、root が必要な理由を
  Claude が書いていなければ聞いてください。
- **`/workspace`、`/build`、`~/.claude` の外の変更は一時的です。** Claude が `sudo` で入れた
  パッケージは、`scripts/restore-baseline.sh` を実行すると消えます。プロジェクトに必要なものは、
  プロジェクトの中（レビューできるセットアップスクリプトや Makefile のターゲット）に書いてもらいます。

## 2. 例: work-vm でビルドしてテストする

たいていのプロジェクトは work-vm で直接ビルドします。

**Claude への指示**:

> /workspace/myproject の `make test` で失敗しているテストを直してコミットして

**Claude がすること**: ファイルを編集し、`make test` が通るまで直して、ローカルにコミットします。
push はしません。work-vm には push の認証情報がなく、ルールでも禁止しています。

**ユーザーがすること**:

- ビルドに必要なパッケージが入っていないときは、Claude がパッケージ名と理由を説明して
  `sudo apt-get install` の確認を求めるので、承認するか拒否します。プロジェクトに常に必要な
  パッケージは、復元後にも入れ直せるように、プロジェクトのセットアップスクリプトに書いてもらいます。
- ホストでレビューして push します。

  ```bash
  cd /srv/claude-workspace/myproject   # claude_incus_sandbox_project_src
  git log -p origin/main..             # Claude のコミットをレビュー
  git push
  ```

**補足**: 作者が未設定で git がコミットを拒むときは、どの作者を使うかを Claude に伝えます。Claude は
コマンドで指定する（`git -c user.name=... -c user.email=... commit`）か、リポジトリに設定します
（`git config user.name ...`）。リポジトリの設定は `/workspace` にあるので、復元しても残ります。

## 3. 例: ビルドコンテナで別の OS 向けにビルドする

別のディストリビューションやリリース（古いツールチェーン、Debian パッケージなど）が必要な
ときは、Claude が自分専用の Incus プロジェクトのコンテナでビルドします。

**Claude への指示**:

> myproject の Debian 12 用パッケージをビルドコンテナで作って

**Claude がすること**:

1. Debian 12 のコンテナを作り、apt のプロキシを設定します。コンテナも、work-vm と同じプロキシと
   許可リストを通ります。
2. コンテナにビルドツールを入れます。
3. ソースをコピーしてビルドし、パッケージを `/workspace` にコピーします。
4. 要らなくなったらコンテナを削除します。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
incus launch images:debian/12 build-deb12
incus exec build-deb12 -- sh -c 'cat > /etc/apt/apt.conf.d/99proxy <<EOF
Acquire::http::Proxy "http://10.10.130.1:8888";
Acquire::https::Proxy "http://10.10.130.1:8888";
EOF'
incus exec build-deb12 -- apt-get update
incus exec build-deb12 -- apt-get install -y build-essential devscripts
incus file push -r /workspace/myproject build-deb12/root/
incus exec build-deb12 -- sh -c 'cd /root/myproject && dpkg-buildpackage -us -uc -b'
incus file pull build-deb12/root/myproject_1.0_amd64.deb /workspace/myproject/out/
incus delete --force build-deb12
```

</details>

**ユーザーがすること**: 承認するものはありません（`incus` はあらかじめ許可されています）。同じ手順で
コンテナを作り直せるように、手順をプロジェクトのスクリプトに残してもらいます。

**補足**:

- コンテナは非特権で、work-vm のファイルをマウントできないので、ソースと成果物はコピーでやり取りします。
- コンテナは work-vm のディスクを使います。work-vm の `incus list` には Claude のコンテナだけが
  出ます。古いものは、ときどき Claude に削除してもらいます。

## 4. 例: 重いビルドはビルド用 VM と `/build` で

非特権コンテナでは動かないビルド（Isar や sbuild のように `mknod`、マウント、binfmt が必要）には
ビルド用 VM を、小さなファイルを大量に扱うビルド（bitbake）には `/build` を使います。

**ユーザーがすること（指示の前に）**: work-vm に速いビルド用ディスクを付けます。ホストで
`group_vars/all.yml` に

```yaml
claude_incus_sandbox_work_data_size: "200GiB"
```

と書き、playbook を実行します（7 章）。このディスクは `/build` にマウントされます。`/workspace` はホストとの
共有フォルダ（virtiofs）なので、小さなファイルが多いと遅くなります。`/build` は既定のオプションでは
電源断に弱いので、作り直せるものだけを置きます。

**Claude への指示**:

> /workspace/myimage の Isar イメージをビルド用 VM でビルドして

**Claude がすること**:

1. コンテナの代わりに VM を作り、ルートのファイルシステムがディスク全体を使っていなければ広げます。
2. `/workspace` のソース（ホストでレビューできる場所）を VM にコピーし、VM の中でビルドします。
   VM からは `/workspace` も `/build` も見えません。
3. 必要な結果を `/workspace` か `/build` にコピーします。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
incus launch images:debian/12 build-isar --vm -d root,size=100GiB \
  -d root,io.cache=unsafe -d root,io.bus=virtio-blk
incus exec build-isar -- df -h /   # ファイルシステムがディスクより小さければ resize2fs
```

</details>

**Claude からの相談**（`incus launch --vm` が失敗したとき）: 入れ子の仮想化が有効になっていません。
work-vm に `/dev/kvm` がありません。**ユーザーがすること**: ホストで入れ子の仮想化を有効にします。

**補足**:

- `io.cache=unsafe` と `io.bus=virtio-blk` は、入れ子の VM のディスクを速くします（測定では、dpkg の
  ように fsync を多く使う処理が約 3 割速くなりました）。その代わり、クラッシュするとビルド用 VM の
  ディスクが壊れることがあるので、作り直せるデータだけを置きます。それでも、入れ子の VM でのビルドは
  work-vm で直接動かすビルドよりかなり遅くなります。
- `/build` は、work-vm で直接動かすビルド（root が要らない bitbake など）のためのものです。
  使うときは「work-vm でビルドして、ビルドディレクトリは /build に置いて」のように頼みます。
- 既定では、work-vm の中の Incus は、コンテナと VM を work-vm のルートディスク上の `dir`
  ストレージプールに置きます。`/build` には置きません。そのため、ビルド用 VM のディスクは
  `claude_incus_sandbox_work_disk_size` の容量を使います。ルートディスクが 40GiB の環境で
  `size=100GiB` の VM を作ると、ビルドが 40GiB 近く書き込んだ時点でルートディスクがあふれます。
  VM の中でビルドした分も work-vm のルートディスクに書き込まれます。サイズは work-vm の空き容量の
  範囲で選ぶか、先に `claude_incus_sandbox_work_disk_size` を広げます（7 章）。コンテナと VM の
  ディスクを `/build` に置きたい場合は、最初のコンテナや VM を作る前に
  `claude_incus_sandbox_work_incus_pool_path: "/build/incus"` を設定します（README の
  「Build containers and VMs on `/build`」）。
- `scripts/restore-baseline.sh` は work-vm のルートディスクを戻します。既定では、スナップショットの
  あとに作ったビルドコンテナと VM は、中のビルド結果ごと消えます。プールを `/build` に置いた場合は、
  ディスクのファイルは `/build` に残りますが、Incus の一覧からは消えます。VM を作る手順は、
  プロジェクトのスクリプトに残してもらいます。

## 5. 例: test-vm でカーネルモジュールをテストする

test-vm は壊してかまわない VM です。カーネルパニック、不具合のあるモジュール、誤った `rm -rf` も
test-vm の中だけで済み、`ssh testctl reset` で初期状態に戻ります。work-vm からの SSH 以外の
ネットワークはないので、中の何かがインターネットや家庭・社内の LAN に届くことはありません。

**Claude への指示**:

> `mydrv` モジュールを test-vm のカーネル向けにビルドして、ロードして dmesg を確認して

**Claude がすること**:

1. **初期状態の test-vm を起動する**: `ssh testctl reset`（`clean` スナップショットに戻す）で起動し、
   カーネルのバージョンを調べます。`ssh testctl start` だと前回止めたときの状態のまま起動します（自動停止の
   あとで結果を回収するときなど）。
2. **そのカーネル向けにモジュールをビルドする**: test-vm と同じリリース
   （`claude_incus_sandbox_test_image_alias`、既定は `ubuntu/24.04`）のビルドコンテナで、test-vm の
   カーネルのヘッダーを使います。test-vm 自身は何もダウンロードできません。
3. **test-vm でモジュールをロードする**: モジュールをロードし、カーネルログを読みます。test-vm が固まったら、コンソールの
   ログ（`ssh testctl log`）を読み、`reset` でやり直します。
4. **後片付け**: 必要な結果とログを `/workspace` にコピーし、test-vm を止め、ビルドコンテナを
   削除します。次の `reset` で test-vm の中身はすべて消えます。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
# 1. 初期状態の test-vm を起動
ssh testctl reset
ssh testctl status                       # 状態、自動停止の時刻、渡している USB デバイス
KVER=$(ssh test-vm uname -r)             # 例: 6.8.0-90-generic

# 2. そのカーネル向けにビルド
incus launch images:ubuntu/24.04 build-tvm
# （3 章と同じように 99proxy を書く）
incus exec build-tvm -- apt-get update
incus exec build-tvm -- apt-get install -y build-essential "linux-headers-$KVER"
incus file push -r /workspace/mydrv build-tvm/root/
incus exec build-tvm -- make -C "/lib/modules/$KVER/build" M=/root/mydrv modules
incus file pull build-tvm/root/mydrv/mydrv.ko /workspace/mydrv/out/

# 3. ロードして確認
scp /workspace/mydrv/out/mydrv.ko test-vm:
ssh test-vm 'sudo insmod mydrv.ko && sudo dmesg | tail -n 50'

# 4. 後片付け
mkdir -p /workspace/mydrv/results
ssh test-vm 'sudo dmesg' > /workspace/mydrv/results/dmesg.txt
ssh testctl stop
incus delete --force build-tvm
```

</details>

**ユーザーがすること**: この手順で承認するものはありません。

**補足: カーネルのヘッダーが見つからないとき。** test-vm のカーネルは変わりません。`reset` はいつも
`clean` スナップショットに戻り、そこには test-vm を作った日のカーネルが入っています。一方、配布元の
パッケージ一覧では古いカーネルが新しいものに置き換わっていくので、数週間たつと `linux-headers-$KVER` が
見つからなくなることがあります（`Unable to locate package`）。そのときは次のどちらかにします。

- Claude が test-vm に最新のカーネルを入れる: コンテナで最新版の `linux-image-*`、`linux-modules-*`
  （必要なら `linux-modules-extra-*`）を `apt-get download` して test-vm にコピーし、`dpkg -i` で
  入れてから再起動（`ssh testctl restart`）し、そのカーネル向けにビルドします。次の `reset` で元に戻ります。
- ユーザーがホストで test-vm を作り直す（`incus --project claude-sandbox delete --force test-vm` の
  あと playbook を実行）: その時点で最新のカーネルで、新しい `clean` スナップショットが作られます。

test-vm 自身に必要なパッケージ（テストツールなど）も、同じようにダウンロードしてコピーします。

### 5.1 実機の USB デバイスを使う

**ユーザーがすること（指示の前に）**: ホストでデバイスの ID を調べ（`lsusb`、例: `1234:abcd`）、
`group_vars/all.yml` で許可して playbook を実行します。

```yaml
claude_incus_sandbox_test_usb_devices:
  - {vid: "1234", pid: "abcd", name: "USB audio interface"}
```

**Claude への指示**:

> USB オーディオインターフェース 1234:abcd を test-vm に渡して mydrv をテストして

**Claude がすること**: デバイスを test-vm に渡してテストし、終わったら戻します。`stop` と `reset` でも戻ります。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
ssh testctl usb-list                # 許可されたデバイス: ホストにあるか、渡しているか
ssh testctl attach-usb 1234:abcd
ssh test-vm lsusb
...
ssh testctl detach-usb 1234:abcd
```

</details>

**補足**: 渡している間、ホストはそのデバイスを使えません。USB パススルーは遅延が増えるので、
タイミングに敏感な結果（数 ms の音の途切れなど）はホストに直接つないだときと異なることがあります。

### 5.2 長いテスト

test-vm は `start` / `reset` から 4 時間（`claude_incus_sandbox_test_default_hours`）で自動的に止まります。

**Claude への指示**:

> test-vm で mydrv のエージングテストを 24 時間走らせて

**Claude からの相談**: テストに長い時間が必要な理由を説明し、`ssh testctl extend 24` の実行の承認を
求めます。**ユーザーがすること**: 承認するか拒否します（最長は `claude_incus_sandbox_test_max_hours`、72 時間）。

**Claude がすること**: テストを test-vm の中で、セッションから切り離して（バックグラウンドで）動かし、結果を test-vm のディスクに書きます。
Claude のセッションが終わっても、test-vm が自動停止しても、結果は残ります。後のセッションで結果の回収を頼むと、
Claude は結果を残すために `reset` ではなく `start` を使います。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
ssh testctl extend 24
ssh test-vm 'sudo systemd-run --unit=aging /home/dev/aging-test.sh /home/dev/results'
# 後で
ssh testctl start
scp 'test-vm:results/*' /workspace/mydrv/results/
ssh testctl stop
```

</details>

## 6. 例: ホストの問題を調べる

test-vm ではなくホスト自身でデバイスがおかしいときは、Claude はホストのほかの部分に触れずに、
ホストの診断情報を読めます。

**Claude への指示**:

> 前回の起動からこのマシンの前面の USB ポートが使えない。原因を調べて

**Claude がすること**: ホストの今回と前回の起動のカーネルログ、USB デバイス、IOMMU グループを読み、
わかったことを報告します。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
ssh hostdiag                 # 診断の一覧
ssh hostdiag boots
ssh hostdiag dmesg -1        # 前回の起動のカーネルログ
ssh hostdiag usb
ssh hostdiag iommu
```

</details>

**Claude からの相談**（それ以上が必要なとき）: ホストで実行するコマンドと理由を伝えます。
**ユーザーがすること**: 実行するかどうか、結果のどこを Claude に貼り付けて渡すかを決めます。hostdiag が見せるのは、ハードウェアに
関する読み取り専用の情報だけです。ファイル、ユーザーの journal、シリアル番号は見せません。

## 7. 環境を変える必要が出たとき

Claude は環境を自分では変えられません。接続を拒否されたときや VM が小さすぎるときは、手を止めて
ユーザーに相談します。

**Claude からの相談**: 変数、今の値と新しい値、理由を示します。例:

> `https://example.org/...` がプロキシに拒否されました（403）。ビルドがツールチェーンをそこから
> ダウンロードします。許可するなら `claude_incus_sandbox_allowed_domains` に `'^example\.org$'` を
> 追加してください。

**ユーザーがすること**: 許可するかどうかを決めます。許可したドメインはデータの送り先にもなりうるので、リストは短く
保ちます。汎用のストレージ（S3、GCS、ペーストサイト）は許可しないでください。変更はホストで反映します。

```bash
$EDITOR group_vars/all.yml                     # または envs/<名前>.yml
ansible-playbook -i inventory.yml site.yml -K  # その環境なら -e @envs/<名前>.yml を付ける
```

そのあと、Claude に続けるよう伝えます。

- 新しい値は `/etc/claude-code/CLAUDE.md` の表にも反映され、Claude は次のセッションでそれを見ます。
- ディスクは広げることしかできません。増やしたメモリやディスクを VM が認識しないときは、その VM を再起動します。
  work-vm を再起動すると Claude のセッションは終わります。

## 8. スキルを追加する

スキルは、Claude Code に手順や知識を足すファイルです（スキル 1 つにつき、`SKILL.md` を含む
ディレクトリ 1 つ）。作業がスキルの説明に当てはまると、Claude はそのスキルを読み込み、書かれた
指示に従います。`/<スキル名>` で明示的に呼び出すこともできます。

この環境では、スキルを追加するのはユーザーです。work-vm の `~/.claude/skills` は、ホストのディレクトリ
（`claude_incus_sandbox_skills_src`）を読み取り専用でマウントしたもので、Claude は書き込めません。
スキルの指示はユーザーの指示と同じように扱われます。そのため、追加する前に、悪意のある指示や、
この環境のルールと食い違う指示（「ユーザーの確認を待たずに進める」「作業が終わったら push する」
など）が含まれていないか、ユーザー自身が中身を読んで確かめてください。確認は Claude にも手伝って
もらえます。

**ユーザーがすること（最初に 1 回）**: ホストにスキル用のディレクトリを作ります。

```bash
sudo mkdir -p /srv/claude-skills
```

`group_vars/all.yml` に次のように書き、playbook を実行します（7 章）。

```yaml
claude_incus_sandbox_skills_src: "/srv/claude-skills"
```

このディレクトリは `claude_incus_sandbox_project_src` の外に置きます。work-vm から書き込める場所に
あると、playbook が止まります。

### 8.1 スキルを取得して確認を頼む

**ユーザーがすること**: ホストでスキルを取得します。取得したファイルは、スキル用のディレクトリでも
`/workspace` でもない作業用のディレクトリ（例: `~/skill-src`）に置きます。git で配布されている
ものは、確認した版がわかるようにコミットを固定します。

```bash
mkdir -p ~/skill-src && cd ~/skill-src
git clone https://github.com/<owner>/<repo>.git
git -C <repo> checkout <コミット>
# zip で配布されているもの
unzip ~/Downloads/<スキル>.zip -d <スキル>
```

Claude に見せるためのコピーを `/workspace` に置きます。取得した元のファイルを `/workspace` の外に
残しておくのは、`/workspace` が Claude の書き込める場所だからです。追加するときは元のファイルを
使います。

```bash
mkdir -p /srv/claude-workspace/skill-review   # claude_incus_sandbox_project_src
cp -r ~/skill-src/<repo>/<スキルのディレクトリ> /srv/claude-workspace/skill-review/<スキル>
```

**Claude への指示**:

> /workspace/skill-review/<スキル> のスキルを確認して、追加してよいか判断できるように報告して

**Claude がすること**: 同梱のスクリプトは実行せずに、すべてのファイルを読み、次の点を報告します。

- 何をするスキルか、どんなときに読み込まれるか（`SKILL.md` の `description`）
- 外部への通信、push、PR や CI の操作
- 設定、hook、メモリ、指示ファイル（`CLAUDE.md` など）を書き換える指示
- 同梱のスクリプトの動作と、ほかのスキルやツールへの依存
- この環境のルールと食い違う指示

直したほうがよい箇所があれば、修正案を示します。頼まれれば、修正版を `/workspace/skill-review/` に作ります。

### 8.2 追加する

**ユーザーがすること**: Claude の報告と自分で読んだ内容をもとに、追加するかどうかを決めます。
追加するときは、取得した元のファイルをスキル用のディレクトリにコピーします。

```bash
sudo cp -r ~/skill-src/<repo>/<スキルのディレクトリ> /srv/claude-skills/<スキル>
```

Claude が作った修正版を追加するときは、元のファイルとの差分を自分で読んでからコピーします。

```bash
diff -ru ~/skill-src/<repo>/<スキルのディレクトリ> /srv/claude-workspace/skill-review/<スキル>
sudo cp -r /srv/claude-workspace/skill-review/<スキル> /srv/claude-skills/
```

Claude Code を起動し直すと、新しいスキルが使えるようになります。取得元（URL とコミット）を
記録しておくと、更新のときに差分を確かめられます。

### 8.3 更新と削除

更新も同じ流れです。新しい版を取得し、今の版との差分（`diff -ru`）を Claude に確認してもらいます。
そのあと、古い版を `sudo rm -rf /srv/claude-skills/<スキル>` で消してから、8.2 節のコマンドで
新しい版をコピーします。古い版の上にコピーすると、新しい版がその中に入れ子でコピーされたり、
新しい版で消えたファイルが残ったりします。削除するときは、スキル用のディレクトリからそのスキルの
ディレクトリを消します。
どちらも、次に Claude Code を起動したときから反映されます。

**補足**:

- hook、plugin、MCP サーバは、この方法では追加できません。これらは Claude の動作や権限を直接
  変えるもので、その設定（`/etc/claude-code`）はホストで管理されています。
- スキルに含まれるスクリプトは、Claude が work-vm で実行します。ほかのコマンドと同じく、許可リストと
  承認の要求の対象です。

## 9. 片付けと復元

| 対象 | 誰が | 方法 |
| --- | --- | --- |
| ビルドコンテナ・ビルド用 VM | Claude（ユーザーが頼む） | `incus delete --force build-<名前>` |
| テスト後の test-vm | Claude（ユーザーが頼む） | `ssh testctl stop`。止め忘れても自動停止の時刻に止まる |
| work-vm で `sudo` を使ってしたことすべて | ユーザー（ホスト） | `./scripts/restore-baseline.sh`。`/workspace`、`~/.claude`、`/build` は残る。スナップショットのあとに作ったビルドコンテナとビルド用 VM は、既定では work-vm のルートディスクにあるため消える |
| スキル | ユーザー（ホスト） | スキル用のディレクトリから消す（8.3 節） |
| Claude のメモリファイル（`MEMORY.md` と同じディレクトリのメモ） | ユーザーが読み、誤ったメモは Claude に頼んで削除 | 下記 |

### Claude のメモリファイル

Claude は、後のセッションのために、メモを Markdown ファイルに残します（「メモリ」）。決めたこと、
途中の作業の状態、ユーザーの好みなどです。Claude が自分で書き、毎回のセッションの最初に読みます。
ファイルはホストにあり、Claude Code を起動したディレクトリごとに分かれています。

```
<状態ディレクトリ>/claude-home/projects/<起動したディレクトリ>/memory/
├── MEMORY.md          目次: メモ 1 つにつき 1 行。毎回のセッションに読み込まれる
└── <名前>.md          メモ 1 つにつき 1 ファイル。MEMORY.md からリンクされる
```

- `<状態ディレクトリ>` は `claude_incus_sandbox_state_dir`（既定は
  `/var/lib/claude-incus-sandbox/<Incus プロジェクト>`）です。
- `<起動したディレクトリ>` は Claude Code を起動したディレクトリの `/` を `-` に置き換えたものです。
  `./scripts/claude.sh` なら `-workspace`、`./scripts/claude.sh myproject` なら `-workspace-myproject` です。

これらのファイルは Claude が書き込めるので、Claude が読んだテキスト（Web ページ、issue、ログ）の
内容が入り込み、後のセッションを誘導する可能性があります。

定期的に Claude にメモリの内容をレビューさせるとよいでしょう。ただし、メモリに指示のような文が
紛れ込むと、Claude が想定外の動きをするおそれがあるので、人の目でも確認してください。とくに
信頼できない入力を扱った作業のあとは、`MEMORY.md` とメモを読んでください。誤ったメモを見つけたら、
削除するよう Claude に頼みます。

## 10. よくあるつまずき

| 症状 | 原因と対処 |
| --- | --- |
| ビルドコンテナの `apt-get` がつながらない | コンテナにプロキシを設定していない（3 章） |
| プロキシが `403` を返す、または `CONNECT` が拒否される | ドメインが許可されていない。追加するかどうかを決める（7 章）。Claude は回避しない |
| test-vm で `apt-get` が失敗する | test-vm にはネットワークがない。パッケージは work-vm でダウンロードしてコピーする（5 章） |
| `incus launch --vm` が失敗する | work-vm に `/dev/kvm` がない。ホストで入れ子の仮想化が無効 |
| Claude が入れたパッケージが消えた | `restore-baseline.sh` で戻った。プロジェクトのセットアップスクリプトに書くよう Claude に頼む |
| ビルドコンテナやビルド用 VM が消えた | `restore-baseline.sh` で work-vm のルートディスクが戻った。既定ではコンテナと VM 自体がルートディスクにある。プールを `/build` に置いた場合も、Incus の一覧（データベース）はルートディスクにあるので一覧から消える（4 章）。プロジェクトのスクリプトで作り直すよう Claude に頼む |
| 追加したスキルが使われない | Claude Code を起動し直していない。または `claude_incus_sandbox_skills_src` が未設定か、スキルのディレクトリに `SKILL.md` がない（8 章） |
| 「常に許可」が効かない | 意図した動作。管理された許可ルールだけが有効 |
| test-vm がテストの途中で止まった | 自動停止。`ssh testctl status` に理由が出る。`start` は状態を保つ。長いテストは `extend`（5.2 節） |
