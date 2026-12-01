"""Source observation accumulation and conservative evidence grading."""

from __future__ import annotations

from app.discovery.models import AccessStatus, EvidenceGrade, SourceObservation


def grade_observation(observation: SourceObservation) -> EvidenceGrade:
    if observation.access_status in {AccessStatus.RESTRICTED, AccessStatus.CHALLENGE}:
        return EvidenceGrade.REJECTED
    if observation.access_status == AccessStatus.UNKNOWN:
        return EvidenceGrade.INSUFFICIENT
    if not observation.excerpt or not observation.excerpt.strip():
        return EvidenceGrade.INSUFFICIENT
    if observation.allowed_use not in {"permitted", "public_reference_only"}:
        return EvidenceGrade.INSUFFICIENT
    if not observation.locator:
        return EvidenceGrade.CANDIDATE
    return EvidenceGrade.SUPPORTED


def merge_observation(
    previous: SourceObservation | None, incoming: SourceObservation
) -> tuple[SourceObservation, ...]:
    """Append the new observation without erasing a prior usable version.

    Duplicate observations are retained only once by content hash, retrieval time,
    and route. Distinct versions and retrieval attempts remain distinguishable.
    """
    if previous is None:
        return (incoming.model_copy(update={"grade": grade_observation(incoming)}),)
    previous = previous.model_copy(update={"grade": grade_observation(previous)})
    incoming = incoming.model_copy(update={"grade": grade_observation(incoming)})
    key = (incoming.content_sha256, incoming.retrieved_at, incoming.retrieval_route)
    previous_key = (previous.content_sha256, previous.retrieved_at, previous.retrieval_route)
    if key == previous_key:
        return (previous,)
    return (previous, incoming)


def is_challenge_page(*, status_code: int, headers: dict[str, str], body: str) -> bool:
    """Identify common access walls; this is a rejection guard, not a bypass."""
    lowered = body.casefold()
    header_text = " ".join(f"{key}:{value}" for key, value in headers.items()).casefold()
    markers = (
        "captcha",
        "verify you are human",
        "checking your browser",
        "access denied",
        "cloudflare ray id",
        "bot detection",
    )
    return status_code in {401, 403, 407, 429} or any(
        marker in lowered or marker in header_text for marker in markers
    )
