# 引き継ぎ書 (HANDOFF) — 2026-12-21 更新

> **これは時点スナップショットである** (いずれ陳腐化する)。恒久的な運用手順は [ORCHESTRATION_RUNBOOK.md](./ORCHESTRATION_RUNBOOK.md)、真の進捗記憶は [PROJECT_STATE.md](./PROJECT_STATE.md)。
> 用途: オーケストレーター交代時に「今どこで・次に何をすべきか」を 5 分で把握する。

## 1. 30 秒サマリー

**華流テック通信は、平日 06:30 に無人で配信している。** Windows 機のタスクスケジューラが `scripts/daily_pipeline.sh` を実行し、収集 → 台本 → 音声 → Discord → YouTube 限定公開まで進める。公開 (public) は人間の `approve` だけ。

2026-12-21 から外部の AI API を使わない。LLM と音声処理は Linux 機で動く。同日朝の初回本番は 8 分 26 秒で成功した。

## 2. どこで何が動いているか

| 処理 | 場所 | 詳細 |
|---|---|---|
| 進行・収集・投稿 | Windows 機 | タスク `karyu-daily-pipeline` (平日 06:30)。ログは `data/logs/daily_*.log` |
| 選定・執筆・ASR の曖昧判定 | Linux 機 | llama-swap の 3 モデル ([ADR-0009](./adr/ADR-0009-linux-local-llm-multi-model.md))。接続先は `.env` の `LINUX_LLM_BASE_URL` |
| 音声合成・文字起こし | Linux 機 (CPU) | systemd ユーザーサービス `panda-tts` (Irodori v5) / `panda-asr` (Cohere Transcribe 2.0) ([ADR-0010](./adr/ADR-0010-linux-cpu-tts-asr.md))。設置手順は `docs/test-logs/2026-12-21-T70-linux-audio.md` |
| RSSHub | Linux 機 (Docker) | `~/panda-rsshub` の `karyu-rsshub`。Windows 機は `.env` の `RSSHUB_BASE_URL` で指す ([ADR-0011](./adr/ADR-0011-rsshub-on-linux.md)) |
| 音声の予備 | Windows 機 | Irodori v3 と Whisper。音声サービスが応答しない日だけ使う |

Linux 機ごと止まった日は配信しない (オーナー決定)。Mac mini の旧 launchd ジョブは停止済み。

## 3. 作業中・次の作業

- [#103](https://github.com/Gazelle221B/panda-tech-news/issues/103) `main.py` の分割: 新しい構成で平日 3 回続けて完走してから、`produce` → `publish` の順に別 PR で行う。`tests/` は変えない。
- RSSHub: Windows 機の Docker Desktop が止まり、12 月は 3 ソースが毎回失敗していた。Linux 機へ移した (ADR-0011)。12/22 の本番で収集が 9/10 になるかを確かめる。

## 4. 引き継ぐ人/AI が最初にやること

1. [ORCHESTRATION_RUNBOOK.md](./ORCHESTRATION_RUNBOOK.md) §1 の起動シーケンスを実行する。
2. Windows 機の当日のログで、朝の配信が成功したかを確かめる。
3. `gh issue list` と `gh pr list` で残タスクを確かめる。
4. 実装とレビューは別会社のモデルに分ける。2026-12-21 のオーナー指示により、判断が必要なものは Claude Fable 5.2 に聞いて自律的に進めてよい。

## 5. 環境メモ

- `.env` の主なキー (名前のみ): `DISCORD_WEBHOOK_URL` / `LINUX_LLM_BASE_URL` / `IRODORI_V5_BASE_URL` / `LINUX_ASR_BASE_URL` / `RSSHUB_BASE_URL` / `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` / `YOUTUBE_REFRESH_TOKEN`。手動切替用のクラウドのキーも残っている。
- 接続先のホスト名と IP は公開リポジトリに書かない。
- Windows 機の日次ジョブは `PUBLISH_YOUTUBE=1` を設定している (`scripts/daily_pipeline_task.cmd`)。
