# チケット: Forgejo の issue で作業を頼む (任意)

[English](tickets.md)

ロール `claude_tickets` を使うと、Forgejo の issue (チケット) で Claude Code に作業を頼めます。
work-vm のランナー (tix) が issue を見て、`status/ready` にしたチケットごとに Claude Code の
セッションを始めます。セッションはプロジェクトの隣の worktree (`/workspace/<project>-t<n>`) の
ブランチ `t/<n>` で作業し、チケットに報告します。レビューとマージは、対話セッションの作業と同じく
ホストで行います。

設計と理由は [tickets-design.ja.md](tickets-design.ja.md) にあります。このページは設定の手順です。

今のロールは `claude_tickets_forgejo_mode: external` だけに対応します (動いている Forgejo を使う)。
Forgejo をホストやサーバーに作る機能は後から入ります。

## playbook が入れるもの

work-vm に (`clean-baseline` スナップショットより前なので、ベースラインに戻しても残ります):

| もの | 場所 |
| --- | --- |
| ランナー (`tix.py`、`tix-op`、`tix-note`)。root の所有、読み取り専用 | `/opt/claude-tix/tix/` |
| 変数から生成した設定 | `/etc/claude-tix/config.toml` |
| ボットのトークン (dev、`0600`) | `/etc/claude-tix/bot-token` |
| dev のユーザーサービス (dev のログインで起動。linger はなし) | `/etc/systemd/user/claude-tix.service` |
| 状態 (セッション ID、pid、ボードの issue) | `/build/claude-tix/state` (ビルド用データディスクがなければ `~dev/.local/state/claude-tix`) |
| `tix-op` の依頼 | `/run/user/<dev の uid>/claude-tix/ops` |

Claude Code とプロキシの設定に:

- managed settings: トークンの読み取りとランナーの変更を禁止し、`tix-op` の依頼ディレクトリへの
  書き込みを許可します。
- managed CLAUDE.md: 「Tickets on Forgejo」の節 (`tix-op` と `tix-note` の使い方、Forgejo と話すのは
  ランナーだけであること、ボット以外のアカウントの issue はユーザーの指示であること)。
- tinyproxy の許可リスト: `claude_tickets_forgejo_url` のホスト。443 以外のポートの `https` なら、
  そのポートを CONNECT のポートに足します。

`claude_tickets_forgejo_mode: none` (既定) ではどれも入りません。以前に playbook が入れたランナーは
止めて削除します (状態のディレクトリは残します)。

## Forgejo の準備 (最初に一度)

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
   実行します。それまでもランナーは動き、ラベルがないことを警告します。

## 変数

`group_vars/all.yml` (またはその環境の `envs/` のファイル) に書きます。既定値と説明は
`roles/claude_tickets/defaults/main.yml` にあります。例と一覧は [英語版](tickets.md#variables) と同じです:

```yaml
claude_tickets_forgejo_mode: external
claude_tickets_forgejo_url: "http://forgejo.lan:3000"
claude_tickets_bot_token_file: "/home/me/.config/claude-tix/bot-token"   # ホスト上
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

URL には、ホストの tinyproxy を通ってつながる必要があります。playbook はそのホストを許可しますが、
ホスト自身がそこにつなげることも確かめてください (LAN のアドレスならファイアウォールも)。

## 使い方

- Forgejo にチケットを書いて `status/ready` にします。ランナーは `claude_tickets_poll_seconds` 以内に
  セッションを始めます。セッションはチケットに返事を書き、`status/review` (完了)、`status/blocked`
  (質問。コメントで答えて、もう一度 `status/ready` にします)、`status/failed` のどれかにします。
- ラベル `interactive` のチケットはランナーが始めません。チケットのセッションはサンドボックスの中で
  auto モードで動くので、`/build`、Incus、`ssh testctl` / test-vm、実機を使えません。それが要ると
  分かったセッションは、`interactive` と `status/blocked` を付け、残りの作業を書きます。こうした
  チケットは対話セッションで引き継ぎます (「my-project の 12 を引き継いで」)。Claude は
  `/opt/claude-tix/tix/tix-op` で読み、コメントし、状態を変えます。
- ランナーのログ (work-vm で): `journalctl --user -u claude-tix`
- 変数を変えたら playbook を実行します。dev がログインしていればランナーを再起動します。再起動しても
  動いているセッションは止まらず、ランナーが拾い直します。

## claude-tickets からの移行

claude-tickets のチェックアウトからランナーを動かしていた場合 (`vm/install-runner.sh`、ユーザーユニット
`tix-runner.service`):

1. その `config.toml` から変数を設定します (`[projects.*]` は `claude_tickets_projects`、`git_author` は
   `claude_tickets_commit_author`、`token_file` は `claude_tickets_bot_token_file`。トークンはホストに
   コピーします)。
2. work-vm で、セッションが動いていないこと (`journalctl --user -u tix-runner` の `start` と `end` の数が
   同じ) を確かめてから、`systemctl --user disable --now tix-runner.service` を実行し、
   `~/.config/systemd/user/tix-runner.service` を削除します。このファイルがある間は、二つのランナーが
   同じチケットを二重に始めないよう、playbook が止まります。
3. 古いランナーのためにテンプレートへ手で足したもの (CLAUDE.md のチケットの節、トークンの deny、
   `claude_incus_sandbox_allowed_domains` の Forgejo のホスト) を外します。今はロールが足します。
4. playbook を実行します。古いランナーの状態は移しません。blocked のチケットは、ready にすると新しい
   セッションで始まります (チケットのメモは残り、セッションの記録は引き継がれません)。
5. ラベル `interactive` を作るため、`tix.py setup` (上記) をもう一度実行します。
