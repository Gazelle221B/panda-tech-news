# T69 独立コードレビュー記録

- チケット: T69 (デフォルト LLM ロールを Linux 機ローカル `llama-swap` へ移行)
- ブランチ: `agent/T69-linux-local-llm-impl`
- 実装: Codex (`gpt-6.3-astra`, `medium`) + オーケストレーター補完
- レビュアー: Claude Opus 5.5 (`xhigh`) — 実装者とは別会社・独立セッション
- 関連: [テストログ](../test-logs/2026-12-20-T69-linux-local-llm.md) / [ADR-0009](../adr/ADR-0009-linux-local-llm-multi-model.md)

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

## R3 再レビュー (`main...35022bd`, 3 モデル分離後) — `PASS_WITH_NOTES`

R1/R2 時点の単一モデル構成 (`linux-local`・ADR-0005 ステータス行変更・単一モデルスモーク) は 3 モデル分離 (`a6e110f` / `35022bd`) で置き換えられた (上記 R1/R2 節は当時の記録として保持)。

- **CRITICAL / HIGH**: なし。コード修正不要。
- **3 モデル整合性・旧参照・R2-L1・ADR-0005/0008/0009・秘匿・差分衛生**: 問題なし。
- **R3 指摘への対応**:
  - **L1 (レビュー記録のリンク切れ)**: 本ファイルの ADR-0009 リンクを `ADR-0009-linux-local-llm-multi-model.md` へ修正。
  - **L2 (ASR Judge 4/4 の位置づけ)**: テストログにプロンプト例示との重複・未見ケースの継続確認注記を追記し、`config/hal_persona.yaml` の表現を ADR-0009 と同じ「低さを優先」へ緩和。
  - **N1 (`from None` 検証の隙間)**: `tests/test_llm_client.py` の `InvalidURL` 2 ケースに `__suppress_context__ is True` 検証を追加。
  - **N2 (モデル切替時間の表記ずれ)**: `ADR-0009` の「毎回約 50 秒」を実測に合わせた「約 30〜55 秒」へ統一。
  - **M1 (writer が入力概要に未記載の企業名を補うリスク)**: 既存プロンプト由来だが writer モデルが変更されるため、PR #112 本文の既知リスクに明記し別チケットでのプロンプト制約追加を推奨。
  - **L3 (HTTP エラー例外文への URL/ホスト名混入)**: 公開ファイルへの漏れはないが、ローカルログや再生成プロンプトからの露出を防ぐため、別チケットで例外クラス名+ステータスコードのみへ短縮することを推奨。
