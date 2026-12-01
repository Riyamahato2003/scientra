"""Offline tests for bounded scholarly source navigation previews."""

from __future__ import annotations

import hashlib

from app.cp5.evidence import Journal
from app.discovery.fetch import FetchResult
from app.research_harness.web import Limits, WebResearch, evidence_navigation_preview


class _Provider:
    name = "fixture"
    mode = "synthetic_offline"

    def search(self, query, limit):
        raise AssertionError("preview tests must not search")

    def extract(self, url):
        raise AssertionError("preview tests must not use provider extraction")


class _RestrictedRedirect:
    def fetch(self, url):
        return FetchResult(
            requested_url=url,
            final_url="https://example.org/challenge-final",
            status_code=403,
            headers={"Content-Type": "text/html"},
            body=b"challenge",
            accepted_as_evidence=False,
            reason="restricted_or_challenge",
        )


def test_iop_layout_preview_exposes_exact_byline_abstract_and_methods_offsets() -> None:
    source = (
        "IOP Science home\nAccessibility Help\nSearch all IOPscience content\n"
        + "navigation " * 70
        + "\nArticle title\nAuthors\nAda Researcher\nAFFILIATIONS\nExample Institute\n"
        + "[#artAbst]\nThis abstract states the study question and result.\n"
        + "introductory context " * 35
        + "\n"
        + "[#samplearticles2]\nThe samples were prepared by sputter deposition in argon.\n"
        + "1. Introduction\nIntroduction text.\n2. Experimental methods\n"
        + "The films were deposited using RF magnetron sputtering.\n"
        + "body " * 200
    )

    preview = evidence_navigation_preview(source, max_chars=1800)

    assert len(preview) <= 1800
    for cue in (
        "author_byline",
        "affiliation",
        "abstract",
        "method_section",
        "process_text_location",
    ):
        assert cue in preview
    assert "article_section_location" in preview
    for phrase in (
        "Authors\nAda Researcher",
        "AFFILIATIONS\nExample Institute",
        "This abstract states the study question and result.",
        "The samples were prepared by sputter deposition in argon.",
        "The films were deposited using RF magnetron sputtering.",
    ):
        assert phrase in preview

    for line in preview.splitlines():
        if not line.startswith("[chars "):
            continue
        fields = line.removeprefix("[chars ").split(";", 1)[0]
        start, end = (int(value) for value in fields.split(":"))
        assert source[start:end] in preview


def test_navigation_preview_is_bounded_when_no_scholarly_marker_exists() -> None:
    source = "plain source text " * 100

    preview = evidence_navigation_preview(source, max_chars=120)

    assert len(preview) <= 120
    assert "cue=source_start" in preview
    assert source[:12] in preview


def test_navigation_preview_honors_tiny_output_cap() -> None:
    source = "Authors\nAda Researcher\nAFFILIATIONS\nExample Institute"

    assert len(evidence_navigation_preview(source, max_chars=12)) <= 12


def test_flattened_pdf_preview_keeps_opening_metadata_and_later_method_window() -> None:
    opening = (
        "[PDF page 1] Journal of Materials Research Vol. 12, July 2025, pp. 10-14 "
        "10.1234/example.2025.12 Article title: Thin film oxidation study "
        "Ada Researcher, Dev B. Example Institute, India. Received 1 January 2025; "
        "accepted 2 March 2025. Abstract: The study examined material properties. "
    )
    context = "Introductory scientific context without method details. " * 38
    method = (
        "[PDF page 2] 2 Experimental Details. Thin films were deposited using a "
        "vacuum evaporation process on glass substrates. "
    )
    source = opening + context + method + ("Further discussion. " * 80)

    preview = evidence_navigation_preview(source, max_chars=2600)

    assert len(preview) <= 2600
    assert "pdf_source_opening" in preview
    assert source[:1400] in preview
    assert "vacuum evaporation process on glass substrates" in preview
    assert source.index("vacuum evaporation process") > 1400
    for line in preview.splitlines():
        if not line.startswith("[chars "):
            continue
        fields = line.removeprefix("[chars ").split(";", 1)[0]
        start, end = (int(value) for value in fields.split(":"))
        assert source[start:end] in preview


def test_capture_preview_does_not_change_retained_text_or_digest(tmp_path) -> None:
    source = (
        "IOP Science home\n" * 80
        + "Authors\nAda Researcher\nAFFILIATIONS\nExample Institute\n"
        + "[#artAbst]\nA direct abstract excerpt.\nMethods\nExact method excerpt.\n"
    )
    web = WebResearch(
        _Provider(), Journal(tmp_path / "preview-capture"), Limits(preview_chars=1500)
    )

    receipt = web._capture(
        "https://example.org/paper",
        source,
        "direct_public_source",
        locator="synthetic retained source",
    )
    stored = web.sources[receipt["source_id"]]

    assert stored["text"] == source
    assert stored["retained_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert len(receipt["preview"]) <= 1500
    assert "Ada Researcher" in receipt["preview"]
    assert "Exact method excerpt." in receipt["preview"]


def test_restricted_redirect_receipt_preserves_known_final_url(tmp_path) -> None:
    web = WebResearch(
        _Provider(),
        Journal(tmp_path / "redirect-receipt"),
        Limits(direct=2),
        direct=_RestrictedRedirect(),
    )
    web.discovered.add("https://example.org/paper")

    receipt = web.fetch("https://example.org/paper")

    assert receipt["status"] == "restricted_or_challenge"
    assert receipt["url"] == "https://example.org/paper"
    assert receipt["final_url"] == "https://example.org/challenge-final"
    assert "https://example.org/challenge-final" in web.denied
