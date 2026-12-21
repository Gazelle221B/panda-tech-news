# T75 — RSSHub を Linux 機で動かす

- 日付: 2026-12-21
- ブランチ: `agent/T75-rsshub-on-linux`
- 実装: Claude Code
- 設計判断: [ADR-0011](../adr/ADR-0011-rsshub-on-linux.md)

## 変更

- `docker-compose.yml`: ループバック (`127.0.0.1:1200`) だけで待ち受ける。
- `.env.example`: 本番は Linux 機の RSSHub を使うことを注記した。

## Linux 機への設置

```bash
mkdir -p ~/panda-rsshub && cd ~/panda-rsshub   # docker-compose.yml を置く
docker compose up -d rsshub
tailscale serve --bg --http=8452 http://127.0.0.1:1200
```

Windows 機の `.env` の `RSSHUB_BASE_URL` を、Linux 機の 8452 番に変えた。

## 確認 (2026-12-21)

| 確認 | 結果 |
|---|---|
| Linux 機の上で 3 ルートを取得 | 掘金 AI 20 件、掘金 週間 20 件、IndieNova 12 件 |
| 待ち受け | `127.0.0.1:1200` のみ。コンテナは healthy |
| Windows 機から `fetch_one` で 3 ソースを取得 (本番 DB には書かない) | 3 ソースとも成功。20 / 20 / 12 件、93〜281 ms |

12/22 06:30 の本番で、収集が 9/10 になることを確かめる (36kr は配信元の XML が壊れている別件)。

## 本番の結果 (2026-12-22 06:30)

| 確認 | 結果 |
|---|---|
| 収集 | 9/10 ソース成功 (36kr のみ失敗、別件)。新規 61 件 |
| 配信 | 完走 3 分 58 秒。YouTube 限定公開まで到達 |
| 番組 | 採用 1 本・87 秒 |

収集は直った。一方で、RSSHub の 3 ソース (Tier3) が戻ったことで候補 40 件が裏付けのない
Tier3 で埋まり、採用が 1 本に減った。これは T76 (#122) で直し、裏付けの数え方は #123 で
オーナーの判断を待つ。
