"""Shared distinct-work validation used at research and persistence boundaries."""

from __future__ import annotations

import re

from app.knowledge_graph.publication_evidence import doi_url_identifies_work

LEGACY_POLICY = "fresh-direct-material-claim-v1"
CURRENT_POLICY = "fresh-direct-distinct-work-material-claim-v2"
MATERIAL_CLAIM_KINDS = frozenset(
    {
        "research_identity",
        "publication_affiliation",
        "current_affiliation",
        "performed_method",
    }
)


def _normalized_identity_text(value: str) -> str:
    return " ".join(value.replace("\u00ad", "").split())


def _normalized_title(value: str) -> str:
    return re.sub(r"[\u2010-\u2015\u2212]", "-", _normalized_identity_text(value)).casefold()


def _mentions(text: str, name: str) -> bool:
    phrase = re.escape(_normalized_identity_text(name).lower())
    normalized_text = _normalized_identity_text(text).lower()
    return bool(
        re.search(
            rf"(?<!\w)[0-9¹²³⁴⁵⁶⁷⁸⁹⁰]*{phrase}[0-9¹²³⁴⁵⁶⁷⁸⁹⁰]*(?!\w)",
            normalized_text,
        )
    )


def _asserts_authorship(statement: str) -> bool:
    normalized = _normalized_identity_text(statement).casefold()
    if re.search(
        r"\b(?:not|never|no|cannot|doesn't|does not|didn't|did not|unknown|unverified)\b",
        normalized,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:listed|named|identified)\s+as\s+(?:an?\s+)?author\b|"
            r"\b(?:named|listed)\s+authors?\s+of\b|"
            r"\b(?:is|was|are|were)\s+(?:an?\s+)?author\s+of\b|"
            r"\bco-?authored\b|\bauthored\b",
            normalized,
        )
    )


def duplicate_publication_source(lead: dict, claim: dict, source: dict, sources: dict) -> bool:
    """Reject duplicate work as independent support for publication-bound claims."""
    publication_claim = claim.get("kind") in {"publication_affiliation", "performed_method"} or (
        claim.get("kind") == "research_identity" and _asserts_authorship(claim.get("statement", ""))
    )
    current_affiliation_claim = claim.get("kind") == "current_affiliation"
    if not publication_claim and not current_affiliation_claim:
        return False

    identity_claims = [
        item
        for item in lead.get("claims", [])
        if item.get("kind") == "research_identity" and item.get("publication") is not None
    ]
    if not identity_claims:
        return False

    for identity_claim in identity_claims:
        original = sources.get(identity_claim.get("citation", {}).get("source_id", ""))
        if original is None:
            continue
        for digest_field in ("retained_sha256", "original_sha256"):
            digest = source.get(digest_field)
            if digest and digest == original.get(digest_field):
                return True

    publications = (
        [claim.get("publication")]
        if claim.get("publication") is not None
        else [item.get("publication") for item in identity_claims]
    )
    normalized_source = _normalized_identity_text(source.get("text", ""))
    normalized_source_folded = normalized_source.casefold()
    normalized_title_source = _normalized_title(normalized_source)
    normalized_url = _normalized_identity_text(source.get("url", "")).casefold()
    mentions_candidate = _mentions(normalized_source, lead.get("name", ""))

    for publication in publications:
        if publication is None:
            continue
        if publication.get("doi"):
            doi = _normalized_identity_text(publication.get("doi")).casefold()
            if current_affiliation_claim:
                # A current-role page may list a DOI as one item in a
                # publication list. Treat it as independent unless the
                # source itself identifies the DOI work (publisher URL,
                # or DOI + title + author content).
                title = _normalized_title(publication.get("title", ""))
                identifies_work_content = (
                    doi in normalized_source_folded
                    and title in normalized_title_source
                    and mentions_candidate
                )
                if doi_url_identifies_work(doi, source.get("url", "")) or (identifies_work_content):
                    return True
                continue
            if (
                doi in normalized_source_folded
                or doi in normalized_url
                or doi_url_identifies_work(doi, source.get("url", ""))
            ):
                return True
            continue
        title = _normalized_title(publication.get("title", ""))
        if mentions_candidate and title and title in normalized_title_source:
            return True
    return False
