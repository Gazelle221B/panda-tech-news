# T77: produce コマンド本体を produce/runner.py へ切り出し

## 背景
Issue #103 PR1。`main.py` の `produce` Typer コマンド本体 (約 370 行) を純粋なリファクタとして
`src/karyu_tech_news/produce/runner.py` の `run_produce` へ移す。挙動・終了コード・出力・ログは不変。

## 制約
- `tests/` は変更しない。
- import は従来どおり関数内 (テストの patch 先 `karyu_tech_news.tts.engine.select_engine` 等を維持)。
- CLI のシグネチャ・オプション・docstring は不変。

## 手順と検証
1. `produce` 本体を `run_produce(ctx, db_path, ...)` へ移動し、`main.produce` は関数内 import の薄いラッパーにする
   → verify: `produce --help` 出力が main と diff 無し
2. 本体専用の定数 (MIN_LUFS_REQUIRED_DURATION_SEC / MAX_TTS_SILENCE_SEC / MAX_TRUE_PEAK_DBTP /
   MAX_MISSING_SENTENCES / MIN_TOTAL_FOR_TOLERANCE / MISSING_PREVIEW_MAX_CHARS) と `_sanitize_missing_preview` を runner へ移動。
   tests が `karyu_tech_news.main._sanitize_missing_preview` を import するため main から明示 re-export
   → verify: `uv run pytest -q` が緑、`mypy src tests` が緑
3. `ctx` はそのまま渡し、`settings = ctx.obj` も本体のまま維持 (本体の行を変えない)
   → verify: ruff / mypy クリーン

## 結果
- pytest: 917 passed, 2 skipped (main と同数)
- ruff check .: All checks passed
- mypy src tests: Success, no issues found in 101 source files
- `produce --help`: main と完全一致
