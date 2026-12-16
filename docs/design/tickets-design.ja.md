# チケット運用 (Forgejo + tix) の設計

英語版は `tickets-design.md` です。

チケットは [3 層構成](three-tier-design.ja.md) (work-vm、test-vm、ホスト) の上に載る任意の拡張です。既定では
無効 (`claude_tickets_forgejo_mode: none`) で、そのとき playbook は 3 層だけを作ります。有効にしたときに何が
変わるかは、下の「有効にしたときに変わること」にあります。

状態: 実装済み (2026-12、「実装の分け方」の 6 つすべて)。設定と変数は [tickets.ja.md](../reference/tickets.ja.md)、
手順を追った説明は [tutorial-tickets.ja.md](../tutorial/tutorial-tickets.ja.md) にあります。この文書は設計の記録として
残します。実装が設計と違うところ:

- **管理者のトークンは一切作らない。** 初期設定はコンテナやサーバの `forgejo` CLI と、管理者のパスワードでの
  API で行い、ボットのトークンは `forgejo admin user generate-access-token` で作る。消す管理者トークンはない
  (「初期設定」の 3)。
- **`external`**: playbook は organization、ボット、ラベルを作らない。オーナーのトークンでホストから
  `tix.py setup` を一度実行する (トークンは playbook に渡さない)。
- **`server`**: バイナリと秘密情報 (`app.ini` の秘密情報、管理者のパスワード) は `host` と同じくホストの
  `<state dir>/forgejo` に置き、サーバにはバイナリと生成した `app.ini` を置く。上流のプロキシがあるときは、tinyproxy は
  サーバに直接つなぎ (`upstream none`)、playbook は API をプロキシなしで呼ぶ。
- **`tix-op` は対話セッション専用**: ランナーはチケットのセッションからの依頼を断る。チケットのセッションは
  `tix-note` で報告する。
- **ラベル**: Forgejo はラベルを作るときの `is_archived` を無視するので、2 回目の要求 (PATCH) で設定する。
- **`forgejo dump` での既存の Forgejo の移動** (「今の環境からの移行」の 2) は playbook ではしない。dump には
  管理者とボットが入っていて、playbook が持つ秘密情報と合わなくなる。古い Forgejo を `external` で使い続けるか、
  新しく始める。

あとから、ホストで動く 2 つ目のランナーを足した。下の「ホストのランナー」を見てください。

## 目的

Claude Code に Forgejo の issue (チケット) で作業を頼み、結果を issue で受け取る仕組みを、この playbook の
任意の機能として入れられるようにする。今は別リポジトリ claude-tickets と、手で作った環境 (別のマシンの Forgejo、
環境用のブランチの設定) で動いている。これを変数で有効にできる形にする。

- 既定では無効。無効のときは、今の playbook の動きを何も変えない。
- [3 層構成](three-tier-design.ja.md) の目的 (プロンプトインジェクションでできることを制限する) を崩さない。
  - work-vm からの書き込み先は、決まった Forgejo の issue だけ。
  - work-vm に push 権を与えない。コードは、ホストから Forgejo へミラーする。
  - ボットのトークンを、Claude のセッションから読めないようにする。

## 構成図

`claude_tickets_forgejo_mode: host` のときの構成です。`+` の付いたものが、チケットで
[3 層構成](three-tier-design.ja.md) に加わるもので、ほかは無効のときと同じです。図の中の文字は英語版と同じです。

```
Host                                                    (+ = added by the tickets)
├── tinyproxy (:8888 on the work bridge) ──► allowlist ──► (upstream proxy) ──► Internet
├── dedicated sshd (:2022)  claude-testctl / claude-hostdiag
├── + claude-forgejo-mirror-<project>.timer   (every 5 min, as the owner of the workspace)
│       <workspace>/<repo> ──fetch──► <state dir>/forgejo-mirror/cache (bare)
│                                        └──push (token of your account)──► 127.0.0.1:3000
├── + <state dir>/forgejo      admin password, secrets of app.ini (root, 0600)
├── + <state dir>/forgejo-bin  the Forgejo binary (downloaded from codeberg.org)
├── + proxy device 127.0.0.1:3000 ──► forgejo:3000   (browser, mirror; a LAN IP if set)
│
├── incusbr-sbx-wrk ── work-vm (VM)
│     ACL: tinyproxy :8888, sshd :2022, test-vm :22, + forgejo tcp 3000
│     + claude-tix (user service of dev): tix.py, tix-op, tix-note in /opt/claude-tix
│     +   /etc/claude-tix/bot-token (dev, 0600; Claude Code may not read it)
│     +   starts Claude Code sessions (sandbox, auto mode) in /workspace/<project>-t<n>
│     +   state in /build/claude-tix
│        └──── HTTP, issues and labels as claude-bot ───┐
│                                                       │
├── + incusbr-sbx-tix (10.10.150.1/24) ── forgejo       ▼ (container, Debian 12)
│       ACL: ingress tcp 3000 from work-vm only; no egress
│       /usr/local/bin/forgejo web   (SQLite, no registration, offline, no SSH)
│       /var/lib/forgejo  ◄── storage volume forgejo-data (kept by the teardown)
│
└── incusbr-sbx-tst ── test-vm (VM)   unchanged: ticket sessions do not use it
```

`server` のとき (`external` も似た形):

```
Host
├── tinyproxy: allowlist + the server, no upstream ───────┐
├── + claude-forgejo-mirror-<project>.timer: push ────────┤
├── playbook: API calls, without a proxy ─────────────────┤
│     └── SSH + become: binary, app.ini, the unit ──────┐ │
├── + <state dir>/forgejo, forgejo-bin (secrets stay)   │ │
└── incusbr-sbx-wrk ── work-vm                          │ │
      + claude-tix ── HTTP ──► tinyproxy (above)        │ │
                                                        ▼ ▼
Server (the host of the inventory group claude_tickets_forgejo; Debian / Ubuntu)
├── + forgejo.service (user git), :3000; its firewall: up to its administrator
├── + /etc/forgejo/app.ini (root:git, 0640)
└── + /var/lib/forgejo (SQLite, repositories)
```

`external` は SSH の経路と playbook の API 呼び出しがないだけで同じ形です。Forgejo は利用者のもので、`tix.py setup` は
利用者が一度実行します。playbook はそのホストを
許可リストに足し、ランナーとミラーを入れるだけです。

チケットの流れ: 利用者が issue を書く (ブラウザ → Forgejo)。work-vm のランナーが Forgejo を見て
`status/in-progress` にし、プロジェクトの worktree でセッションを始める。セッションはそこでコミットし、
`tix-note` → ランナー → Forgejo で報告する。利用者がホストでレビューしてマージし、ミラーがその結果を Forgejo に
push する。work-vm の中から Forgejo へ push するものはない。

## 有効にしたときに変わること

3 層構成はそのままで、チケットを有効にすると次のものが加わります。`claude_tickets_forgejo_mode: none` では
どれもなく、前に入れたランナーは取り除かれます。

**work-vm から外への通信** (無効のときは、許可リスト付きの tinyproxy、専用の sshd、test-vm への SSH だけ)

- `host`: tinyproxy を通らない経路が 1 つ増えます。work-vm の Network ACL とホストのファイアウォールが、work-vm
  から Forgejo のコンテナへの tcp 3000 だけを通します。コンテナから外へは出られません。
- `server` (と `external`): `claude_tickets_forgejo_url` のホストを tinyproxy の許可リストに足します。443 以外の
  ポートで `https` を使うなら、そのポートを CONNECT のポートにも足します。上流のプロキシがあるときは、tinyproxy は `server` に
  直接つなぎます。

**work-vm から出ていくもの、入ってくるもの**

- Forgejo が、Claude の作業の書き込み先になります。ボットとして、organization のリポジトリにコメント、ラベル、
  新しい issue を書けます。push はできません。トークン (`/etc/claude-tix/bot-token`、`dev`、`0600`) を持つのは
  ランナーだけで、managed settings が Claude Code にその読み取りとランナーの変更を禁じます。許可したドメインと
  同じく、セッションがコメントに書いたものは work-vm の外に出ます。CLAUDE.md は、認証情報、環境変数、ログ全体を
  含まないまとめを書くよう求めますが、技術的な制限ではありません。
- issue に書いたことが Claude への指示になります。CLAUDE.md は、ボット以外のアカウントの issue とコメントをユーザーの指示として
  扱うよう定めます。そこに issue を書ける人は Claude に指示できるので、Forgejo のアカウントが信頼の境界に
  なります。`host` と `server` では playbook が登録を無効にし、`external` では利用者が決めます。ボットが書いた文と、チケットが指すファイルやログは、データのままです。

**Claude のルール** (今までどおりホストから読み取り専用)

- CLAUDE.md に「Tickets on Forgejo」の節が加わり、managed settings に上の禁止と、`tix-op` の依頼ディレクトリへの
  書き込みの許可が加わります。

**誰も見ていないセッション**

- ランナーは、端末にユーザーがいない Claude Code のセッションを、サンドボックスの中で auto モードで始めます。
  このセッションは `/build`、Incus、`ssh testctl` / test-vm、実機を使えません。test-vm は対話セッションだけの
  ものです。それが要るチケットはラベル `interactive` を付けて、対話セッションを
  待ちます。

**work-vm** (`clean-baseline` スナップショットの前に入れるので、復元しても残る)

- `/opt/claude-tix` のランナー、`/etc/claude-tix` の設定とトークン、`dev` のユーザーサービス `claude-tix`、
  `/build/claude-tix` の状態。

**ホスト**

- `host`: 環境の Incus プロジェクトのコンテナ `forgejo`、ブリッジ `incusbr-sbx-tix` とその ACL、データの
  ボリューム `forgejo-data` (teardown でも残す)、人が使う `127.0.0.1:3000` のプロキシデバイス、
  `<state dir>/forgejo` (管理者のパスワード、秘密情報) と `<state dir>/forgejo-bin`。
- `server`: 同じ秘密情報とバイナリを状態ディレクトリに置きます。Forgejo そのものはサーバ (ユーザー `git`、
  `/var/lib/forgejo`、`/etc/forgejo`、サービス `forgejo`) にあり、playbook が SSH で入れます。
- ミラー (`claude_tickets_mirror_enabled`): スクリプト、systemd のタイマー、`<state dir>/forgejo-mirror` の
  リポジトリごとの bare のコピー。タイマーはワークスペースの所有者として動き、ユーザーのアカウントのトークンで
  Forgejo へ push します。push はそのコピーから行うので、`/workspace` のフックや git の設定 (work-vm から変えられる) は
  ホストで何も実行しません。

## 何を入れるか

| 部品 | 場所 | 今 (claude-tickets) | この設計 |
|---|---|---|---|
| Forgejo | ホスト / 指定サーバ / 既存 | 手で構築 (docker compose) | 新しいロール `claude_tickets_forgejo` が構築する。既存のものも使える |
| 初期設定 (org、ボット、チーム、ラベル) | Forgejo | `tix.py setup` を手で実行 | playbook が実行する |
| ランナー `tix` と `tix-op`、`tix-note` | work-vm | `/workspace/claude-tickets`、`vm/install-runner.sh` | 新しいロール `claude_tickets` が入れる。コードはこのリポジトリに移す |
| ランナーの設定 (プロジェクトの一覧など) | work-vm | `config.toml` (手で編集) | 変数から生成する |
| ミラー | ホスト | `host/mirror-to-forgejo.sh` を手で導入 | ロールがホストに入れる (systemd のタイマー) |
| CLAUDE.md の例外、managed settings の読み取り禁止、許可リスト | ホスト → work-vm | 環境用のブランチで手で追加 | 有効にすると、テンプレートが自動で足す |

## Forgejo の置き場所: `claude_tickets_forgejo_mode`

| 値 | 構築するもの | work-vm からの経路 |
|---|---|---|
| `none` (既定) | 何もしない。この機能全体が無効 | - |
| `host` | ホストの Incus コンテナ (work-vm・test-vm と同じ Incus プロジェクト `claude-sandbox`、Debian 12) に Forgejo を入れる。Claude が使える Incus プロジェクトとは別なので、work-vm からは操作できない | 専用のブリッジと ACL。work-vm → コンテナの tcp 3000 だけを通す。tinyproxy を通さない |
| `server` | inventory のグループ `claude_tickets_forgejo` のサーバに SSH で入れる (Debian / Ubuntu) | tinyproxy。URL のホストを許可リストに自動で足す |
| `external` (任意) | 何も構築しない。既存の Forgejo の URL を使う (今の形) | tinyproxy。URL のホストを許可リストに自動で足す |

### Forgejo の入れ方 (`host` と `server` で共通)

- Forgejo の単体のバイナリと systemd のサービスで動かす。docker は使わない (ホストにも、サーバにも要求しない)。
- バイナリは、playbook を動かすホスト (コントローラ) が codeberg.org から取得する。版と sha256 は変数で固定する。
  work-vm の許可リストには codeberg.org を足さない。
- データベースは SQLite。`app.ini` の主な設定:
  - 登録は無効 (`DISABLE_REGISTRATION`)
  - `OFFLINE_MODE`
  - SSH サーバは無効 (git の操作は HTTP だけ)
  - 待ち受けは HTTP の 3000
- データの置き場所:
  - `host`: Incus のストレージボリューム。コンテナを作り直してもデータは残る。
  - `server`: `/var/lib/forgejo`
- バックアップは `forgejo dump` の手順を README に書くだけで、自動化はしない (最初の版)。

### `host` のネットワーク

- 新しいブリッジ `incusbr-sbx-tix` (変数) にコンテナを置く。ACL は次のとおり。
  - 入り: work-vm の IP から tcp 3000 だけ
  - 出: なし。Forgejo は外へ通信しない (`OFFLINE_MODE`)
- 人 (ブラウザ、ミラー) からは、Incus の proxy デバイスでホストのアドレスに 3000 を出す。
  - 待ち受けるアドレスは変数で指定する。既定は `127.0.0.1` (ホストからだけ)。
  - LAN に出す場合は、ホストの IP を指定する。

## 初期設定

今の `tix.py setup` と同じことを、playbook が冪等に行う。

1. 管理者ユーザーを `forgejo admin user create` で作る。パスワードは生成し、ホストの状態ディレクトリ
   (`/var/lib/claude-incus-sandbox/...`、0600) に置く。
2. org (`claude_tickets_org`)、ボットのユーザー、チーム、ラベル (後述の「ラベル」) を作る。
   - チームの権限: code read、issues write
   - ボットは org に push できない
3. ボットのトークンを作り、work-vm に置く (後述)。そのあと、管理者のトークンは消す。
4. 人のアカウントは playbook では作らない。README に「管理者でログインして自分のアカウントを作る」と書く。
   - 作ったアカウントを org の owner にするのは、変数 `claude_tickets_forgejo_owners` で指定できるようにする。

`external` のときは、1〜3 を `tix setup` と同じ API で行う。管理者のトークンは一時的に渡してもらう
(変数か、ファイルのパス)。

## ラベル

名前は今の claude-tickets のものに固定する (変数にしない)。`interactive` を新しく足す。

| ラベル | 付ける人 | 意味 |
|---|---|---|
| `status/proposed` | Claude | Claude が作った (分けた) チケット。人が見て ready にする |
| `status/ready` | 人 | Claude が着手してよい |
| `status/in-progress` | Claude | セッションが作業中 |
| `status/blocked` | Claude | 人の返答待ち |
| `status/review` | Claude | 作業が終わり、レビュー待ち |
| `status/done` | 人 / Claude | 完了 (close) |
| `status/failed` | Claude | セッションがエラーで終わった |
| `heavy` | 人 | VM や大きなビルドを使う (同時に動かす数を制限する) |
| `interactive` (新規) | 人 / Claude | `/build`、Incus、test-vm、実機が要る作業。ランナーは始めず、対話セッションが tix-op で引き継ぐ |
| `model/opus`・`model/sonnet`・`model/haiku` | 人 | 使うモデルを指定する |

`status/*` と `model/*` は Forgejo の排他ラベル (同じ区分は 1 つだけ)。

`interactive` の扱い:
- ランナーは、`interactive` の付いたチケットを `status/ready` でも始めない。ボードでは別の欄にまとめる。
- 対話セッションは `tix-op list` で見つけて引き継ぐ。tix-op は、対話セッションが `interactive` を付け外しできるようにする。
- ランナーのセッションが、作業の途中で「ランナーでは進められない」と判断した場合は、`interactive` を付けて
  `status/blocked` にし、理由を書く (2026-12-11 に、ランナーのセッションが `/build` に書けずに止まった例がある)。
- 理由: ランナーのセッションは auto モードのサンドボックスで動くので、`/build`、Incus のソケット、`ssh testctl` を使えない。
  使えるようにすると、人のいないセッションに強い権限を渡すことになる。

## work-vm のランナー

### コード

- claude-tickets の `tix/` (tix.py、tix-op、tix-note) とテストを、`roles/claude_tickets/files/tix/` と
  `tests/` に移す。以後の開発はこのリポジトリの next で行う。
- work-vm には `/opt/claude-tix` (root の所有、読み取り専用) として入れる。Claude が自分のランナーを
  書き換えられないようにするため。今は /workspace にあるので書き換えられる。

### ボットのトークンをセッションから読めないようにする (案 A に決定)

| 案 | 内容 | トークンを読めるか |
|---|---|---|
| A. 今と同じ (採用) | ランナーを dev の user サービスで動かす。トークンを managed settings で読み取り禁止にする | dev がサンドボックスの外で読めば読める (許可の確認が要る) |
| B. 専用ユーザー (不採用) | ランナーを system サービスとして専用ユーザー `tix` で動かす。トークンは `tix` だけが読める (0600)。セッション (claude) は `tix` が dev として起動する (sudoers で、その起動だけを許す) | dev は読めない。sudo (人の承認が要る) を使わない限り読めない |

2026-12-11 に A に決定した (今の運用を変えない)。B には、セッションの側を変えずに後から移れる。セッションは今でも Forgejo に直接書かず、outbox と ops を通して
ランナーに頼んでいるため。

### 置き場所

| もの | 場所 | 理由 |
|---|---|---|
| 設定 `config.toml` | `/etc/claude-tix/` (root、読み取り専用) | 変数から生成する |
| トークン | `/etc/claude-tix/bot-token` (dev、0600) | 案 A。managed settings の deny とサンドボックスの denyRead で、セッションからの読み取りを止める |
| state (セッション ID、pid、ボード) | `/build/claude-tix/state` (変数、決定) | ベースラインに戻しても残る。失っても困らない (新しく始まるだけ) |
| ops (tix-op の受け渡し) | `/run/user/<dev>/claude-tix/ops` | 一時的なもの |
| worktree | 今と同じく、各プロジェクトの横 `/workspace/<project>-t<n>` | ホストから見えるように |

### 設定の変数

```yaml
claude_tickets_projects:
  - name: my-project              # Forgejo のリポジトリ名
    path: /workspace/my-project
    base: main
  - name: my-manifest             # repo ツールの作業場所: チケットは manifest のリポジトリに書く
    kind: repo
    path: /workspace/my-workspace
claude_tickets_default_model: sonnet
claude_tickets_commit_author: "Your Name <you@example.com>"
claude_tickets_language: Japanese
claude_tickets_board_repo: ""      # 空ならボードなし
```

## ホストのランナー (`claude_tickets_runner: host`)

「実装の分け方」の 6 つのあとに、2 つ目のランナーとして足した。上の work-vm のランナーが、今も既定である。
準備の手順、チケットの流れ、確かめたことは [tickets-host.ja.md](../reference/tickets-host.ja.md) にあり、この節には設計を
残す。実機では、小さなチケットで試しただけである。

- **資格情報。** ランナーは、ホストで専用のユーザー (`tix-<project>`) として動く。ボットのトークンと、
  プロジェクト `<project>-tix` に限った Incus のクライアント証明書を持つのは、ランナーだけである。チケットの
  VM には、Forgejo、GitHub、Anthropic のどのトークンも置かない。Anthropic のトークンは、ホストの中継が
  VM の要求に付ける (`claude_tickets_host_anthropic_auth: relay`、既定。`env` ではトークンを VM に入れる)。
  上の案 B よりさらに分けていて、セッションはボットのトークンを持つマシンでは動かない。
- **チケットごとに使い捨ての VM** を、テンプレートの VM からコピーして作る。VM は NAT のない専用のブリッジに
  つなぐ。その ACL で、VM が届くのはゲートウェイ上のプロキシと中継だけにし、Forgejo、work-vm、test-vm には
  届かない。プロキシの許可リストは専用で、既定は work-vm の許可リストである。Forgejo のホストに一致するリストは playbook が受け付けない。
- **コードの受け渡し。** ランナーはミラーの bare のコピーからコードを取り (そのためミラーが必要)、git の
  bundle で VM に渡す。セッションの新しいコミットの bundle からは `refs/heads/t/<n>` だけを、ホストの結果
  リポジトリに取り込み、人はそこから取り込む。VM から出てきたものは、ホストでは何も実行しない。メモは
  大きさを限ってファイルとして読み、コミットはフックとユーザーの git の設定を切って取り込む。
- **依存の準備。** リポジトリごとの準備スクリプトをホストに置き、元ブランチでだけ実行して、キャッシュ用の
  ボリュームに書く。セッションはそれを読み取り専用で受け取る。セッションは準備するものを変えられず、
  リポジトリには何も入らない。
- **チケットごとの手順を増やした**: issue テンプレートの入口確認、役 `kind/spec` と `kind/proposal`、
  機械チェック、新しい VM でのレビュー役のセッション、任意で AGit のプルリクエスト。
- **対話セッション** (`claude_tickets_tixctl`、あとから足した)。work-vm には、トークンも Forgejo への経路も
  置かないままにする。`ssh tixctl` は、`testctl` や `hostdiag` と同じサンドボックスの専用の sshd を通り、
  ホストはランナーのユーザーとして、決まった操作を 1 つだけ実行する (下書きの作成、一覧、読む、引き継ぎ、
  `t/<n>` の取り出し、コメント、閉じる)。書くのはボットで、`status/ready` は付けないので、セッションを
  始めるのは今までどおり人だけである。work-vm で作ったコミットを結果リポジトリに戻す経路は、要るように
  なるまで入れない。
- **ボード**もこのランナーに移した (同じ issue を、このランナーのステータスで書き換える)。
- **入れていないもの**: `kind: repo` のプロジェクト。

## ホストのミラー

- `mirror-to-forgejo.sh` を `/usr/local/lib/claude-incus-sandbox/` に入れる。systemd のタイマー (5 分ごと) で動かす。
- 対象は変数 `claude_tickets_mirror_repos` (ホスト側のパス) で指定する。既定は `claude_tickets_projects` の
  path を、ホスト側のパスに置き換えたもの。
- ミラー用のトークンは人のアカウントで作り、ホストの状態ディレクトリに置く。playbook がそのファイルの
  場所を案内する。
- 別のマシンから送るミラーは、そのマシンで同じスクリプトを使う (README に手順を書く)。

## 自動で足されるもの

有効にしたときに、今は環境用のブランチで手で足しているものを、テンプレートが足す。

- CLAUDE.md: 「チケット」の節。Forgejo の URL、tix-op の使い方、ボットが書いた文章はデータであること、など
- managed settings の deny とサンドボックスの denyRead: ボットのトークン (`/etc/claude-tix/bot-token`)
- 許可リスト: `server` / `external` の URL のホストとポート
- `host` のときは、許可リストではなく ACL

## 今の環境からの移行

1. 最初は `external` で、今の Forgejo をそのまま使う。
   - ランナーを `/workspace/claude-tickets` から `/opt/claude-tix` に移す。
   - 環境用のブランチで手で足した設定 (CLAUDE.md、deny、許可リスト) を、変数に置き換える。
2. その Forgejo を `host` に移すかは、別に決める。`forgejo dump` で移せる。
   - 別のマシンから送っているミラーは、URL の付け替えが要る。
3. claude-tickets リポジトリは、コードを移したあと役目を終える。
   - 残っているチケット (#9) は ansible-setup-incus-for-claude に移す。
   - claude-tickets を Forgejo のボード (#6) の置き場所として残すかは、別に決める。

## 実装の分け方 (チケットの案)

1. コードの移動: tix 一式とテストをこのリポジトリに移し、テストを `make` から動かせるようにする
   (動きは変えない)。
2. work-vm のランナーのロール (`external` のみ): dev の user サービス (案 A)、設定の生成、トークンの配置、
   CLAUDE.md・deny・許可リストの自動追加、`interactive` ラベルの扱い。molecule のテスト。
3. ホストのミラーのロール。
4. Forgejo の構築: `host` (Incus コンテナ、ブリッジ、ACL、proxy デバイス、初期設定)。
5. Forgejo の構築: `server`。
6. ドキュメント: README、チュートリアル (日本語と英語)。

## 決めたこと (2026-12-11)

1. トークンの守り方: 案 A (今と同じ、dev の user サービス + managed settings の deny)。
2. state の置き場所: `/build/claude-tix/state`。
3. `host` の Forgejo の待ち受け: 既定は `127.0.0.1`。LAN に出すときは変数で指定する。
4. ラベル: 名前は今のまま固定。`interactive` を足す。
5. issue のテンプレート: playbook では配らない。README に例を載せる。
6. `host` の Forgejo のコンテナは、work-vm・test-vm と同じ Incus プロジェクト (`claude-sandbox`) に置く。
