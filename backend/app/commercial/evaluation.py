"""Small blind-review metric; incomplete labels never count as acceptance."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.commercial.qualification import Strict


class DomainReview(Strict):
    result_id: str
    verdict: Literal["relevant", "irrelevant", "unresolved"]
    reviewer_id: str = Field(min_length=1)
    reviewed_at: datetime


def top20_quality(
    ranked_ids: tuple[str, ...],
    reviews: tuple[DomainReview, ...],
    evidence_linked_ids: frozenset[str],
) -> dict:
    top = ranked_ids[:20]
    if len(set(top)) != len(top):
        raise ValueError("duplicate ranked result IDs")
    by_id = {r.result_id: r for r in reviews}
    if len(by_id) != len(reviews):
        raise ValueError("duplicate review IDs")
    relevant = sum(
        i in by_id and by_id[i].verdict == "relevant" and i in evidence_linked_ids for i in top
    )
    complete = len(top) == 20 and all(i in by_id and by_id[i].verdict != "unresolved" for i in top)
    return {
        "reviewed": sum(i in by_id for i in top),
        "returned": len(top),
        "accepted_relevant": relevant,
        "precision_at_20": relevant / 20,
        "complete": complete,
        "gate_passed": complete and relevant >= 16 and set(top) <= evidence_linked_ids,
    }
