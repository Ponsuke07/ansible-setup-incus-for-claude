# チュートリアル: Forgejo のチケットで作業を頼む

チケットは任意の機能で、既定では無効です。先に [tutorial.ja.md](tutorial.ja.md) を読んでください。この
チュートリアルは、環境が動いていることを前提にし、同じ書き方（**Claude への指示**、**Claude がすること**、
**ユーザーがすること**）を使います。

[English](tutorial-tickets.md)

作業を Claude Code に毎回打ち込む代わりに、Forgejo の issue（チケット）に書いて頼むこともできます。
`status/ready` にしたチケットごとに、work-vm のランナーが Claude Code のセッションを始め、セッションは
チケットに報告します。レビューとマージは、対話セッションの作業と同じくホストで行います。このチュートリアルでは、
いちばん簡単なモードとして、環境の Incus コンテナに Forgejo を作る方法（`claude_tickets_forgejo_mode: host`）で
始めます。ほかのモードと変数の一覧は [tickets.ja.md](../reference/tickets.ja.md) にあります。

Ubuntu 26.04 のホストでも手順は同じです。

## 1. Forgejo を作る

**ユーザーがすること**: <https://codeberg.org/forgejo/forgejo/releases> から Forgejo の版を選び、その版と
`forgejo-<版>-linux-amd64` の sha256（隣の `.sha256` ファイル）を控えます。`group_vars/all.yml` に

```yaml
claude_tickets_forgejo_mode: host
claude_tickets_forgejo_version: "12.0.0"
claude_tickets_forgejo_sha256: "<sha256>"
claude_tickets_projects:
  - name: myproject                # Forgejo のリポジトリ
    path: /workspace/myproject     # work-vm の git リポジトリ
    base: main                     # チケットのブランチの起点
claude_tickets_commit_author: "Your Name <you@example.com>"

# ミラー: ホストのリポジトリを、あなたの Forgejo アカウントで Forgejo へ push する（2 章）
claude_tickets_mirror_enabled: true
claude_tickets_mirror_url: "http://127.0.0.1:3000"
claude_tickets_mirror_forgejo_user: "yourname"
```

と書き、playbook を実行します。

```bash
ansible-playbook -i inventory.yml site.yml -K
```

playbook がホストでバイナリをダウンロードし、コンテナ `forgejo`、管理者、organization `claude`、ラベル、ボット `claude-bot` と
そのトークンを作り、work-vm にランナーを入れます。ミラーのタイマーは、トークンがまだないので止まったままです
（playbook がそう表示します）。

## 2. 自分のアカウントとミラー

**ユーザーがすること**（ホストで）:

1. <http://127.0.0.1:3000> を開き、`forgejo-admin` でログインします。パスワードは
   `sudo cat /var/lib/claude-incus-sandbox/claude-sandbox/forgejo/admin-password` です。
2. 自分のアカウント `yourname` を作り（サイト管理、ユーザーアカウント）、ログアウトして、自分のアカウントでログインし直します。
3. `group_vars/all.yml` に `claude_tickets_forgejo_owners: ["yourname"]` を足します。playbook があなたを
   organization `claude` のオーナーにします。
4. 自分のアカウントのトークンを「設定、アプリケーション」で作ります。権限はリポジトリと organization の読み書きです。
   トークンは playbook が示した場所に置きます:

   ```bash
   sudo install -m 0600 -o "$USER" /dev/stdin /var/lib/claude-incus-sandbox/claude-sandbox/forgejo-mirror/token
   # トークンを貼り付けて Ctrl-D
   ```

5. playbook をもう一度実行します。タイマーが 5 分以内に `myproject` を `claude/myproject` へ push します
   （リポジトリも作ります）。`journalctl -u claude-forgejo-mirror-claude-sandbox` で確かめられます。

## 3. 最初のチケット

**ユーザーがすること**: Forgejo で `claude/myproject` を開き、issue を作って、ラベル `status/ready` を付けます。
同僚に頼むように書きます: 目的、終わったことの確かめ方、変えてはいけないもの。issue のテンプレートの例は
[README](../../README.md#tickets-optional) にあります。

**Claude がすること**: 1 分以内に、ランナーがチケットを `status/in-progress` にし、worktree `/workspace/myproject-t1` に
ブランチ `t/1` を作ってセッションを始めます（サンドボックスの中で、auto モード）。セッションはそこでコミットし、
チケットにまとめを書いて `status/review` にします。答えが要るときは、チケットで質問して `status/blocked` にします。
コメントで答えて、もう一度 `status/ready` にすると、同じセッションが続きます。

**ユーザーがすること**: Claude のほかのブランチと同じく、ホストでレビューしてマージします:

```bash
cd <ホストのワークスペース>/myproject      # claude_incus_sandbox_project_src/myproject
git log --oneline main..t/1
git diff main...t/1
git merge t/1
```

そのあとチケットを close します。close されて `t/1` が `main` にマージ済みなら、ランナーが worktree
`/workspace/myproject-t1` を消します。そうでなければ worktree を残し、チケットにそう書きます。

## 4. 対話セッションが要るチケット

チケットのセッションは `/build`、Incus、`ssh testctl` / test-vm、実機を使えません。誰も見ていないので、
その権限は与えません。それが要るセッションは、ラベル `interactive` と `status/blocked` を付け、残りの作業を
書きます。無人で動かしたくないチケットに、自分で `interactive` を付けることもできます。

**Claude への指示**（対話セッションで）:

> myproject のチケット 1 を引き継いで。

**Claude がすること**: `tix-op` でチケットを読み、ブランチ `t/1` で作業し、チケットにコメントして状態を変えます。
チケットを作るときは `status/proposed` にします。`status/ready` にするのはユーザーだけです。

<details>
<summary>Claude が実行するコマンド</summary>

```bash
/opt/claude-tix/tix/tix-op read myproject 1
/opt/claude-tix/tix/tix-op status myproject 1 in-progress
cd /workspace/myproject-t1 && git log --oneline main..t/1
# ... 作業 ...
/opt/claude-tix/tix/tix-op comment myproject 1 < summary.md
/opt/claude-tix/tix/tix-op status myproject 1 review
```

</details>

- `claude_tickets_board_repo` を設定すると、ボードの issue に、開いているチケットが状態ごとに並びます。
- ランナーのログ（work-vm で）: `journalctl --user -u claude-tix`
