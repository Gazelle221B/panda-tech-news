# T69 — デフォルト LLM ロールを Linux 機ローカル llama-swap へ移行

- 日付: 2026-12-20
- ブランチ: `agent/T69-linux-local-llm-impl`
- 実装: Codex (`gpt-6.3-astra`, `medium`) + オーケストレーター補完
- レビュー: Claude Opus 5.5 (`xhigh`) R1 (`CHANGES_REQUESTED`) → R2 (`PASS_WITH_NOTES`) → 最終 polish + 実推論スモーク完了 ([レビュー記録](../review-reports/2026-12-20-T69-linux-local-llm-review.md))
- 関連 ADR: [ADR-0009](../adr/ADR-0009-linux-local-llm-single-model.md) ([ADR-0005](../adr/ADR-0005-llm-roles-ab-test.md) を一部上書き)

## 概要

外部クラウド API (`openai-luna` / `deepseek`) を既定としていた `editor` / `writer` / `asr_judge` の全 3 ロールを、Linux GPU 機 `llama-swap` (OpenAI 互換 API) の単一モデル (`deepseek-v4.1-flash-abliterated`) へ統一した。既存のクラウドプロファイル (`deepseek` / `mimo` / `openai-luna` / `mimo-openrouter`) と `local-ollama` は手動切替フォールバックとして残置する。

公開リポジトリであるため、個人のホスト名・Tailscale IP は tracked ファイル・証跡・PR 本文へ一切記載しない。接続先は `.env` の `LINUX_LLM_BASE_URL` (例: `http://<linux-host>:8080/v1`) で管理する。

## 主な変更

### 初回実装 (`eb6922c`, `8f8565f`)
- `src/karyu_tech_news/llm/profile.py`: `LLMProfile` に optional フィールド `base_url_env`, `timeout_seconds`, `check_llama_swap_busy` を追加。
- `src/karyu_tech_news/llm/client.py`:
  - `resolve_base_url()`: `base_url_env` の実行時解決と `http(s)://` 検証 (生値をエラー文に出さない)。
  - `_strip_think_tags()`: `</think>` 以降のみを本文として残す (思考のみで空になった場合は `reasoning_content` へ落とさず `LLMError`)。
  - `_check_llama_swap_not_busy()`: `comfyui_auto` 稼働中かつ `queue_running`/`queue_pending` にジョブがある場合はモデル切替を避けて POST 前に `LLMError` を送出 (確認失敗時は fail-open)。
  - `timeout_seconds`: プロファイル単位の読み取りタイムアウト上書き。
- `config/llm_profiles.yaml`: `linux-local` プロファイル追加、`ab_test.A` の `editor`/`writer` を `linux-local` へ変更。
- `config/hal_persona.yaml`, `src/karyu_tech_news/llm/asr_judge.py`, `src/karyu_tech_news/main.py`: `asr_judge_profile` 既定値を `linux-local` へ統一。
- `.env.example`: `LINUX_LLM_BASE_URL=` を追記 (プレースホルダのみ)。
- `tests/test_llm_asr_judge.py`: Windows cp932 での失敗を防ぐため `read_text(encoding="utf-8")` を明示 (`8f8565f`)。

### レビュー R1 指摘対応 (`691483b`)
- **H1**: writer 呼び出しが全件 `LLMError` になった場合は空テンプレ回を保存せず中断 (`script/runner.py`, `main.py` exit 1)。部分障害・検証違反のテンプレ補完は維持。`scripts/daily_pipeline.sh` は `draft` 失敗を通知し、前回台本の再配信を防ぐため `produce` / `publish` をスキップ。
- **M1**: `resolve_base_url()` で `httpx.URL()` 構文検証と `scheme` / `host` 検証を追加し、`httpx.InvalidURL` 等を秘密値非表示の `LLMError` (`from None`) へ変換。
- **M2**: `CONNECT_TIMEOUT_SECONDS = 10.0` を導入し、`httpx.Timeout(read_timeout, connect=min(10.0, read_timeout))` で接続待ち時間を上限 10 秒に分離。
- **M3**: `ADR-0009` 新設、`ADR-0005` ステータス行更新、`docs/adr/INDEX.md` 更新。
- **L1**: `_check_llama_swap_not_busy()` の fail-open 失敗ログを `WARNING` (例外クラス名のみ出力) へ引き上げ。
- **L2**: 未閉鎖の `<think>` で始まる応答を空応答扱い (`LLMError`) に変更。
- **L3**: `_post_with_retry()` で `ValueError` (HTTP 200 非 JSON 応答) を捕捉・再試行後に `LLMError` 化。
- **L4**: URL 不正値、短い `timeout_seconds` での connect clamp、非 JSON 200、未閉鎖 `<think>`、`/v1` なし root 計算、`/running` 非 dict json、`/comfyui/queue` 500 + WARNING ログ、writer 全件障害 / 部分障害、CLI `draft` exit 1、`daily_pipeline.sh` の `draft` 失敗時スキップ、`produce` の `asr_judge_profile` 既定値配線の回帰テストを追加 (`main.py` の既定値重複参照も解消)。
- **N1 / N3 / N4**: CLI の設定エラー案内に `LINUX_LLM_BASE_URL` を追記、`openai-luna` コメントを旧第一候補・手動切替用へ更新、`timeout_seconds` の `bool` 値を拒否。

### レビュー R2 指摘対応 (最終 polish)
- **R2-L1**: `_check_llama_swap_not_busy()` の呼び出しを `chat()` から `_post_with_retry()` のリトライループ先頭 (`try` の外) へ移動し、再送前にも ComfyUI 稼働状態を再確認するよう修正。
- **NIT**: `test_invalid_override_is_redacted` に `ftp://host/v1` と `__cause__ is None` 検証を追加、`/comfyui/queue` 非 dict fail-open テストを追加、リトライ時の busy ガード再確認テストを追加、`ADR-0009` に「決定者」行を追記。
- **R2-M1**: 下記「実機推論スモーク」を完了して解消。

## 品質ゲート (fresh 実行, 最終 polish 後)

```text
$ uv run pytest -q -o addopts=""
1010 passed, 2 skipped in 7.91s (exit 0)

$ uv run ruff check src/karyu_tech_news/llm/ src/karyu_tech_news/script/runner.py \
    tests/test_llm_profile.py tests/test_llm_client.py tests/test_llm_asr_judge.py \
    tests/test_cli_1b.py tests/test_draft_runner.py tests/test_daily_pipeline.py \
    tests/test_produce_pipeline.py
All checks passed!

$ uv run ruff check src/karyu_tech_news/main.py
SIM105 line 47 (既存エラーのみ、T69 由来の新規エラーなし)

$ uv run mypy src/karyu_tech_news/llm/ src/karyu_tech_news/script/runner.py \
    src/karyu_tech_news/main.py tests/test_llm_profile.py tests/test_llm_client.py \
    tests/test_llm_asr_judge.py tests/test_cli_1b.py tests/test_draft_runner.py \
    tests/test_daily_pipeline.py tests/test_produce_pipeline.py
Success: no issues found in 13 source files

$ bash -n scripts/daily_pipeline.sh && shellcheck scripts/daily_pipeline.sh
(exit 0, 出力なし)

$ git diff --check main...HEAD
(exit 0, 出力なし)
```

補足: リポジトリ全体の Ruff (2 件: `src/karyu_tech_news/edit/prescore.py:129` UP017、`src/karyu_tech_news/main.py:47` SIM105) および全体 mypy (11 件: `tests/test_prescore.py`、`tests/test_shadow_v4_run.py`) のエラーはいずれも `main` 既存の未関係箇所であり、T69 による新規エラーは 0 件。

## 実環境確認

### 1. `.env` 設定 & CLI dry-run
- Mac mini・Windows 本番機の git 管理外 `.env` に `LINUX_LLM_BASE_URL` を追記済み (値はリポジトリ非記録)。
- `uv run karyu draft --dry-run`:
  `[DRY RUN] 候補 0 件 / variant A (editor=linux-local, writer=linux-local)`

### 2. ComfyUI 稼働中の busy ガード確認
- Linux 側で ComfyUI 動画生成ジョブ 1 件が稼働中だった際、`/v1/chat/completions` の直接呼び出しは行わず、`LLMClient(linux-local).chat("s", "u")` で抑止動作のみ検証:
  `BUSY_GUARD_OK elapsed=0.040s err=llama-swap GPU busy with 1 ComfyUI job(s); skipping request (profile=linux-local)`
  呼び出し前後で実行中 ComfyUI ジョブが中断されず継続していることを確認。

### 3. 実推論スモーク (`deepseek-v4.1-flash-abliterated`, ComfyUI 空き時間, R2-M1 解消)
本番 DB (`data/state.db`)・Discord 投稿には触れず、一時 SQLite DB と直接呼び出しで全 3 ロール + CLI `draft` を確認。実行中は別クライアントとのモデル入替が何度か挟まったが、`timeout_seconds: 240` の範囲内で全件正常完了 (推論自体は 15s / ~40.5 tok/s)。

- **Editor (`judge_topics`, 3 候補)**: `elapsed=56.73s` (モデルロード込み)、`judged=3/3` (`item=1 score=88 tone=constructive`, `item=2 score=72 tone=neutral`, `item=3 score=64 tone=constructive`)。
- **Writer (`generate_with_fallback`, 1 トピック)**: `elapsed=91.41s` (モデル再ロード込み)、`method=llm`、`attempts=1`、`chars=266`、`has_think=False`、`violations_first=[]` (`[[Hugging Face|ハギングフェイス]]` ルビ注釈も生成)。
- **ASR Judge (`build_llm_asr_judge("linux-local")`)**:
  - 数字誤読 `("2027年。", "2017年")` → `mismatch` (`91.29s`, モデル再ロード込み)
  - 同音異字 `("実需を測る。", "実需を図る")` → `ok` (`64.94s`, モデル再ロード込み)
- **End-to-End CLI `uv run karyu draft --db-path <tmp-db>` (`--post` なし)**:
  `cli_rc=0`、`elapsed=92.57s`
  `Draft #1 生成完了: 候補 3 → 採用 3 本 (生成方法: llm=3, dropped=0, editor JSON 安定: yes)`
  全 3 本が 1 回目で検証通過 (テンプレート落ち 0、`<think>` 混入 0)。

## 残課題・未検証項目

- **Windows 本番機での `git pull` 後稼働確認**: PR マージ後に Windows 側で `git pull` し、次回平日 06:30 JST の実行ログで確認予定。
- **Linux GPU 共有時のモデル入替コスト**: 平日 06:30 頃に別クライアントが別モデルや ComfyUI を使っている場合、ロード待ち (~50-90s) または ComfyUI busy ガードによる `draft` スキップが起きる。
- **有料クラウド API への自動フォールバック**: コスト判断を伴うため未実装 ([ADR-0009](../adr/ADR-0009-linux-local-llm-single-model.md))。
