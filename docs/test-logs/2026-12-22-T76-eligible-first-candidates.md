# T76 候補プールで編集ゲートの資格ありを先に詰める

## 背景
2026-12-22 本番は 40 件の候補から 1 本しか選ばれず 87 秒の回になった。
要約の厚い Tier3 (掘金・indienova) が事前スコア上位 40 件を埋め、裏付けがないため
select の編集ゲートで全滅。ゲートを通る Tier2 (qbitai 13 件) は 46〜64 位で枠外だった
(薄い要約の Tier2 は 20−15=5 点で、厚い要約の Tier3 の 10 点を下回る)。

## 判断
Claude Fable 5.2 に相談し C 案を採用: `extract_candidates` で上限に切る前に編集ゲートの
資格 (Tier1/2、または独立ソース 2 以上) を判定し、資格ありを先、余った枠を資格なしで埋める。
`CANDIDATE_LIMIT`・`TIER_BONUS`・薄い要約の減点・ゲート条件は変えない。ADR 不要。

## 変更
1. `edit/gate.py` 新設: ゲート判定と hash ごとの独立ソース数を 1 か所に → verify: judge / select / prescore が同じ関数を使う
2. `prescore.extract_candidates`: 資格あり群 → 資格なし群。各群内は prescore 降順 → fetched_at 降順
3. `tests/test_prescore.py`: 12/22 の再現、裏付け 2 の Tier3、同一ソース重複は裏付けにならない、資格ありが上限超えなら資格なしは入らない、群内の順序

## 検証
- `uv run pytest`: 917 passed, 2 skipped
- `uv run ruff check .`: All checks passed
- `uv run mypy src tests`: 99 files, no issues
- 12/22 本番 DB のコピーで now=2026-12-21T21:30Z: 候補 40 件中 資格あり 0 → 13 (qbitai 13 件すべて)
