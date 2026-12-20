# T69 — デフォルト LLM ロールを Linux 機ローカル llama-swap へ移行 (3 モデル分離)

- 日付: 2026-12-20
- ブランチ: `agent/T69-linux-local-llm-impl`
- 実装: Codex (`gpt-6.3-astra`, `medium`) + オーケストレーター補完
- レビュー: Claude Opus 5.5 (`xhigh`) R1 (`CHANGES_REQUESTED`) → R2 (`PASS_WITH_NOTES`) → 3 モデル分離後に R3 実施予定 ([レビュー記録](../review-reports/2026-12-20-T69-linux-local-llm-review.md))
- 関連 ADR: [ADR-0009](../adr/ADR-0009-linux-local-llm-multi-model.md) (ADR-0005 の役割分離方針をローカル `llama-swap` 複数モデルへ適用)

## 概要

外部クラウド API (`openai-luna` / `deepseek`) を既定としていた 3 ロールを、Linux GPU 機 `llama-swap` (OpenAI 互換 API) 上の **役割ごとに異なる 3 つのローカルモデル** へ移行した。既存のクラウドプロファイル (`deepseek` / `mimo` / `openai-luna` / `mimo-openrouter`) と `local-ollama` は手動切替フォールバックとして残置する。

| ロール | プロファイル | モデル ID (`llama-swap`) | 主なパラメータ | 選定理由 |
|---|---|---|---|---|
| `editor` | `linux-qwen38` | `huihui-qwen38-flash-next` | `temperature: 0.2`, `timeout_seconds: 240`, `extra_body: { reasoning_effort: "none" }` | 中国語テック文脈・196k ctx・JSON 安定性・writer との系統分離 |
| `writer` | `linux-deepseek` | `deepseek-v4.1-flash-abliterated` | `temperature: 0.3`, `timeout_seconds: 240`, `extra_body: { reasoning_effort: "none" }` | 日本語台本生成・ルビ注釈品質 |
| `asr_judge` | `linux-qwen4` | `qwen4-35b-a3b-unbound` | `temperature: 0.0`, `timeout_seconds: 240` (サーバ思考オフ起動) | 低ハルシネーション率 (期待文と ASR 書き起こしの比較判定) |

公開リポジトリであるため、個人のホスト名・Tailscale IP は tracked ファイル・証跡・PR 本文へ一切記載しない。接続先は `.env` の `LINUX_LLM_BASE_URL` (例: `http://<linux-host>:8080/v1`) で管理する。

## 主な変更履歴

### 1. 初回実装 (`eb6922c`, `8f8565f`)
- `src/karyu_tech_news/llm/profile.py`: `LLMProfile` に optional フィールド `base_url_env`, `timeout_seconds`, `check_llama_swap_busy` を追加。
- `src/karyu_tech_news/llm/client.py`: `resolve_base_url()`, `_strip_think_tags()`, `_check_llama_swap_not_busy()`, `timeout_seconds` を実装。
- `.env.example`: `LINUX_LLM_BASE_URL=` を追記 (プレースホルダのみ)。
- `tests/test_llm_asr_judge.py`: Windows cp932 での失敗を防ぐため `read_text(encoding="utf-8")` を明示 (`8f8565f`)。

### 2. レビュー R1 / R2 指摘対応 (`691483b`, `60bf40e`, `104ebf2`)
- **H1**: writer 呼び出しが全件 `LLMError` の場合は空テンプレ回を保存せず中断 (`script/runner.py`, `main.py` exit 1)。`scripts/daily_pipeline.sh` は `draft` 失敗を通知し、前回台本の再配信を防ぐため `produce` / `publish` をスキップ。
- **M1 / L3**: `resolve_base_url()` で `httpx.URL()` 構文・スキーム・ホスト検証と生値非表示・`from None`。`_post_with_retry()` で HTTP 200 非 JSON 応答 (`ValueError`) も再試行・`LLMError` 化。
- **M2**: `CONNECT_TIMEOUT_SECONDS = 10.0` で接続待ちを分離。
- **L1 / L2 / N4**: busy 確認 fail-open ログを `WARNING` (例外クラス名のみ) に引き上げ、未閉鎖 `<think>` を空応答 (`LLMError`) 扱い、`timeout_seconds` の `bool` を拒否。
- **R2-L1**: `_check_llama_swap_not_busy()` を `_post_with_retry()` のループ先頭 (`try` 外) へ移動し、再送前にも ComfyUI 稼働状態を確認。
- **L4 / NIT**: URL 不正値 (`ftp://host/v1`, `__cause__ is None` 含む)、非 dict `/running`・`/comfyui/queue`、リトライ時 busy 再確認、writer 全件障害 / 部分障害、CLI `draft` exit 1、`daily_pipeline.sh` スキップ、`produce` 既定 `asr_judge_profile` の回帰テストを追加。

### 3. 3 モデル分離 (`a6e110f`)
- プロダクトオーナー指示 (「ロールごとに違うモデル使って　ローカルモデル複数あるから」) に基づき、`linux-local` を `linux-qwen38` / `linux-deepseek` / `linux-qwen4` の 3 プロファイルへ分割。
- `ab_test.A` を `{ editor: linux-qwen38, writer: linux-deepseek }`、`tts.asr_judge_profile` と `DEFAULT_ASR_JUDGE_PROFILE` を `linux-qwen4` へ更新。
- ADR-0005 のステータス行を `main` と同一へ復元し、`ADR-0009-linux-local-llm-single-model.md` を `ADR-0009-linux-local-llm-multi-model.md` に差し替え (`INDEX.md` 同期)。
- `src/` / `config/` / `tests/` に旧 `linux-local` 参照が残っていないことを確認。

## 品質ゲート (fresh 実行, `a6e110f`)

```text
$ uv run pytest -q -o addopts=""
1010 passed, 2 skipped in 8.22s (exit 0)

$ uv run ruff check src/karyu_tech_news/llm/ src/karyu_tech_news/script/runner.py \
    tests/test_llm_profile.py tests/test_llm_client.py tests/test_llm_asr_judge.py \
    tests/test_cli_1b.py tests/test_draft_runner.py tests/test_daily_pipeline.py \
    tests/test_produce_pipeline.py
All checks passed!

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
  `[DRY RUN] 候補 0 件 / variant A (editor=linux-qwen38, writer=linux-deepseek)`

### 2. ComfyUI 稼働中の busy ガード確認 (単一モデル版時点で実施)
- Linux 側で ComfyUI 動画生成ジョブ 1 件が稼働中だった際、`/v1/chat/completions` を直接呼ばず `LLMClient.chat("s", "u")` で抑止動作を確認:
  `BUSY_GUARD_OK elapsed=0.040s err=llama-swap GPU busy with 1 ComfyUI job(s); skipping request`
  呼び出し前後で実行中 ComfyUI ジョブが中断されず継続していることを確認 (ガード実装自体は 3 モデル分離前後で同一)。

### 3. 3 モデル実推論スモーク (切替含む, ComfyUI 非稼働時)
本番 DB (`data/state.db`)・Discord 投稿には触れず、一時 SQLite DB と直接呼び出しで全 3 ロール + VRAM モデル切替を確認。

- **Editor (`linux-qwen38` / `huihui-qwen38-flash-next`)**:
  `elapsed=54.44s` (別モデルからの切替ロード込み)、`judged=3/3` (`item=1 score=85 tone=constructive`, `item=2 score=70 tone=neutral`, `item=3 score=45 tone=constructive`)。
- **Writer (`linux-deepseek` / `deepseek-v4.1-flash-abliterated`)**:
  `elapsed=51.54s` (`qwen38` → `deepseek` の VRAM 切替込み)、`method=llm`、`attempts=1`、`chars=238`、`has_think=False`、`violations_first=[]` (`[[Hugging Face|ハギングフェイス]]` ルビ注釈も生成)。
- **ASR Judge (`linux-qwen4` / `qwen4-35b-a3b-unbound`)** — **4/4 全件一致**:
  - `('2027年。', '2017年')` → `mismatch` (`31.30s`, `deepseek` → `qwen4` の VRAM 切替込み)
  - `('実需を測る。', '実需を図る')` → `ok` (`0.59s`)
  - `('四半期決算。', '市販機決算')` → `ok` (`0.61s`)
  - `('半導体市況。', '半導体ガシモン')` → `mismatch` (`0.55s`)
  - ※ 上記 4 組は `ASR_JUDGE_SYSTEM_PROMPT` 内の例示と重複する (また `四半期決算→市販機決算` は本番では機械判定側で処理される) ため、本スモークが確認したのは疎通・JSON 安定性・基本判定まで。未見の数字/金額/社名ケースは日次運用で継続確認する。
- **End-to-End CLI `uv run karyu draft --db-path <tmp-db>` (`--post` なし, `qwen38` → `deepseek`)**:
  `cli_rc=0`、`elapsed=122.76s`
  `Draft #1 生成完了: 候補 3 → 採用 3 本 (生成方法: llm=3, dropped=0, editor JSON 安定: yes)`
  全 3 本が 1 回目で検証通過 (テンプレート落ち 0、`<think>` 混入 0)。

## 残課題・観察事項

- **Windows 本番機での `git pull` 後稼働確認**: PR マージ後に Windows 側で `git pull` し、次回平日 06:30 JST の実行ログで確認予定。
- **モデル切替所要時間**: 各工程間で約 30〜55 秒の VRAM 切替が発生するため、日次パイプライン全体で約 2〜3 分の切替時間が加わる (`timeout_seconds: 240` の範囲内)。
- **writer の固有名詞補完 (R3-M1, 2026-12-21 対応)**: 執筆プロンプトに「入力にない企業名などを足さない」制約を追加。企業名が伏せられた概要 3 種 × 4 回の実推論では、補完は修正前 0/12・修正後 0/12、検証違反も両方 0。スモークで見た補完は再現せず、効果量は示せていない (予防策)。自動検証は引き続き事実性を見ない。
- **有料クラウド API への自動フォールバック**: コスト判断を伴うため未実装 ([ADR-0009](../adr/ADR-0009-linux-local-llm-multi-model.md))。
