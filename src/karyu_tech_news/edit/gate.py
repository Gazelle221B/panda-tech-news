"""編集ゲート (editorial-policy §4) の判定と、その入力となる裏付け数の集計.

T76: 候補抽出 (prescore.extract_candidates) と最終選定 (select.select_topics) が
同じ条件を使うよう 1 か所にまとめる。judge.py は prescore.py を import するため、
両者から参照できるよう依存のない独立モジュールに置く。
"""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from karyu_tech_news.store.schema import Item


def passes_editorial_gate(tier: int, corroboration_count: int) -> bool:
    """Tier1/2 は単独採用可。Tier3/4 は独立 2 ソース必須 (editorial-policy §4)."""
    return tier <= 2 or corroboration_count >= 2


def corroboration_counts_by_hash(session: Session, hashes: Iterable[str]) -> dict[str, int]:
    """canonical_url_hash ごとに、その記事を載せた独立ソース数を返す.

    空 hash は照合できないので結果に含めない (呼び出し側で 1 扱いにする)。
    """
    wanted = {h for h in hashes if h}
    if not wanted:
        return {}
    rows = session.execute(
        select(Item.canonical_url_hash, func.count(func.distinct(Item.source_id)))
        .where(Item.canonical_url_hash.in_(wanted))
        .group_by(Item.canonical_url_hash)
    ).all()
    return {str(h): int(n) for h, n in rows}


def corroboration_of(counts_by_hash: dict[str, int], canonical_url_hash: str) -> int:
    """1 件分の裏付け数。空 hash や未集計は自分自身のみの 1."""
    if not canonical_url_hash:
        return 1
    return counts_by_hash.get(canonical_url_hash, 1)
