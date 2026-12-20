# T69 独立コードレビュー記録

- チケット: T69 (デフォルト LLM ロールを Linux 機ローカル `llama-swap` へ移行)
- ブランチ: `agent/T69-linux-local-llm-impl`
- 実装: Codex (`gpt-6.3-astra`, `medium`) + オーケストレーター補完
- レビュアー: Claude Opus 5.5 (`xhigh`) — 実装者とは別会社・独立セッション
- 関連: [テストログ](../test-logs/2026-12-20-T69-linux-local-llm.md) / [ADR-0009](../adr/ADR-0009-linux-local-llm-single-model.md)

## R1 レビュー (`main...8f8565f`) — `CHANGES_REQUESTED`

- **CRITICAL**: なし
- **HIGH**:
  - **H1**: GPU busy・ホスト停止・`LINUX_LLM_BASE_URL` 未設定時に writer が全件 `LLMError` でも全テンプレ回が exit 0 で保存・配信される → `script/runner.py` で全件 `LLMError` 時は保存せず中断 (`main.py` exit 1)、`scripts/daily_pipeline.sh` で `draft` 失敗を通知し `produce` / `publish` をスキップ (`691483b`)。
- **MEDIUM**:
  - **M1**: `httpx.InvalidURL` が `LLMError` 化されず fail-open をすり抜ける → `resolve_base_url()` で `httpx.URL()` 検証・スキーム/ホスト検証・生値非表示・`from None` (`691483b`)。
  - **M2**: `timeout=240` が接続待ちにも適用され最悪待ち時間が延びる → `CONNECT_TIMEOUT_SECONDS = 10.0` で分離 (`691483b`)。
  - **M3**: Accepted の ADR-0005 (単一 LLM 不採用) との矛盾 → `ADR-0009` 新設、`ADR-0005` ステータス行更新、`INDEX.md` 更新 (`691483b`)。
  - **M4**: `docs/test-logs/` にチケットログがない → `2026-12-20-T69-linux-local-llm.md` を作成 (`60bf40e`)。
- **LOW / NIT**:
  - **L1**: busy 確認 fail-open ログを `WARNING` (例外クラス名のみ) へ変更 (`691483b`)。
  - **L2**: 未閉鎖 `<think>` を空応答 (`LLMError`) 扱いへ変更 (`691483b`)。
  - **L3**: HTTP 200 非 JSON 応答 (`ValueError`) を再試行・`LLMError` 化 (`691483b`)。
  - **L4**: 回帰テスト追加・`main.py` 既定値重複参照解消 (`691483b`)。
  - **N1 / N3 / N4**: CLI エラー案内・`openai-luna` コメント・`timeout_seconds` bool 拒否 (`691483b`)。

## R2 再レビュー (`main...60bf40e`) — `PASS_WITH_NOTES`

- R1 全 12 指摘 (`H1`, `M1`–`M4`, `L1`–`L4`, `N1`, `N3`, `N4`): **全件 PASS**。
- **CRITICAL / HIGH**: なし。
- 変異確認 24 件中 21 件をテストが検出、残る 3 件の隙間と小指摘を以下に記録。
- **AGENTS.md §3 / 公開リポジトリ秘匿 / ADR-0008 / 差分衛生**: 抵触なし。

## R2 指摘への最終対応 (PR 作成前)

- **R2-M1 (未検証モデルの初回推論が本番配信になる)**: Linux GPU 空き時間に `deepseek-v4.1-flash-abliterated` で editor / writer / asr_judge / 一時 DB での `karyu draft` (`--post` なし) の実推論スモークを実施し全件通過 (`llm=3`, `editor JSON 安定: yes`, 数字誤読 `mismatch` / 同音異字 `ok`)。
- **R2-L1 (再送時に busy 確認をしない)**: `_check_llama_swap_not_busy()` を `chat()` から `_post_with_retry()` のループ先頭 (`try` 外) へ移動し、再送前にも ComfyUI 稼働状態を確認するよう修正 + 回帰テスト追加。
- **NIT 対応**:
  - `test_invalid_override_is_redacted` に `ftp://host/v1` と `__cause__ is None` 検証を追加。
  - `/comfyui/queue` 非 dict JSON fail-open テストを追加。
  - `ADR-0009` に「決定者」行を追記。
- **別対応・据え置き (非ブロッカー)**:
  - **R2-L2** (応答ハング時の連続失敗打ち切り): 必要時に別 Issue で検討。
  - **R2-L3 / R2-L4** (既存 JSON 形状検証漏れ / 候補ゼロ時の再配信): T69 以前の既存挙動のためスコープ外。
  - `AGENTS.md` / `ORCHESTRATION_RUNBOOK.md` の記載更新: マージ後の docs PR で同期 (ADR-0008)。
