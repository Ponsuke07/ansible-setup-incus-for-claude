# ホストのランナーでチケットを動かす: チケットごとの使い捨て VM

[English](tickets-host.md)

`claude_tickets_runner: host` にすると、チケットのランナーが work-vm ではなくホストで動きます。ランナーはチケットごとに次のことをします。

1. テンプレートの VM をコピーする
2. その VM の中で Claude Code のセッションを動かす
3. セッションのコミットを git の bundle で受け取る
4. VM を削除する

VM には資格情報を置きません。Forgejo のトークンも GitHub のトークンもなく、既定では Anthropic のトークンもありません。

使い捨ての VM のほかに、入口確認、役（実装・下書き・提案）、機械チェック、レビュー役のセッション、AGit でのプルリクエスト、依存の準備（リポジトリごとのスクリプトをホストに置く）があります。[tickets.ja.md](tickets.ja.md) にある work-vm のランナーが、今までどおり既定です（`claude_tickets_runner: work-vm`）。このページは準備の手順と動き方の説明です。

**実機では、小さなチケットで試しただけです。** [確かめたこと、まだ確かめていないこと](#確かめたことまだ確かめていないこと) を見てください。

## プレイブックが入れるもの

| もの | 名前と中身 |
| --- | --- |
| チケット用 VM の制限付き Incus プロジェクト | `<project>-tix`。VM のみ、ブリッジとプールは一つずつ、インスタンスは `max_sessions + 1` 個まで |
| ランナーの制限付きクライアント証明書 | このプロジェクトだけを信頼 |
| Incus の HTTPS のアドレス | 未設定のときだけ `core.https_address` を `127.0.0.1:8443` にし、`<state dir>/tix-https-address` に書き残す。ホストのランナーを止めるときは、このファイルがあってアドレスが同じときだけ外す |
| VM のブリッジと ACL | `incusbr-sbx-run`（`10.10.160.1/24`）。NAT なし。VM から届くのはゲートウェイ上のプロキシと中継だけ |
| UFW の規則（サンドボックスがホストのファイアウォールを管理するとき） | `incusbr-sbx-run` からの受信: ゲートウェイ上のプロキシと中継、DNS、DHCP |
| 二つ目の tinyproxy | `claude-sandbox-tinyproxy@<project>-tix`。専用の許可リスト。既定は work-vm と同じ（Forgejo は決して含めない。下を参照） |
| Anthropic の中継 | `claude-tix-relay-<project>`。VM からの要求にホストのトークンを付ける |
| テンプレート VM | `tix-template`。Node.js、Claude Code、git、追加パッケージ。ユーザー `dev`（uid 1000） |
| ランナー | `claude-tix-host-<project>`。ユーザー `tix-<project>` で動く。状態と結果は `<state dir>/tix`。親のディレクトリはすべて、ほかのユーザーが通れる必要がある |
| `ssh tixctl`（`claude_tickets_tixctl: true` のとき） | 専用の sshd のユーザー `claude-tixctl`。鍵で `/usr/local/sbin/claude-tixctl <project>` だけを実行させ、それがランナーのユーザーとして `tix_host.py ctl` を実行する。[対話セッションから: `ssh tixctl`](#対話セッションから-ssh-tixctl) を参照 |

ランナーはミラーのベアリポジトリからプロジェクトを読むので、`claude_tickets_mirror_enabled` が必要です。結果は `<state dir>/tix/results/<repo>.git` に書きます。

## 準備

1. 変数を設定します（インベントリかグループ変数）。

   ```yaml
   claude_tickets_runner: host
   claude_tickets_host_humans: [alice]        # status/ready でセッションを始められる Forgejo アカウント
   claude_tickets_mirror_enabled: true
   # claude_tickets_host_anthropic_auth: relay  # または env（下記）
   ```

2. Anthropic のトークン（有効期間 1 年）を作り、root だけが読める形でホストに置きます。

   ```bash
   claude setup-token        # ブラウザのある機械で実行し、表示されたトークンをコピー
   sudo install -d -m 0755 /etc/claude-tix-host/<project>
   sudo install -m 0600 /dev/stdin /etc/claude-tix-host/<project>/anthropic-token   # 貼り付けて Ctrl-D
   ```

3. プレイブックを実行します。トークンがない間、ランナーと中継は止まったままで、プレイブックがそう表示します。手順 2 の後にもう一度実行してください。

### `relay` と `env`

- **`relay`**（既定）: VM には `ANTHROPIC_BASE_URL=http://<ゲートウェイ>:8889` とダミーのトークンを渡します。中継がダミーをホストのトークンに置き換えます（`Authorization: Bearer` と OAuth の beta ヘッダー）。トークンは VM に入りません。
- **`env`**: トークンを `CLAUDE_CODE_OAUTH_TOKEN` として VM に渡します（`~/.tix/env`、モード 0600）。セッションからトークンが読めるので、サブスクリプションで `claude -p` が中継経由で動かないときだけ使ってください。

サブスクリプションのトークンがこうした中継で使えることは、Anthropic の文書では確認できていません。最初は小さなチケット一件で中継を試してください。

## チケットの流れ

1. **始まり。** `claude_tickets_host_humans` の人が `status/ready` を付けます。誰が付けたかは、ランナーが issue のタイムラインで確かめます。
   - ほかの人が付けた場合は、一度だけコメントして始めません。人が付け直すか、`/run` とコメントすると始まります。
   - 専用のリポジトリに報告を書くボットには、そのリポジトリでだけ始めさせられます: `claude_tickets_host_ready_accounts: {reports: [report-bot]}`。そのアカウントの `status/ready` は、そのリポジトリの、そのアカウント自身が作った issue でだけ有効です。そのセッションは、ラベルにかかわらず既定のモデルと大きさで動き、issue の Checks は実行しません (モデル、heavy の大きさ、実行するコマンドを選べるのは人だけです)。コメントは情報として扱い、指示にはしません。`/run` も効きません。ラベルと Checks を効かせて動かしたいときは、人が `status/ready` を付け直します。
   - `interactive` のチケットと、ステータスのないチケットには触りません。
   - ラベル `model/opus`、`model/sonnet`、`model/haiku` で、セッションのモデルを選べます（既定は `claude_tickets_default_model`）。レビューのモデルは `claude_tickets_host_review_model` で、空（既定）のときはチケットのモデルを使います。
2. **入口確認**（始めるたびに）。実装のチケットには issue テンプレートの必須欄（`claude_tickets_host_required_fields`、既定は目的と完了条件）が、下書きと提案には本文が要ります。足りなければ `status/blocked` にして、足りないものを書きます。確認するのは本文だけです。チケットの最初の投稿を編集してから（コメントで足しても数えません）、`status/ready` を付け直します。
3. **VM。** ランナーが `status/running` を付け、結果リポジトリに `t/<n>` を作ります。元はミラーの元ブランチで、blocked だったチケットでは前回のブランチです。どのコミットから始めたかをコメントします。続いてテンプレートを `tix-<repo>-<n>` にコピーして起動し、bundle、プロンプト、`tix-note` を送り込みます。
4. **セッション。** セッションは `dev` として `~/work` で作業し、`tix-note` でメモを書きます。動いている間、ランナーはメモを 1 分ごとにチケットに載せます。セッションは `tix-note --status review|blocked` で終わります。次のセッションは新しい VM で始まるので、blocked にする前に引き継ぎ（やったこと、残り、次の一手）を書きます。
5. **結果。** ランナーは `~/.tix`（メモ、ステータス、分割の依頼）を読み、新しいコミットの bundle から `refs/heads/t/<n>` だけを取り込みます。ホストでブランチを取り込むコマンド付きの要約をコメントします。

   ```bash
   git -c safe.directory=<state dir>/tix/results/<repo>.git fetch <state dir>/tix/results/<repo>.git t/<n>
   git log --stat ..FETCH_HEAD
   git merge --ff-only FETCH_HEAD
   ```

6. **確認コマンド。** セッションが `review` で終わり新しいコミットがあれば、ランナーは同じ VM で、チケットの「確認コマンド」欄のコマンドを `dev` として `~/work` で実行します。1 行に 1 つ、10 個まで、全体で `claude_tickets_host_checks_timeout` 分までです。出力はチケットに載せます。その後 VM を削除します。
7. **レビュー。** 新しい VM（`tix-<repo>-<n>-r`）でレビュー用のセッションが動きます。渡すのはチケット、差分、確認コマンドの結果と、作業セッションごとの最後のメモです。最後のメモは、確かめる対象の主張として渡します。チケットがメモを求めている場合は、そのメモとして扱います。作業のほかのコメントは渡しません。最後に `tix-note --verdict ok|changes` で判定し、メモは `Review 1: ...` として載ります。
   - `changes` なら、実装のセッションがもう一度だけ指摘に対応し（`claude_tickets_host_redo_max`、既定 1）、確認コマンドと 2 回目のレビューが続きます。
   - その後は、判定にかかわらず人の番です。
   - ここまでずっと `status/running` のままです。
8. **人の番。** 判定をまとめた最後のコメントを付けて、`status/review` にします。`claude_tickets_host_open_pr: true` なら、プルリクエストも開きます（下記）。

### プルリクエスト

`claude_tickets_host_open_pr: true`（既定は off）にすると、ランナーはボットとして Forgejo の `refs/for/<base>/t-<n>` にブランチを push し（AGit）、プルリクエストを開くか更新します。これでボットのチームに「プルリクエスト: 書き込み」が付きますが、ブランチへの push はできないままです。

`claude_tickets_forgejo_mode: external` では、playbook はボットのチームもトークンも変えません。`tix.py setup` を `--pulls yes` を付けて実行し（[tickets.ja.md](tickets.ja.md) の「既存の Forgejo」）、ボットのトークンにはスコープ `write:repository` も付けてください。push と、プルリクエストの説明を書くのに使います。このスコープで足りるかは、まだ試していません。

プルリクエストは Forgejo で読み、コミットはホストで取り込んでください。ミラーが Forgejo の元ブランチを上書きするので、Forgejo のボタンでマージしても打ち消されます。

### レビューの後

`status/review` のチケットのコミットが元ブランチに入ると（ホストで取り込み、ミラーが送ると）、ランナーがチケットとプルリクエストを閉じます。cherry-pick や squash など別の方法で取り込んだときは、チケットを自分で閉じてください。閉じたチケットのブランチは、`claude_tickets_host_retention_days`（30 日）たつと結果リポジトリから消えます。

### 失敗と再起動

- `failed` は独立したステータスです。エラー、時間切れ、エラーで終わったセッションがこれになります。
- failed のチケットにもう一度 `status/ready` を付けると、チケットと人のコメントだけを渡して、元ブランチから新しく始めます。失敗した回のブランチは `t/<n>-failed-<時刻>` として残ります。
- 動いているチケットを閉じると、その VM を止めます。
- ランナーが再起動すると、動いていたチケットは `failed` になり、その VM は削除されます。

### 別のチケットのブランチから始める: `tix-base`

チケット #5 が元ブランチに入る前に、その上で次の作業を進めたいときは、新しいチケットの本文に次の 1 行を書きます。

```text
tix-base: t/5
```

- ランナーは、結果リポジトリの `t/5` の先頭から `t/<n>` を作ります。作るのは、最初に始めるときと、`failed` のあとに新しく始めるときです。続きから再開するチケットは、最初の起点のままです。
- そのチケットのコミットは、`t/5` の先頭から数えます。レビュー、完了の報告、新しいコミットの有無の判定には、#5 のコミットを含めません。
- #5 が `status/review` になるか閉じられるまで、新しいチケットは `status/ready` のまま待ちます。そのため、二つに同時に ready を付けても構いません。待っていることは、一度だけコメントします。
- 書けるのは、同じリポジトリの別のチケットの `t/<番号>` だけです。#5 が終わった時点で、ランナーがそのブランチを持っている必要があります。そうでなければ始めずに `blocked` にし、理由をコメントします。
- 完了の報告で、先に #5 を取り込むよう案内します。あとで #5 が変わっても、新しいチケットは追いかけません。マージか rebase は人が行います。
- `claude_tickets_host_open_pr` が有効でも、#5 が元ブランチに入るまではプルリクエストを開きません（#5 の変更まで含まれるため）。
- 下書きと提案（`kind/spec`、`kind/proposal`）は、この行を読みません。元ブランチを読みます。

### issue テンプレートと役

ランナーはチケットの欄を、次のどちらの形でも読みます。

- 見出し: `## 目的`、または Forgejo の issue フォームが書く `### 目的`
- 行: `目的: ...`

HTML コメント（テンプレートのヒント）と、フォームの空欄に入る `_No response_` は空とみなします。欄の名前は英語と日本語の両方があります。

| 欄 | 名前 | 必須（既定） |
|---|---|---|
| `goal` | Goal, 目的 | はい |
| `done` | Done when, 完了条件 | はい |
| `scope` | Out of scope, 範囲外, May change / must not change, 変えてよい範囲 | いいえ |
| `checks` | Checks, 確認コマンド | いいえ |
| `depends` | Depends on, 依存 | いいえ |
| `access` | External access, 外部アクセス | いいえ |

- 名前は `claude_tickets_host_field_names` で足せます（例: `{done: ["受け入れ条件"]}`）。
- `claude_tickets_host_required_fields: []` にすると、欄の確認をしません。
- プレイブックはテンプレートを入れません。Forgejo の issue フォームの例（実装、下書き、提案。`ja/` と `en/`）が [examples/issue_template/](examples/issue_template/) にあります。プロジェクトのリポジトリの `.forgejo/issue_template/` にコピーしてください。

役は `kind/*` ラベルで選びます。どの役も同じ使い捨ての VM で動きます。違うのは、セッションに渡すものと、ランナーが持ち帰るものです。

| 役 | ラベル | セッションに渡すもの | ランナーが持ち帰るもの | その後 |
|---|---|---|---|---|
| 実装 | なし | チケット、人のコメント、ブランチ | コミット、メモ、分割の依頼 | `review` |
| 下書き | `kind/spec` | 粗いメモ、元ブランチのコード | メモ（本文案と 5 個までの質問） | `review`。本文を直し、`kind/spec` を外して `ready` |
| 提案 | `kind/proposal` | 問い、元ブランチのコード | メモ（選択肢、推奨、根拠） | `review`。コメントで案を選び `ready` |
| 提案の 2 回目 | `kind/proposal` | 同じもの＋選んだ案 | 子チケット（ステータスなしの下書き） | 提案を閉じる |

下書きと提案のセッションはコードを返せません。ランナーはそのコミットを取り出しません。

### 依存の準備: ホストの準備スクリプト

VM はプロキシの許可リストにしか出られないので、ビルドに要るものはセッションの前に取得し、読み込み専用で渡します。

VM の許可リストは、既定では work-vm のリストと同じです。次の変数で変えられます。

| 変数 | 既定 | 意味 |
| --- | --- | --- |
| `claude_tickets_host_allowed_domains` | `claude_incus_sandbox_allowed_domains` | VM のリスト全体（正規表現） |
| `claude_tickets_host_allowed_domains_exclude` | `[]` | そのリストから VM でだけ外すパターン（同じ文字列で書く） |
| `claude_tickets_host_connect_ports` | `claude_incus_sandbox_connect_ports` | VM の CONNECT ポート（HTTPS、SSH） |

VM は Forgejo に届いてはいけません。VM のリストのパターンが `claude_tickets_forgejo_url` のホストに一致すると、playbook は止まります。work-vm がそのマシンを別の用途（SSH など）で使うときに起きます。そのパターンと SSH のポートを、VM のリストから外してください。

```yaml
claude_tickets_host_allowed_domains_exclude: ['^192\.168\.1\.10$']
claude_tickets_host_connect_ports: [443]
```

何を取得するかは、リポジトリごとにホストに置くスクリプトで決めます。スクリプトは `$TIX_CACHE`（`/cache`）に書き込みます。スクリプトはリポジトリに入れないので、upstream のプロジェクト（oe-core、カーネルなど）に何も足さずに済み、セッションが準備の中身を変えることもできません。スクリプトのないリポジトリは、準備なし、`/cache` なしで始めます。

```yaml
claude_tickets_host_prepare:
  my-yocto: "{{ lookup('ansible.builtin.file', 'prepare/my-yocto.sh') }}"
  my-app: |
    # tix-key: requirements.txt
    pip download -r requirements.txt -d "$TIX_CACHE/pip"
```

1. **キャッシュの名前。** セッションの VM を作る前に、ランナーはスクリプトと元ブランチ（実行を始めた時点のもの）のツリーから、キャッシュ用ボリュームの名前を決めます。スクリプトに `# tix-key: <パス> ...` の行があれば、ツリーの代わりにそのパスで決めます（`requirements.txt`、`go.sum`、kas のファイルなど）。こうすると、ほかの場所の変更ではキャッシュを使い回します。準備するのは人がマージする元ブランチだけで、セッションのコミットでは準備しません（blocked だったチケットを続けるときも同じです）。
2. **使い回すか、準備するか。** その名前の準備済みボリュームがあれば使い回します。なければ次のようにします。
   - リポジトリの一番新しいキャッシュをコピーしてボリュームを作ります。スクリプトは新しい分だけ足せば済みます（`# tix-fresh` の行があれば空のボリュームから始めます）。
   - テンプレートを元ブランチのコードとともに `tix-<repo>-<n>-p` にコピーし、ボリュームを `/cache` に書き込み可で付けます。
   - スクリプトを `dev` として `~/work` で走らせます（`#!` の行があればそれで、なければ bash で）。プロキシは使え、Anthropic の設定は渡しません。時間は `claude_tickets_host_prepare_timeout` 分までです。
   - その VM を削除します。
3. **セッション。** セッションの VM（とその確認コマンド）には、ボリュームを `/cache` に読み込み専用で付けます。プロンプトにもそう書きます。レビューの VM にも同じように付けます。そこへの書き込みはボリュームに届きません。
4. **失敗。** 準備が失敗するか時間切れになると、チケットは `failed` になり、出力の最後がコメントされます。ボリュームは削除します。スクリプト（か、元ブランチでスクリプトが読むファイル）を直し、プレイブックを実行して、`ready` にし直してください。
5. **足りない依存。** セッションがないものを要ると気づいたときは、何がなぜ要るかをメモに書いて blocked にします。スクリプト（か、元ブランチでスクリプトが読むファイル）に足すのは人です。無人のセッションが、準備の中身やネットの範囲を広げることはありません。

一時間ごとの片付けで、リポジトリごとに新しい方から `claude_tickets_host_cache_keep`（2）個と使用中のものを残し、ほかのキャッシュ用ボリュームを削除します。

準備用の別のネットはありません。準備はセッションと同じプロキシと許可リストを通ります。スクリプトが取得する先（kas ならレイヤの git の取得元、Yocto なら公式のソースミラー）を許可リストに足してください。足りないものは、最初の準備のログでわかります。

準備スクリプトの例:

| 種類 | スクリプト | セッションでの使い方 |
|---|---|---|
| Yocto（kas） | `DL_DIR=$TIX_CACHE/downloads kas shell <kas.yml> -c "bitbake --runall=fetch <image>"` | `PREMIRRORS` を `file:///cache/downloads`、`SSTATE_MIRRORS` を `file:///cache/sstate` に。`DL_DIR` は手元 |
| Python | `pip download -r requirements.txt -d "$TIX_CACHE/pip"` | `pip install --no-index --find-links /cache/pip -r requirements.txt` |
| Go | `GOMODCACHE="$TIX_CACHE/go" go mod download` | `GOPROXY=file:///cache/go/cache/download GOFLAGS=-mod=mod` |
| Rust | `cargo vendor "$TIX_CACHE/vendor"` | vendor を使う `.cargo/config.toml` |

### work-vm のランナーからの移行

切り替えても、開いているチケットのラベルはそのままです。`tix_host.py migrate` で変える内容を表示し、`--apply` で変えます。

- `status/proposed` → ステータスなし（下書き）
- `status/done` → 閉じる
- `status/in-progress` → `status/failed`（そのセッションは work-vm で動いていて、もうありません）

```bash
sudo systemd-run --pipe --wait -p User=tix-<project> \
  -p LoadCredential=bot-token:/etc/claude-tix-host/<project>/bot-token \
  -E TIX_HOST_CONFIG=/etc/claude-tix-host/<project>/config.toml \
  /usr/bin/python3 -I /usr/local/lib/claude-tix-host/tix_host.py migrate   # 変えるときは --apply を付ける
```

トークンは root だけが読めるままで、`systemd-run` がランナーのユニットと同じ方法で渡します。名前は設定（`claude_tickets_host_user`、`claude_tickets_host_config_dir`）に合わせてください。

## 対話セッションから: `ssh tixctl`

`claude_tickets_tixctl: true` にすると、work-vm の Claude Code のセッションが、ホストを通してチケットを扱えます。work-vm にはトークンも Forgejo への経路もありません。`ssh tixctl` は、ホストでランナーのユーザーとして `tix_host.py ctl` を実行し、ボットのトークンは systemd の credential で渡します。そのため、Forgejo では書いたのはボットになります。managed settings は `ssh tixctl` を許し、`ssh tixctl close` の前にはユーザーに確認します。

| 操作 | すること |
| --- | --- |
| `create <repo> [--label L ...] < 本文` | 下書き（ステータスなし）を作る。本文の 1 行目がタイトル、残りが本文。`L` は `kind/spec`、`kind/proposal`、`interactive`、`heavy`、`model/<m>` |
| `list <repo> [--status S]` | 開いているチケットの番号、ステータス（なしは `draft`）、ラベル、タイトル |
| `read <repo> <n>` | 本文とコメント。それぞれに書いた人（人、ボット、そのほか）を付ける |
| `take <repo> <n>` | `interactive` を付け、ステータスを外し、コメントする。`ready` と `running` は断る |
| `fetch <repo> <n> > ファイル` | 結果リポジトリのブランチ `t/<n>` を git の bundle で出す |
| `comment <repo> <n> < 本文` | コメントする |
| `close <repo> <n> [< 本文]` | コメント（本文、なければ決まった 1 行）を付けて閉じる。`running` は断る |

- どの操作も `status/ready` を付けません。チケットを始めるのは、`claude_tickets_host_humans` の人と、そのリポジトリの `claude_tickets_host_ready_accounts` のアカウントだけです。この経路でボットが書く文の末尾には、印が付きます。
- 引数は記号の少ない語だけにします（英数字と `. _ / = -`）。本文は標準入力で渡します（64 KiB まで、タイトルは 200 文字まで）。
- work-vm で作ったコミットは、ランナーには戻りません。引き継いだチケットは `close` で終えます。ランナーに戻すときは、人が `interactive` を外して `status/ready` を付けます。セッションは `t/<n>` から続け、work-vm のコミットは入りません。

## ボード

`claude_tickets_board_repo` を設定すると、ランナーはそのリポジトリの issue を 1 つ使い、全プロジェクトの開いているチケットを本文に並べます。ステータスごとに分け、`interactive` の付いたチケットは別にまとめ、下書きは最後に置きます。本文は、巡回のあとに中身が変わったときだけ書き換えます。ボットが前に書いた開いているボード（work-vm のランナーのものも）を引き継ぎ、それが閉じられたか消されたときは新しく作ります。

## VM の大きさとストレージプール

チケットの VM の大きさは二通りです。`heavy` ラベル（人が付けます）のチケットは heavy の大きさ、それ以外は通常の大きさになります。一つのチケットの VM（準備、セッション、確認、レビュー）はどれも同じ大きさです。

| | CPU | メモリ | ルートディスク | 変数 `claude_tickets_host_…` |
|---|---|---|---|---|
| 通常 | 2 | 4GiB | 50GiB | `vm_cpu`、`vm_memory`、`vm_disk_size` |
| heavy | 8 | 16GiB | 150GiB | `heavy_vm_cpu`、`heavy_vm_memory`、`heavy_vm_disk_size` |

**ディスクの大きさの根拠。** 50GiB は Linux カーネルのビルドに足ります。カーネル自身の手引きは、ソースとビルドに十分な余裕を見て約 12 GB としていて、履歴をすべて含む git clone は約 4.4 GB です。150GiB は Yocto 向けで、Yocto Project は `core-image-sato` のビルドに 140 GB の空きを求めています。

**ホストに要る量。** 一つのチケットが同時に動かす VM は一つだけです。準備の VM とセッションの VM は、次の VM の前に削除します。同時に動かすチケットは既定で 3 つまで（`claude_tickets_host_max_sessions`）、そのうち heavy は 1 つまで（`claude_tickets_max_heavy`）です。そのため、チケットの VM が使うのは最大で CPU 8 + 2 × 2 = 12 個、メモリ 16 + 4 × 2 = 24GiB です。これに work-vm やホストのほかの分が加わります。

**大きさの付け方。**

- テンプレートは通常の大きさです。通常のディスクの大きさを変えると、次にプレイブックを実行したときにテンプレートを作り直します。
- heavy の VM は、テンプレートからコピーするときに CPU、メモリ、ルートディスクを大きくし、起動後にランナーがルートのファイルシステムを広げます。そのため heavy のディスクは通常より小さくできません。

**ビルドの置き場所。** VM の中から見ると、ルートディスクは ext4 です。bitbake の `TMPDIR` などのビルドディレクトリはこのディスクの `~/work` の下に置き、`/cache`（キャッシュのボリューム、セッションからは読み込み専用）には置きません。プロンプトにもそう書いてあります。シンプロビジョニングのプール（ZFS、LVM thin、btrfs）では書いた分しか場所を取らず、テンプレートのコピーもすぐ終わります。

**ZFS。** ZFS のプールでは、ホストの OpenZFS が 2.2.2 以上である必要があります。2.2.2 でデータが壊れる不具合が直っています。`TMPDIR` を ZFS の上に直接置くと、wic が ext2 系のイメージを作れないことがあります。VM の ext4 の上なら起きないので、これも `TMPDIR` を `~/work` に置く理由です。

## 確かめたこと、まだ確かめていないこと

**Incus なしで確かめたもの**（`make test-tix`）: 偽の Forgejo、Incus、Claude を相手にしたランナー（`tests/tix/test_host_runner.py`）と、ローカルの HTTPS の代役を相手にした中継（`tests/tix/test_relay.py`）。ランナーのテストでは、VM から読むメモ、`~/.tix`、コミットの bundle の大きさの上限と、セッション中の予期しないエラーも確かめます。`make lint` では、ロールのテンプレートをロールのチェックとともに描画し（`tests/check_tickets_templates.py`）、生成した `config.toml` をランナーで読み込みます。

**トークンなしで統合テストで確かめるもの**（ビルド VM の中で `make integration IT_TICKETS_HOST=1`、`tests/check_tickets_host.sh`）: 制限付きプロジェクトと証明書、ブリッジとその ACL、テンプレート VM、それから作ってランナーの証明書で動かす VM。UFW の規則は UFW が有効なときだけ確かめます。ビルド VM では UFW は有効ではありません。

**実機で動かしたもの**（Forgejo は `external`、2026 年 12 月）: 小さな実装チケットを、レビューは on、プルリクエストは off で動かしました。

- 制限付きプロジェクトと証明書、ブリッジとその ACL、テンプレート VM の作成、そこからコピーした VM への `incus exec` と `file push`。VM は始めてから 25 秒で使える状態になりました。
- 本物のサブスクリプションのトークンでの中継。セッションとレビューが動き、コミットが `t/<n>` に戻り、レビューは ok で、チケットは `status/review` になりました。
- 入口確認。必須の欄がない本文では止まり、本文を直したあとに始まりました。
- ボードと、work-vm からの `ssh tixctl`（`list`、`read`、`create`、`close`）。
- `tix-base`。review 中のチケットのブランチの上から始まりました。親と同時に ready を付けたチケットは、親が review になるまで待ちました。どちらも、要約とレビューにはそのチケットのコミットだけが出ました。
- 確認コマンドの欄。コマンドはセッションの VM で動き、結果がチケットに載りました。
- 準備スクリプト（二つ目の tinyproxy を通した GitHub からの `git clone`）。制限付きプロジェクトでキャッシュのボリュームが作られて中身が入り、同時に動いた二つのチケットの VM に `/cache` として読み込み専用で付きました（書き込みは「Read-only file system」で失敗）。
- 変更を求めるレビューと、もう一度のセッション、二回目のレビュー。

**実機ではまだ動かしていないもの:**

- UFW の規則と、コピーへの heavy の大きさの設定とルートのファイルシステムの拡大。
- 二つ目の tinyproxy を通して取得するセッション（準備では取得できた）。
- ボットが AGit でプルリクエストを開けるかと、push への Forgejo の応答。
- 例の issue フォームの Forgejo での見え方。
- 古いキャッシュのボリュームをコピーして新しいものを作ること。
- 本物のセッションとレビューにかかる費用。

**実機で試す順番**（一段ずつ）:

1. 準備スクリプトのないリポジトリの実装チケット一件を、`claude_tickets_host_open_pr: false` で。VM が立ち上がり、セッションが動き、コミットが `t/<n>` に戻り、VM が消えることを確かめます。（レビュー on で済み）
2. 同じものを、確認コマンドの欄付きで。（済み）
3. `claude_tickets_host_open_pr: true` で、ボットがプルリクエストを開けるか。
4. 小さな準備スクリプト（`pip download` など）と、`/cache` を使うチケット。（済み）
5. 例の issue フォームで、`kind/spec` と `kind/proposal` のチケット。

## まだ入れていないもの

決めることか、使ってみることを待っていて、ランナーには入れていません。

- 対話セッションから、work-vm で作ったコミットごとチケットをランナーに戻すこと（`ssh tixctl` は結果リポジトリに書けない）。
- 複数リポジトリのチケット（`kind: repo`）、ポーリングをやめて Forgejo Actions にすること、中継での回数制限と記録。
- 提案の判断待ち用のステータス（今は `status/review` を使う）。

## 止めるとき

`claude_tickets_runner: work-vm` にして（またはチケットを止めて）プレイブックを実行すると、ホストのランナーのユニットを見つけて取り除きます。環境のティアダウンでも同じです。どちらも次のようにします。

- ランナー、中継、二つ目の tinyproxy を止める
- VM の Incus プロジェクト、ブリッジ、ACL とその UFW の規則を削除する
- プレイブックが設定した Incus の HTTPS のアドレスを外す
- 結果、状態、トークンは残す

---

仕様 (playbook を直すとき向け): [../spec/tickets.ja.md](../spec/tickets.ja.md#7-ホストのランナー-claude_tickets_runner-host)
