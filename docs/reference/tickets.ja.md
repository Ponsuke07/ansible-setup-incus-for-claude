# チケット: Forgejo の issue で作業を頼む (任意)

[English](tickets.md)

ロール `claude_tickets` を使うと、Forgejo の issue (チケット) で Claude Code に作業を頼めます。
work-vm のランナー (tix) が issue を見て、`status/ready` にしたチケットごとに Claude Code の
セッションを始めます。セッションはプロジェクトの隣の worktree (`/workspace/<project>-t<n>`) の
ブランチ `t/<n>` で作業し、チケットに報告します。レビューとマージは、対話セッションの作業と同じく
ホストで行います。

既定では無効 (`claude_tickets_forgejo_mode: none`) で、そのとき playbook はチケットなしでサンドボックスを作ります。
有効にしたときにサンドボックスの何が変わるかは、[README](../../README.md#tickets-optional) にまとめてあります。このページは設定の手順です。

このページで説明するのは、work-vm で動く既定のランナーです (`claude_tickets_runner: work-vm`)。
`claude_tickets_runner: host` にすると、ランナーがホストで動き、チケットごとに使い捨ての VM を作ります。
実機では、小さなチケットで試しただけです。説明は [tickets-host.ja.md](tickets-host.ja.md) にあります。

チケットの Forgejo は playbook が作ります。`claude_tickets_forgejo_mode: host` では環境の Incus コンテナに作ります
(「コンテナの Forgejo」)。これがいちばん簡単です。`server` では手元のサーバに SSH でインストールします (「サーバの Forgejo」)。
また、`external` を選ぶと、すでに動いている Forgejo を使うこともできます (「既存の Forgejo」)。

## playbook が入れるもの

work-vm には次のものを入れます。`clean-baseline` スナップショットより前に入れるので、ベースラインに戻しても残ります。

| 内容 | 場所 |
| --- | --- |
| ランナー (`tix.py`、`tix-op`、`tix-note`)。root の所有、読み取り専用 | `/opt/claude-tix/tix/` |
| 変数から生成した設定 | `/etc/claude-tix/config.toml` |
| ボットのトークン (dev、`0600`) | `/etc/claude-tix/bot-token` |
| dev のユーザーサービス (dev のログインで起動。linger はなし) | `/etc/systemd/user/claude-tix.service` |
| 状態 (セッション ID、pid、ボードの issue) | `/build/claude-tix/state` (ビルド用データディスクがなければ `~dev/.local/state/claude-tix`) |
| `tix-op` の依頼 | `/run/user/<dev の uid>/claude-tix/ops` |

Claude Code とプロキシの設定には、次のものを加えます:

- managed settings: トークンの読み取りとランナーの変更を禁止し、`tix-op` の依頼ディレクトリへの
  書き込みを許可します。
- managed CLAUDE.md: 「Tickets on Forgejo」の節。`tix-op` と `tix-note` の使い方、Forgejo と通信するのは
  ランナーだけであること、ボット以外のアカウントの issue はユーザーの指示であることが書いてあります。
- tinyproxy の許可リスト (`server`、`external`): `claude_tickets_forgejo_url` のホスト。`https` で 443 以外のポートを使う場合は、
  そのポートを CONNECT のポートに足します。

`claude_tickets_forgejo_mode: none` (既定) ではどれも入りません。以前に playbook が入れたランナーは
止めて削除します (状態のディレクトリは残します)。

## 変数

`group_vars/all.yml` (またはその環境の `envs/` のファイル) に書きます。既定値と説明は
`roles/claude_tickets/defaults/main.yml` にあります。変数の一覧表は [英語版](tickets.md#variables) にあります。例:

```yaml
claude_tickets_forgejo_mode: host                  # または server。external は「既存の Forgejo」
claude_tickets_forgejo_version: "12.0.0"
claude_tickets_forgejo_sha256: "<forgejo-12.0.0-linux-amd64 の sha256>"
claude_tickets_projects:
  - name: my-project               # Forgejo のリポジトリ
    path: /workspace/my-project    # work-vm の git リポジトリ
    base: main                     # チケットのブランチの起点
  - name: my-manifest              # repo ツールの作業場所: チケットはマニフェストのリポジトリに書く
    kind: repo
    path: /workspace/my-workspace
claude_tickets_commit_author: "Your Name <you@example.com>"
claude_tickets_language: Japanese  # チケットに書くメモの言語
claude_tickets_board_repo: my-project   # 開いているチケットの一覧の issue を置くリポジトリ (空: なし)
```

Forgejo そのものの変数は、下のモードごとの節にあります。

## コンテナの Forgejo (`claude_tickets_forgejo_mode: host`)

`host` では、playbook が環境の Incus プロジェクトに Forgejo のコンテナ (Debian 12) を作ります。詳しくは
[英語版](tickets.md#forgejo-in-a-container-claude_tickets_forgejo_mode-host) にあります。

- ネットワーク: 専用のブリッジ `incusbr-sbx-tix` と ACL。受け付けるのは work-vm からの tcp 3000 だけで、外向きの通信はありません。
  tinyproxy を通らないので、許可リストには何も足しません。ランナーの URL は `claude_tickets_forgejo_host_url` です。
- 人 (ブラウザ、ミラー) からのアクセス: ホストの `claude_tickets_forgejo_listen_address`:`_listen_port` (既定 `127.0.0.1:3000`) の
  proxy デバイス。
- Forgejo: 単体のバイナリと systemd、SQLite、ユーザー登録なし、オフラインモード、SSH なし。バイナリはホストが codeberg.org から
  ダウンロードします。`claude_tickets_forgejo_version` と `claude_tickets_forgejo_sha256` を設定してください (既定なし)。
  ホストから codeberg.org に届かないときは、ホストにファイルを置いて `claude_tickets_forgejo_binary_src` を指定します。
- 初期設定 (冪等): 管理者 (パスワードは `<state dir>/forgejo/admin-password`)、organization、ラベル、チーム、
  ボット (`claude_tickets_bot`) とそのトークン。トークンは、スナップショットの前に work-vm の `/etc/claude-tix/bot-token` に置きます。
- 人が使うアカウントは playbook では作りません。管理者でログインして自分のアカウントを作り、`claude_tickets_forgejo_owners` に
  書いてもう一度実行すると、organization のオーナーになります。
- teardown はコンテナ、ブリッジ、ACL を消し、データのボリューム `forgejo-data`、`<state dir>/forgejo`、`<state dir>/forgejo-bin` (バイナリ) は残します。

## サーバの Forgejo (`claude_tickets_forgejo_mode: server`)

`server` では、playbook が手元のサーバ (Debian か Ubuntu) に SSH で Forgejo を入れます。対象のサーバは、inventory の
グループ `claude_tickets_forgejo` に登録した 1 台のホストです。playbook は今までどおり環境のホストで動き、サーバは
委任 (delegate) で操作するので、`site.yml` は変えません。
[`inventory.forgejo-server.example.yml`](../../inventory.forgejo-server.example.yml) をコピーしてサーバを書き、
両方の inventory を渡します:

```bash
ansible-playbook -i inventory.yml -i my-forgejo-server.yml site.yml -K
```

```yaml
claude_tickets_forgejo_mode: server
claude_tickets_forgejo_url: "http://forgejo.example.lan:3000"   # work-vm、人、playbook がこの URL を使う
claude_tickets_forgejo_version: "12.0.0"
claude_tickets_forgejo_sha256: "<forgejo-12.0.0-linux-amd64 の sha256>"
```

- サーバ: python3、ホストからの SSH、`sudo` を使えるユーザーが要ります。`ansible_become_password` は inventory に
  書きます。パスワードが同じなら、`-K` で入力したものが使われます。playbook は apt で `git` を入れ、ユーザー `git`、`/var/lib/forgejo`
  (データ: SQLite とリポジトリ)、`/etc/forgejo/app.ini` (`root:git`、`0640`)、systemd の
  サービス `forgejo` を作ります。Forgejo は `app.ini` を書き換えません。待ち受けは `claude_tickets_forgejo_server_http_addr` (既定 `0.0.0.0`) と
  `claude_tickets_forgejo_port` (3000) です。
- ファイアウォール: サーバの管理者に任せます。環境のホスト (work-vm の tinyproxy、playbook の API 呼び出し、
  ミラー) と、Web を使う人に tcp `claude_tickets_forgejo_port` を開けてください。ほかのポートは要りません。Forgejo の
  SSH は使わず、git は HTTP で通信します。
- work-vm からは tinyproxy を通ります。URL のホストを許可リストに足します (`https` で 443 以外のポートを使う場合は、
  そのポートを CONNECT のポートにも足します)。上流のプロキシ (`claude_incus_sandbox_upstream_proxy`) があるときは、
  tinyproxy はそのホストに直接つなぎます。環境のホストからサーバへは直接届くためです。
- バイナリと秘密情報は、`host` と同じくホストに置きます。バイナリはホストが `<state dir>/forgejo-bin` にダウンロードし、
  サーバにコピーします。`claude_tickets_forgejo_binary_src` の使い方も `host` と同じです。`app.ini` の秘密情報と管理者のパスワードは
  `<state dir>/forgejo` (root、`0600`) に置きます。初期設定とボットのトークンも `host` と同じです。API は、ホストから
  `claude_tickets_forgejo_url` へプロキシなしで呼びます。
- バックアップ: サーバで `sudo -u git /usr/local/bin/forgejo --config /etc/forgejo/app.ini dump` (自動化なし)。
- teardown はサーバに触れません。データとサービスは残ります。要らなくなったら、サーバで
  `systemctl disable --now forgejo` で止めてください。

## 使い方

- Forgejo にチケットを書いて `status/ready` にします。ランナーは `claude_tickets_poll_seconds` 以内に
  セッションを始めます。セッションはチケットに返事を書き、`status/review` (完了)、`status/blocked`
  (質問)、`status/failed` のどれかにします。`status/blocked` のチケットには、コメントで答えて、もう一度 `status/ready` にします。
- ラベル `interactive` のチケットはランナーが始めません。チケットのセッションはサンドボックスの中で
  auto モードで動くので、`/build`、Incus、`ssh testctl` / test-vm、実機を使えません。それが要ると
  分かったセッションは、`interactive` と `status/blocked` を付け、残りの作業を書きます。こうした
  チケットは対話セッションで引き継ぎます (「my-project のチケット 12 を引き継いで」)。Claude は
  `/opt/claude-tix/tix/tix-op` で読み、コメントし、状態を変えます。`tix-op` は対話セッション専用です。
  チケットのセッションの `PATH` にはなく、ランナーは、自分が始めたセッションのプロセスからの依頼を断ります。
- ランナーのログ (work-vm で): `journalctl --user -u claude-tix`
- 変数を変えたら playbook を実行します。dev がログインしていればランナーを再起動します。再起動しても
  動いているセッションは止まらず、再起動したランナーがそれらを引き継ぎます。

## Forgejo へのミラー

セッションは Forgejo 上のリポジトリの clone で作業し、work-vm には push の権限がありません。
そのため、ホストのリポジトリを Forgejo に反映しておく必要があります。ロール `claude_tickets_mirror` が
ブランチとタグをミラーします。ホストで消したブランチは Forgejo でも消えます。既定では無効です。
変数の例は [英語版](tickets.md#mirror-to-forgejo) と同じです。

- `/usr/local/lib/claude-incus-sandbox/mirror-to-forgejo.sh`、`<state dir>/forgejo-mirror/` に生成する
  `mirror.conf`、system ユニット `claude-forgejo-mirror-<Incus プロジェクト>.service` と `.timer` (5 分ごと、
  `claude_tickets_mirror_interval`) を入れます。`mirror.conf` はスクリプトが source するので、root の所有にします。
- サービスはホストのワークスペースの所有者として動きます (`claude_tickets_mirror_user` で変更可)。
  こうすると、git が dubious ownership で止まらず、ログインしていなくても動き (linger 不要)、トークンはその
  ユーザーだけが読めます。
- サービスの `no_proxy` は `claude_tickets_mirror_no_proxy` です。既定は playbook を実行したシェルの
  `no_proxy` に、playbook が作る Forgejo のホスト (`host`、`server`) を足したものです。環境変数や
  `~/.curlrc` のプロキシをその Forgejo に使わないためです。`external` では Forgejo のホストを足しません。
  その Forgejo にプロキシを使わないなら、`claude_tickets_mirror_no_proxy` に自分で足してください。
- スクリプトは `~/.gitconfig` と `/etc/gitconfig` を読まないので、`url.*.pushInsteadOf` で push 先が
  変わることはありません。`/workspace` のリポジトリは work-vm から変えられるので、そこからは push
  しません。`<state dir>/forgejo-mirror/cache/` の bare のコピーに fetch し、そこからフックなしで
  push します。リポジトリのフックと `.git/config` がホストで何かを実行することはありません。
- `kind: repo` のプロジェクト (repo ツールの作業場所) はミラーしません。そのリポジトリがある
  場所からミラーしてください (下記)。
- トークンは playbook が作りません。そのアカウントで Forgejo の「設定 → アプリケーション」から
  作ります。権限はリポジトリの読み書きで、`claude_tickets_mirror_auto_create` を使うなら organization の読み書きも要ります。
  トークンは `<state dir>/forgejo-mirror/token` (0600、ミラーのユーザーの所有) に置きます。ファイルがなければ
  playbook は手順を表示してタイマーを止めたままにするので、作ってからもう一度実行します。
- 確認: `sudo -u <user> /usr/local/lib/claude-incus-sandbox/mirror-to-forgejo.sh -n -c <state dir>/forgejo-mirror/mirror.conf`
  (`-n`: push しない)、`journalctl -u claude-forgejo-mirror-<Incus プロジェクト>`
- `false` に戻すか teardown すると、タイマーを止めてユニットと `mirror.conf` を消します (トークンは残します)。

playbook の管理外のマシン (bare リポジトリのあるサーバなど) からミラーするときは、
`roles/claude_tickets_mirror/files/mirror-to-forgejo.sh` と `mirror.conf.example` をコピーし、
`~/.config/forgejo-mirror/mirror.conf` とトークンを置いて、`-n` で試してから systemd のユーザー
タイマーか cron で 5 分ごとに動かします。1 つのリポジトリをミラーするのは 1 か所だけにします。

## 既存の Forgejo (`claude_tickets_forgejo_mode: external`、任意)

すでに動いている Forgejo があれば、playbook が作る代わりにそれを使えます。そのとき playbook は、そのホストを
tinyproxy の許可リストに足し、ランナー (有効ならミラーも) を入れるだけです。organization、ボット、その
トークン、ラベルはユーザーが用意します。

```yaml
claude_tickets_forgejo_mode: external
claude_tickets_forgejo_url: "http://forgejo.lan:3000"
claude_tickets_bot_token_file: "/home/me/.config/claude-tix/bot-token"   # ホスト上
```

URL は、ホストの tinyproxy 経由でつながる必要があります。playbook は URL のホスト名を許可リストに足しますが、
環境のホスト自身がそこにつなげることも確かめてください (LAN のアドレスならファイアウォールも)。

Forgejo を一度だけ準備します:

1. organization (既定 `claude`) と、プロジェクトごとのリポジトリを `claude_tickets_projects` と同じ名前で
   作ります。中身はホストから入れます (プロジェクトのミラー push など)。ボットにも work-vm にも
   push の権限はありません。
2. ボットのユーザー (既定 `claude-bot`) と、ボットのトークンを作ります。スコープは `read:user`、
   `read:organization`、`write:issue`、`read:repository` です。トークンは、playbook を実行するユーザーが
   読めるホスト上のファイルに置きます (例: `~/.config/claude-tix/bot-token`、`chmod 600`)。
3. ラベルとボットのチームを `tix.py setup` で作ります。**ホストで**このリポジトリから、organization の
   オーナーのトークン (スコープ `write:organization` と `read:user`) で実行します。このトークンは
   work-vm には要らないので置かず、使ったら削除してください:

   ```bash
   cat > /tmp/tix-setup.toml <<'EOF'
   [forgejo]
   url = "http://forgejo.lan:3000"
   org = "claude"
   EOF
   python3 roles/claude_tickets/files/tix/tix.py -c /tmp/tix-setup.toml setup \
     --admin-token-file ~/.config/claude-tix/admin-token --bot claude-bot
   ```

   何度実行しても同じ結果になります。新しい版でラベル (例: `interactive`) が増えたら、もう一度
   実行します。それまでもランナーは動き、ラベルがないことを警告します。ホストのランナーで
   `claude_tickets_host_open_pr: true` にするときは、`--pulls yes` を付けます。ボットのチームが
   プルリクエストを書けるようになります ([tickets-host.ja.md](tickets-host.ja.md#プルリクエスト))。
   付けずに実行すると、その権限はまた外れます。

## claude-tickets からの移行

claude-tickets のチェックアウトからランナーを動かしていた場合 (`vm/install-runner.sh`、ユーザーユニット
`tix-runner.service`):

1. その `config.toml` から変数を設定します。`[projects.*]` は `claude_tickets_projects`、`git_author` は
   `claude_tickets_commit_author`、`token_file` は `claude_tickets_bot_token_file` です。トークンはホストに
   コピーします。
2. work-vm で、セッションが動いていないこと (`journalctl --user -u tix-runner` の `start` と `end` の数が
   同じ) を確かめてから、`systemctl --user disable --now tix-runner.service` を実行し、
   `~/.config/systemd/user/tix-runner.service` を削除します。このファイルがある間は、二つのランナーが
   同じチケットを二重に始めないよう、playbook が止まります。
3. 古いランナーのためにテンプレートへ手で足したもの (CLAUDE.md のチケットの節、トークンの deny、
   `claude_incus_sandbox_allowed_domains` の Forgejo のホスト) を外します。今はロールが足します。
4. 新しいランナーが動き出す前 (playbook の前) に、work-vm で dev として古いランナーの状態をコピーします:
   `mkdir -p /build/claude-tix/state && cp -a /workspace/claude-tickets/state/. /build/claude-tix/state/`
   (`claude_tickets_state_dir` を変えたらそちらへ)。形式は同じなので、blocked のチケットはセッションの記録ごと
   再開し、ボードも同じ issue を更新し続けます。コピーしなければ、blocked のチケットは新しいセッションで始まります (チケットのメモは
   残ります)。ボードの issue はタイトルで見つけ直します。
5. playbook を実行します。そのあと work-vm で `journalctl --user -u claude-tix` を確かめ、新しい Claude Code の
   セッションから `/opt/claude-tix/tix/tix-op` を使います。claude-tickets のチェックアウトの `tix-op` は、古い依頼の
   ディレクトリに書くので使いません。
6. ラベル `interactive` を作るため、`tix.py setup` (上記) をもう一度実行します。
7. claude-tickets の `host/mirror-to-forgejo.sh` でホストのリポジトリをミラーしていたら、
   `claude_tickets_mirror_enabled` を有効にするときにそのタイマー (または cron) を止めます (1 つのリポジトリを 2 か所からミラーしない)。

ここまでの手順では、今の Forgejo を `claude_tickets_forgejo_mode: external` で使い続けます。これがいちばん簡単な方法です。
Forgejo を playbook で作って動かす (`host` か `server`) 場合:

- playbook は新しい空の Forgejo を作ります。古い Forgejo の issue、コメント、ラベルは取り込みません。先に古い
  Forgejo の開いているチケットを片付けるか、残すものを手で新しい Forgejo に移し、ミラーを新しい URL に向けます。
  ボットのトークンは playbook が作るので、`claude_tickets_bot_token_file` は設定しません (手順 1 のトークンの
  コピーは `external` のときだけ)。
- `forgejo dump` でデータを新しい Forgejo に移すことは、playbook では扱いません。dump には管理者とボットも
  入っていて、playbook が `<state dir>/forgejo` と work-vm に持っているパスワードやトークンと合わなくなります。
- 古い Forgejo からミラーや clone をしていたホスト以外のマシンは、新しい URL に変えます。`host` の Forgejo には、ホストと
  work-vm からしか届きません。`server` では `claude_tickets_forgejo_url` を使います。
- 手順 4 の状態のコピーは古い Forgejo の issue 番号を指すので、新しい Forgejo に移るときは省き、状態なしで
  始めます。

移行のあとは claude-tickets のリポジトリは要りません。ランナー、`tix-op`、ミラーのスクリプトはこの playbook
(ロール `claude_tickets` と `claude_tickets_mirror`) に入り、claude-tickets は今後更新されません。

---

仕様 (playbook を直すとき向け): [../spec/tickets.ja.md](../spec/tickets.ja.md)
