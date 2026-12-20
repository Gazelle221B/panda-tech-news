# T74 — 残っていた ruff と mypy のエラーを解消

- 日付: 2026-12-21
- ブランチ: `agent/T74-green-gates`
- 実装: Claude Code

## 変更

- `edit/prescore.py`: `timezone.utc` を `UTC` に置き換えた (UP017)。
- `main.py`: `try` / `except` / `pass` を `contextlib.suppress` に置き換えた (SIM105)。
- `tests/test_prescore.py`: ORM の列の型になっていた `item_id` を `int` に変換した (mypy 7 件)。

動作は変えていない。T73 (v4 検証コードの削除) で消える `tests/test_shadow_v4_run.py` の mypy 4 件と合わせて、`ruff check .` と `mypy src tests` がエラー 0 になる。
