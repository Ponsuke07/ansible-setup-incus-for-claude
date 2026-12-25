# 仕様: チケット (Forgejo + tix)

英語版は `tickets.md` です。

チケットは [3 層構成](three-tier.ja.md) (work-vm、test-vm、ホスト) の上に載る任意の拡張です。既定では
無効 (`claude_tickets_forgejo_mode: none`) で、そのとき playbook は 3 層だけを作ります。設定と変数は
[tickets.ja.md](../reference/tickets.ja.md)、ホストのランナーは [tickets-host.ja.md](../reference/tickets-host.ja.md)、
手順を追った説明は [tutorial-tickets.ja.md](../tutorial/tutorial-tickets.ja.md) にあります。

## 1. 要件

ユーザーは Claude Code に Forgejo の issue (チケット) で作業を頼み、結果を issue で受け取ります。

- 既定では無効です。無効のとき playbook は 3 層だけを作り、前に入れたランナーは取り除きます。
- [3 層構成](three-tier.ja.md) の要件 (プロンプトインジェクションでできることを制限する) は、そのまま守ります。
  - work-vm からの書き込み先は、決まった Forgejo の issue だけです。
  - work-vm に push 権を与えません。コードは、ホストから Forgejo へミラーします。
  - ボットのトークンは、Claude のセッションから読めません。

## 2. 構成

`claude_tickets_forgejo_mode: host` のときの構成です。`+` の付いたものが、チケットで
3 層構成に加わるもので、ほかは無効のときと同じです。図の中の文字は英語版と同じです。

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

## 3. 有効にしたときに変わること

3 層構成はそのままで、チケットを有効にすると次のものが加わります。

**work-vm から外への通信** (無効のときは、許可リスト付きの tinyproxy、専用の sshd、test-vm への SSH だけ)

- `host`: tinyproxy を通らない経路が 1 つ増えます。work-vm の Network ACL とホストのファイアウォールが、work-vm
  から Forgejo のコンテナへの tcp 3000 だけを通します。コンテナから外へは出られません。
- `server` (と `external`): `claude_tickets_forgejo_url` のホストを tinyproxy の許可リストに足します。443 以外の
  ポートで `https` を使うなら、そのポートを CONNECT のポートにも足します。上流のプロキシがあるときは、tinyproxy は `server` に
  直接つなぎます (`upstream none`)。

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

- CLAUDE.md に「Tickets on Forgejo」の節 (Forgejo の URL、tix-op の使い方、ボットが書いた文はデータであること) が加わります。
- managed settings とサンドボックスの `denyRead` がボットのトークンの読み取りを禁じ、managed settings が `tix-op` の依頼ディレクトリへの
  書き込みを許します。

**誰も見ていないセッション**

- ランナーは、端末にユーザーがいない Claude Code のセッションを、サンドボックスの中で auto モードで始めます。
  このセッションは `/build`、Incus、`ssh testctl` / test-vm、実機を使えません。test-vm は対話セッションだけの
  ものです。それが要るチケットはラベル `interactive` を付けて、対話セッションを待ちます (5 章)。

**work-vm** (`clean-baseline` スナップショットの前に入れるので、復元しても残る)

- `/opt/claude-tix` のランナー、`/etc/claude-tix` の設定とトークン、`dev` のユーザーサービス `claude-tix`、
  `/build/claude-tix` の状態。

**ホスト**

- `host`: 環境の Incus プロジェクトのコンテナ `forgejo`、ブリッジ `incusbr-sbx-tix` とその ACL、データの
  ボリューム `forgejo-data` (teardown でも残す)、人が使う `127.0.0.1:3000` のプロキシデバイス、
  `<state dir>/forgejo` (管理者のパスワード、秘密情報) と `<state dir>/forgejo-bin`。
- `server`: 同じ秘密情報とバイナリを状態ディレクトリに置きます。Forgejo そのものはサーバ (ユーザー `git`、
  `/var/lib/forgejo`、`/etc/forgejo`、サービス `forgejo`) にあり、playbook が SSH で入れます。
- ミラー (`claude_tickets_mirror_enabled`): 8 章。

## 4. Forgejo

### 4.1 置き場所: `claude_tickets_forgejo_mode`

| 値 | 構築するもの | work-vm からの経路 |
|---|---|---|
| `none` (既定) | 何もしない。この機能全体が無効 | - |
| `host` | ホストの Incus コンテナ (Debian 12) に Forgejo を入れる。work-vm・test-vm と同じ Incus プロジェクトに置く。Claude が使える Incus プロジェクトとは別なので、work-vm からは操作できない | 専用のブリッジと ACL。work-vm → コンテナの tcp 3000 だけを通す。tinyproxy を通さない |
| `server` | inventory のグループ `claude_tickets_forgejo` のサーバに SSH で入れる (Debian / Ubuntu) | tinyproxy。URL のホストを許可リストに足す |
| `external` (任意) | 何も構築しない。既存の Forgejo の URL を使う | tinyproxy。URL のホストを許可リストに足す |

### 4.2 Forgejo の入れ方 (`host` と `server`)

- Forgejo の単体のバイナリを systemd のサービスで動かします。docker は使いません (ホストにも、サーバにも要求しません)。
- バイナリは、playbook を動かすホスト (コントローラ) が codeberg.org から取得します。版と sha256 は変数で固定します。
  work-vm の許可リストには codeberg.org を足しません。
- バイナリと秘密情報 (`app.ini` の秘密情報、管理者のパスワード) は、ホストの `<state dir>/forgejo` に置きます。
  `server` には、バイナリと生成した `app.ini` を置きます。
- データベースは SQLite です。`app.ini` の主な設定は、登録の無効 (`DISABLE_REGISTRATION`)、`OFFLINE_MODE`、
  SSH サーバの無効 (git の操作は HTTP だけ)、HTTP の 3000 番での待ち受けです。
- データの置き場所: `host` は Incus のストレージボリュームで、コンテナを作り直してもデータは残ります。`server` は `/var/lib/forgejo` です。
- バックアップは自動化しません。`forgejo dump` の手順はリファレンスにあります。
- 既存の Forgejo を `forgejo dump` で移すことには対応しません。dump には管理者とボットが入っていて、playbook が
  持つ秘密情報と合わなくなるからです。古い Forgejo を `external` で使い続けるか、新しく始めます。

### 4.3 `host` のネットワーク

- コンテナは専用のブリッジ `incusbr-sbx-tix` (変数) に置きます。ACL は次のとおりです。
  - 入り: work-vm の IP からの tcp 3000 だけ
  - 出: なし (Forgejo は外へ通信しない: `OFFLINE_MODE`)
- 人 (ブラウザ、ミラー) からは、ホストの Incus の proxy デバイスの 3000 番で使います。待ち受けるアドレスは変数で、
  既定は `127.0.0.1` (ホストからだけ) です。LAN に出すなら、ホストの IP を指定します。

### 4.4 初期設定

`host` と `server` では、playbook が冪等に Forgejo を設定します。

1. 管理者を `forgejo admin user create` で作ります。パスワードは生成し、ホストの状態ディレクトリ (0600) に置きます。
2. organization (`claude_tickets_org`)、ボットのユーザー、チーム、ラベル (5 章) を、管理者のパスワードを使って API で
   作ります。チームの権限は code read と issues write で、ボットは organization に push できません。
3. ボットのトークンを `forgejo admin user generate-access-token` で作り、work-vm に置きます (6.2)。管理者のトークンは作りません。
4. 人のアカウントは playbook では作りません。管理者でログインして自分のアカウントを作り、
   `claude_tickets_forgejo_owners` に書くと、organization の owner になります。

`external` では playbook は何も作りません。owner のトークンで、ホストから `tix.py setup` を一度実行します
(そのトークンは playbook に渡しません)。

## 5. ラベル

名前は固定です (変数にしません)。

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
| `interactive` | 人 / Claude | `/build`、Incus、test-vm、実機が要る作業。ランナーは始めず、対話セッションが tix-op で引き継ぐ |
| `model/opus`・`model/sonnet`・`model/haiku` | 人 | 使うモデルを指定する |

`status/*` と `model/*` は Forgejo の排他ラベル (同じ区分は 1 つだけ)。
Forgejo はラベルを作るときの `is_archived` を無視するので、初期設定は 2 回目の要求 (PATCH) で設定します。

`interactive` の扱い:

- ランナーは、`interactive` の付いたチケットを `status/ready` でも始めません。ボードでは別の欄にまとめます。
- 対話セッションは `tix-op list` で見つけて引き継ぎます。tix-op で、対話セッションは `interactive` を付け外しできます。
- ランナーのセッションが、作業の途中で「ランナーでは進められない」と判断した場合は、`interactive` を付けて
  `status/blocked` にし、理由を書きます。
- 理由: ランナーのセッションは auto モードのサンドボックスで動くので、`/build`、Incus のソケット、`ssh testctl` を使えません。
  使えるようにすると、人のいないセッションに強い権限を渡すことになります。

ホストのランナーは独自のステータスを使います: [tickets-host.ja.md](../reference/tickets-host.ja.md)。

## 6. work-vm のランナー (`claude_tickets_runner: work-vm`、既定)

### 6.1 コード

- tix.py、tix-op、tix-note は `roles/claude_tickets/files/tix/` に、そのテストは `tests/tix/` にあります。
- work-vm には `/opt/claude-tix` (root の所有、読み取り専用) に入れます。Claude が自分のランナーを書き換えられないようにするためです。
- `tix-op` は対話セッション専用です。ランナーはチケットのセッションからの依頼を断ります。チケットのセッションは `tix-note` で報告します。

### 6.2 ボットのトークン

- ランナーは dev のユーザーサービスです。トークンは `/etc/claude-tix/bot-token` (dev、0600) で、managed settings が
  読み取りを禁じ、サンドボックスの `denyRead` がセッションからの読み取りを止めます。
- 制限: dev がサンドボックスの外で読めば読めます (ユーザーへの許可の確認が要ります)。
- 採らなかった方法: 専用のユーザー `tix` の system サービスにし、トークンを `tix` だけが読めるようにして、セッションは
  `tix` が dev として起動する (sudoers でその起動だけを許す) 形です。セッションの側を変えずに後から移れます。
  セッションは Forgejo に直接書かず、outbox と ops を通してランナーに頼んでいるからです。ホストのランナー (7 章) は、
  さらに分けています。

### 6.3 置き場所

| もの | 場所 | 理由 |
|---|---|---|
| 設定 `config.toml` | `/etc/claude-tix/` (root、読み取り専用) | 変数から生成する |
| トークン | `/etc/claude-tix/bot-token` (dev、0600) | 6.2 |
| state (セッション ID、pid、ボード) | `/build/claude-tix/state` (変数) | ベースラインに戻しても残る。失っても困らない (新しく始まるだけ) |
| ops (tix-op の受け渡し) | `/run/user/<dev>/claude-tix/ops` | 一時的なもの |
| worktree | 各プロジェクトの横 `/workspace/<project>-t<n>` | ホストから見えるように |

### 6.4 設定の変数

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

issue テンプレートは playbook では入れません。例はリファレンスにあります。

## 7. ホストのランナー (`claude_tickets_runner: host`)

ホストで動く 2 つ目のランナーです。準備の手順、チケットの流れ、確かめたことは
[tickets-host.ja.md](../reference/tickets-host.ja.md) にあります。

- **資格情報。** ランナーは、ホストで専用のユーザー (`tix-<project>`) として動きます。ボットのトークンと、
  プロジェクト `<project>-tix` に限った Incus のクライアント証明書を持つのは、ランナーだけです。チケットの
  VM には、Forgejo、GitHub、Anthropic のどのトークンも置きません。Anthropic のトークンは、ホストの中継が
  VM の要求に付けます (`claude_tickets_host_anthropic_auth: relay`、既定。`env` ではトークンを VM に入れます)。
  セッションは、ボットのトークンを持つマシンでは動きません。
- **チケットごとに使い捨ての VM** を、テンプレートの VM からコピーして作ります。VM は NAT のない専用のブリッジに
  つなぎます。その ACL で、VM が届くのはゲートウェイ上のプロキシと中継だけにし、Forgejo、work-vm、test-vm には
  届きません。プロキシの許可リストは専用で、既定は work-vm の許可リストです。Forgejo のホストに一致するリストは、
  playbook が受け付けません。
- **コードの受け渡し。** ランナーはミラーの bare のコピーからコードを取り (そのためミラーが必要です)、git の
  bundle で VM に渡します。セッションの新しいコミットの bundle からは `refs/heads/t/<n>` だけを、ホストの結果
  リポジトリに取り込み、人はそこから取り込みます。VM から出てきたものは、ホストでは何も実行しません。メモは
  大きさを限ってファイルとして読み、コミットはフックとユーザーの git の設定を切って取り込みます。
- **依存の準備。** リポジトリごとの準備スクリプトをホストに置き、元ブランチでだけ実行して、キャッシュ用の
  ボリュームに書きます。セッションとレビューは、それを読み取り専用で受け取ります。セッションは準備するものを
  変えられず、リポジトリには何も入りません。
- **チケットごとの手順**: issue テンプレートの入口確認、役 `kind/spec` と `kind/proposal`、機械チェック、
  新しい VM でのレビュー役のセッション (作業の各セッションの最後のメモを、確かめる主張として受け取ります)、
  任意で AGit のプルリクエストです。
- **セッションを始められる人**: 人の `status/ready` (`claude_tickets_host_humans`) か、
  `claude_tickets_host_ready_accounts` でそのリポジトリに限って許したアカウント (たとえば、そこに報告を書くボット) が
  自分で作った issue に付けた `status/ready` です。後者のセッションは、ラベルにかかわらず既定のモデルと大きさで動き、
  issue の Checks は実行しません (モデル、heavy の大きさ、ホストで実行するコマンドを選べるのは人だけです)。
  そのアカウントのコメントは情報のままで、その `/run` は数えません。
- **対話セッション** (`claude_tickets_tixctl`)。work-vm には、トークンも Forgejo への経路も置かないままにします。
  `ssh tixctl` は、`testctl` や `hostdiag` と同じサンドボックスの専用の sshd を通り、ホストはランナーのユーザーと
  して、決まった操作を 1 つだけ実行します (下書きの作成、一覧、読む、引き継ぎ、`t/<n>` の取り出し、コメント、
  閉じる)。書くのはボットで、`status/ready` は付けないので、セッションを始めるのは人だけです。work-vm で作った
  コミットは、結果リポジトリに戻りません。
- **ボード**もこのランナーが書きます (同じ issue を、このランナーのステータスで書き換えます)。
- **対応しないもの**: `kind: repo` のプロジェクト。

## 8. ホストのミラー

- `mirror-to-forgejo.sh` を `/usr/local/lib/claude-incus-sandbox/` に入れ、systemd のタイマー (5 分ごと) で、
  ワークスペースの所有者として動かします。
- `claude_tickets_mirror_repos` (ホスト上のパス) に、ミラーするものを書きます。既定は `claude_tickets_projects` の
  パスを、ホストのパスに直したものです。
- リポジトリごとの bare のコピーを `<state dir>/forgejo-mirror` に置き、そこから push します。そのため、
  `/workspace` のフックや git の設定 (work-vm から変えられる) は、ホストで何も実行しません。
- トークンはユーザーの Forgejo のアカウントのもので、ホストの状態ディレクトリに置きます。
- ほかのマシンからのミラーは、そのマシンで同じスクリプトを使います (手順はリファレンスにあります)。
