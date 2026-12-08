# チュートリアル: work-vm、ビルドコンテナ、test-vm を使った開発

このチュートリアルでは、サンドボックスでのよくある作業を、最初のセッションから、実機の USB
デバイスを使ったドライバのテストまで順に説明します。各手順では、Claude への頼み方、Claude が
実行すること、ユーザーが承認すること・ホストで行うことを示します。変数と操作の一覧は
[README](../README.md) に、構成の理由は [three-tier-design.ja.md](three-tier-design.ja.md) にあります。

[English](tutorial.md)

## 0. はじめに

playbook を実行し終え（[README: Setup](../README.md#setup)）、`./scripts/claude.sh` で Claude Code が
起動する状態を前提にします。例では既定の名前（Incus プロジェクト `claude-sandbox`、`work-vm`、
`test-vm`）を使います。`envs/` から作った環境では、スクリプトに `INCUS_PROJECT=<プロジェクト>` を付けます。

ファイルの置き場所:

```
ホスト                       ユーザーがレビュー、コミット、push。playbook と scripts/ を実行
├── work-vm                  Claude Code が dev として動く
│   ├── /workspace           プロジェクトのディレクトリ（ホストとリアルタイムに共有）
│   ├── /build               ビルド用の速いディスク（任意、電源断に弱い）
│   ├── ~/.claude            Claude のログイン情報とメモリ（実体はホスト）
│   └── build-<名前>         ビルドコンテナとビルド用 VM（work-vm の中の Incus。work-vm のルートディスク上）
└── test-vm                  カーネルとドライバのテスト用の使い捨て VM。ネットワークなし
```

役割分担:

| | Claude（work-vm） | ユーザー（ホスト） |
| --- | --- | --- |
| コード | 編集、ビルド、テスト、頼まれたらコミット | コミットをレビューして push |
| work-vm の root | `sudo` のたびに確認を求める | 承認するか拒否する |
| ネットワーク | 許可されたドメインだけ | 同意すればドメインを足す |
| test-vm | 起動、初期化、テスト、停止 | `extend` を承認、USB デバイスを許可 |
| 環境 | 変数と値を提案する | 変数を編集して playbook を実行 |

## 1. 最初のセッション

```bash
./scripts/claude.sh myproject      # cd /workspace/myproject && claude
```

初回はログインします。ログイン情報はホストに残ります。まず、何ができるかを Claude に聞きます。

> この環境のルールと、ここでできること・できないことをまとめて

Claude は `/etc/claude-code/CLAUDE.md`（playbook が置いたルール）を読み、おおむね次のように
答えます。work-vm でのビルド、別の OS 用のビルドコンテナ、`ssh testctl` による test-vm、
`ssh hostdiag` による読み取り専用のホスト診断、`git push` はしない、許可リストのドメインだけ。

作業中に目にすること:

- **承認の確認。** `sudo` を使うコマンド、`ssh testctl extend`、そのほか Claude Code 自身の
  サンドボックスの外で動かすコマンドは、毎回確認が出ます。例外として、`incus`（Claude 専用の
  Incus プロジェクト）、`scp`、`ssh test-vm`、`ssh testctl`（`extend` 以外の操作）、`ssh hostdiag`
  はあらかじめ許可してあり、確認なしにサンドボックスの外で動きます。つまり Claude は、ビルド
  コンテナの作成・削除や test-vm の初期化を、確認なしに行います。
  「常に許可」は意図して記憶されません（管理された許可ルールだけが有効）。プロンプトインジェクション
  で恒久的な許可を集められないようにするためです。承認する前にコマンドを読み、root が必要な理由を
  Claude が書いていなければ聞いてください。
- **`/workspace`、`/build`、`~/.claude` の外の変更は一時的です。** Claude が `sudo` で入れた
  パッケージは、`scripts/restore-baseline.sh` を実行すると消えます。プロジェクトに必要なものは、
  プロジェクトの中（レビューできるセットアップスクリプトや Makefile のターゲット）に書くよう頼みます。

## 2. 例: work-vm でビルドしてテストする

たいていのプロジェクトは work-vm で直接ビルドします。

> /workspace/myproject の `make test` で失敗しているテストを直してコミットして

Claude はファイルを編集し、`make test` を実行し、ローカルにコミットします。push はしません。
work-vm には push の認証情報がなく、ルールでも禁止しています。ホストで:

```bash
cd /srv/claude-workspace/myproject   # claude_incus_sandbox_project_src
git log -p origin/main..             # Claude のコミットをレビュー
git push
```

ビルドに必要なパッケージが入っていないときは、Claude がパッケージ名と理由を説明し、
`sudo apt-get install` の前に確認を求めます。プロジェクトに常に必要なパッケージは、復元後にも
入れ直せるよう、プロジェクトのセットアップスクリプトに書かせます。

作者が未設定で git がコミットを拒むときは、コマンドで指定する（`git -c user.name=... -c
user.email=... commit`）か、リポジトリに設定します（`git config user.name ...`）。リポジトリの
設定は `/workspace` にあるので、復元しても残ります。

## 3. 例: ビルドコンテナで別の OS 向けにビルドする

別のディストリビューションやリリース（古いツールチェーン、Debian パッケージなど）が必要な
ときは、Claude が自分専用の Incus プロジェクトにビルドコンテナを作ります。`sudo` は要りません。

> myproject の Debian 12 用パッケージをビルドコンテナで作って

Claude が実行するのはおおむね次のとおりです。

```bash
incus launch images:debian/12 build-deb12
# コンテナの apt も、work-vm と同じプロキシと許可リストを通る
incus exec build-deb12 -- sh -c 'cat > /etc/apt/apt.conf.d/99proxy <<EOF
Acquire::http::Proxy "http://10.10.130.1:8888";
Acquire::https::Proxy "http://10.10.130.1:8888";
EOF'
incus exec build-deb12 -- apt-get update
incus exec build-deb12 -- apt-get install -y build-essential devscripts
incus file push -r /workspace/myproject build-deb12/root/
incus exec build-deb12 -- sh -c 'cd /root/myproject && dpkg-buildpackage -us -uc -b'
incus file pull build-deb12/root/myproject_1.0_amd64.deb /workspace/myproject/out/
incus delete --force build-deb12       # 要らなくなったら
```

知っておくこと:

- コンテナは非特権で、work-vm のファイルをマウントできません。ソースと成果物は
  `incus file push` / `pull`（またはディスクデバイス）でやり取りします。
- 同じ手順でコンテナを作り直せるよう、手順をプロジェクトのスクリプトに残すよう頼みます。
- work-vm の `incus list` には Claude のコンテナだけが出ます。work-vm のディスクを使うので、
  古いものはときどき削除します。

## 4. 例: 重いビルドはビルド用 VM と `/build` で

非特権コンテナでは動かないビルド（Isar や sbuild のように `mknod`、マウント、binfmt が必要）や、
小さなファイルを大量に扱うビルド（bitbake）は、次のようにします。

1. work-vm に速いビルド用ディスクを付けます（ホストで `group_vars/all.yml` に書いて playbook を実行）。

   ```yaml
   claude_incus_sandbox_work_data_size: "200GiB"
   ```

   `/build` にマウントされます。`/workspace` はホストとの共有フォルダ（virtiofs）なので、小さな
   ファイルが多いと遅くなります。`/build` は既定のオプションでは電源断に弱いので、作り直せる
   ものだけを置きます。

2. Claude はコンテナの代わりに VM を作ります。

   ```bash
   incus launch images:debian/12 build-isar --vm -d root,size=100GiB
   # ルートのファイルシステムがディスク全体を使っていなければ広げる（ルートパーティションに resize2fs）
   incus exec build-isar -- df -h /
   ```

   入れ子の仮想化（work-vm の `/dev/kvm`）が必要です。そのせいで `incus launch --vm` が失敗したら、
   Claude がそう伝えます。ホストで入れ子の仮想化を有効にしてください。

   work-vm の中の Incus は、コンテナと VM を work-vm のルートディスク上の `dir` ストレージプールに
   置きます。`/build` には置きません。そのため、ビルド用 VM のディスクは
   `claude_incus_sandbox_work_disk_size` の容量を使います。ルートディスクが 40GiB の環境で
   `size=100GiB` の VM を作ると、ビルドがそれだけ書き込んだ時点でルートディスクがあふれます。
   サイズは work-vm の空き容量の範囲で決めるか、先に `claude_incus_sandbox_work_disk_size` を
   広げてください（7 章）。

3. ソースは `/workspace` に置きます（ホストでレビューできるように）。work-vm でビルドするときは、
   ビルドディレクトリを `/build` に置きます。ビルド用 VM の中でビルドすると、出力は VM のディスク、
   つまり work-vm のルートディスクに書かれます。

4. `scripts/restore-baseline.sh` は work-vm のルートディスクを戻すので、スナップショットのあとに
   作ったビルドコンテナとビルド用 VM は、中のビルド結果ごと消えます。必要な結果は `/workspace` か
   `/build` にコピーし、VM を作る手順はプロジェクトのスクリプトに残して、作り直せるようにします。

## 5. 例: test-vm でカーネルモジュールをテストする

test-vm は壊してかまわない VM です。カーネルパニック、不具合のあるモジュール、誤った `rm -rf` も
test-vm の中だけで済み、`ssh testctl reset` で初期状態に戻ります。work-vm からの SSH 以外の
ネットワークはないので、中の何かがインターネットや家庭・社内の LAN に届くことはありません。

> `mydrv` モジュールを test-vm のカーネル向けにビルドして、ロードして dmesg を確認して

### 5.1 初期状態の test-vm を起動する

```bash
ssh testctl reset       # clean スナップショットに戻して起動
ssh testctl status      # 状態、自動停止の時刻、渡している USB デバイス
ssh test-vm uname -r    # 例: 6.8.0-90-generic
```

新しいテストの前には `reset` を使います。`start` は前回止めたときの状態のまま起動します
（自動停止のあとで結果を回収するときなど）。

### 5.2 そのカーネル向けにビルドする

test-vm は何もダウンロードできないので、モジュールは work-vm か、test-vm と同じリリース
（`claude_incus_sandbox_test_image_alias`、既定は `ubuntu/24.04`）のビルドコンテナで、test-vm の
カーネルのヘッダーを使ってビルドします。

```bash
KVER=$(ssh test-vm uname -r)            # 例: 6.8.0-90-generic
incus launch images:ubuntu/24.04 build-tvm
# 3 章と同じように 99proxy を書いてから:
incus exec build-tvm -- apt-get update
incus exec build-tvm -- apt-get install -y build-essential "linux-headers-$KVER"
incus file push -r /workspace/mydrv build-tvm/root/
incus exec build-tvm -- make -C "/lib/modules/$KVER/build" M=/root/mydrv modules
incus file pull build-tvm/root/mydrv/mydrv.ko /workspace/mydrv/out/
```

test-vm のカーネルは変わりません。`reset` はいつも `clean` スナップショットに戻り、そこには
test-vm を作った日のカーネルが入っています。一方、配布元のパッケージの索引は新しいカーネルに
置き換わっていくので、数週間たつと `linux-headers-$KVER` が見つからなくなることがあります
（`Unable to locate package`）。そのときは次のどちらかにします。

- test-vm に今のカーネルを入れる: コンテナで最新版の `linux-image-*`、`linux-modules-*`（必要なら
  `linux-modules-extra-*`）を `apt-get download` し、test-vm にコピーして `dpkg -i` で入れ、再起動（`ssh testctl restart`）
  して、そのカーネル向けにビルドします。次の `reset` で元に戻ります。
- ホストで test-vm を作り直してもらう（`incus --project claude-sandbox delete --force test-vm` の
  あと playbook を実行）。今のカーネルで新しい `clean` スナップショットが作られます。

test-vm 自身に必要なパッケージ（テストツールなど）は、work-vm かコンテナで `apt-get download` して
コピーします。

### 5.3 ロードして確認する

```bash
scp /workspace/mydrv/out/mydrv.ko test-vm:
ssh test-vm 'sudo insmod mydrv.ko && sudo dmesg | tail -n 50'
```

カーネルを入れたあとに test-vm が固まったり起動しなかったりしたら、`ssh testctl log` で
コンソールのログを見て、`ssh testctl reset` で初期状態からやり直します。

### 5.4 実機の USB デバイスを使う

1. ホストでデバイスの ID を調べて（`lsusb`、例: `1234:abcd`）許可し、playbook を実行します。

   ```yaml
   claude_incus_sandbox_test_usb_devices:
     - {vid: "1234", pid: "abcd", name: "USB audio interface"}
   ```

2. Claude が test-vm に渡し、終わったら戻します。

   ```bash
   ssh testctl usb-list                # 許可されたデバイス: ホストにあるか、渡しているか
   ssh testctl attach-usb 1234:abcd
   ssh test-vm lsusb
   ...
   ssh testctl detach-usb 1234:abcd    # stop と reset でも戻る
   ```

   渡している間、ホストはそのデバイスを使えません。USB パススルーは遅延が増えるので、タイミングに
   敏感な結果（数 ms の音の途切れなど）は実際のホストと違うことがあります。

### 5.5 長いテスト

test-vm は `start` / `reset` から `claude_incus_sandbox_test_default_hours`（4）時間で自動的に
止まります。長いテストでは、Claude が理由を説明して承認を求めます。

```bash
ssh testctl extend 24
```

長いテストは test-vm の中で切り離して動かし、結果を test-vm のディスクに書きます。Claude の
セッションが終わっても、自動停止しても結果が残ります。

```bash
ssh test-vm 'sudo systemd-run --unit=aging /home/dev/aging-test.sh /home/dev/results'
```

### 5.6 終わったら

```bash
mkdir -p /workspace/mydrv/results
scp test-vm:results/* /workspace/mydrv/results/
ssh test-vm 'sudo dmesg' > /workspace/mydrv/results/dmesg.txt
ssh testctl stop
incus delete --force build-tvm
```

次の `reset` で test-vm の中身はすべて消えるので、必要な結果は止める前にプロジェクトに残すよう頼みます。

## 6. 例: ホストの問題を調べる

test-vm ではなくホスト自身でデバイスがおかしいときは、Claude はホストのほかの部分に触れずに、
ホストの診断情報を読めます。

> 前回の起動からこのマシンの前面の USB ポートが使えない。原因を調べて

```bash
ssh hostdiag                 # 診断の一覧
ssh hostdiag boots
ssh hostdiag dmesg -1        # 前回の起動のカーネルログ
ssh hostdiag usb
ssh hostdiag iommu
```

hostdiag が見せるのは、ハードウェアに関する読み取り専用の情報だけです（ファイル、ユーザーの
journal、シリアル番号は見せません）。それ以上が必要なときは、Claude がホストで実行するコマンドと
理由を伝えます。実行するか、何を貼り返すかはユーザーが決めます。

## 7. 環境を変える必要が出たとき

Claude は環境を自分では変えられません。接続を拒否されたときや VM が小さすぎるときは、変数、
今の値と新しい値、理由を示します。

> `https://example.org/...` がプロキシに拒否されました（403）。ビルドがツールチェーンをそこから
> ダウンロードします。許可するなら `claude_incus_sandbox_allowed_domains` に `'^example\.org$'` を
> 足してください。

決めるのはユーザーです。許可したドメインはデータの送り先にもなるので、リストは短く保ちます。
汎用のストレージ（S3、GCS、ペーストサイト）は許可しないでください。変更の反映:

```bash
$EDITOR group_vars/all.yml                     # または envs/<名前>.yml
ansible-playbook -i inventory.yml site.yml -K  # その環境なら -e @envs/<名前>.yml を付ける
```

- 新しい値は `/etc/claude-code/CLAUDE.md` の表にも反映され、Claude は次のセッションでそれを見ます。
- ディスクは広げることしかできません。VM が増えたメモリやディスクを認識しなければ再起動します。
  work-vm を再起動すると Claude のセッションは終わります。

## 8. 片付けと復元

| 対象 | 方法 |
| --- | --- |
| ビルドコンテナ・ビルド用 VM | Claude: `incus delete --force build-<名前>` |
| テスト後の test-vm | Claude: `ssh testctl stop`（期限でも止まる） |
| work-vm で `sudo` を使ってしたことすべて | ホスト: `./scripts/restore-baseline.sh`（`/workspace`、`~/.claude`、`/build` は残る。ビルドコンテナとビルド用 VM は work-vm のルートディスクにあるので消える） |
| Claude のメモリ | ホストの `<状態ディレクトリ>/claude-home/projects/` で確認し、誤りは削除 |

メモリは Claude が書き込めるので、読んだテキストによって汚される可能性があります。とくに
信頼できない入力を扱った作業のあとは、ときどき確認してください。

## 9. よくあるつまずき

| 症状 | 原因と対処 |
| --- | --- |
| ビルドコンテナの `apt-get` がつながらない | コンテナにプロキシを設定していない（3 章） |
| `403` / `CONNECT` が拒否される | ドメインが許可されていない。足すかどうかを決める（7 章）。Claude は回避しない |
| test-vm で `apt-get` が失敗する | test-vm にはネットワークがない。work-vm でダウンロードして `scp` する |
| `incus launch --vm` が失敗する | work-vm に `/dev/kvm` がない。ホストで入れ子の仮想化が無効 |
| Claude が入れたパッケージが消えた | `restore-baseline.sh` で戻った。プロジェクトのセットアップスクリプトに書く |
| ビルドコンテナやビルド用 VM が消えた | `restore-baseline.sh` で、それらがある work-vm のルートディスクが戻った（4 章）。プロジェクトのスクリプトで作り直す |
| 「常に許可」が効かない | 意図した動作。管理された許可ルールだけが有効 |
| test-vm がテストの途中で止まった | 自動停止。`ssh testctl status` に理由が出る。`start` は状態を保つ。長いテストは `extend` |
