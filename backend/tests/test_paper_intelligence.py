"""Unit tests for Milestone 2 lightweight scientific paper intelligence."""

from app.research_harness.paper_intelligence import (
    PaperEvidenceRecord,
    deduplicate_works,
    extract_openalex_short_id,
    extract_targeted_sections,
    normalize_doi,
    parse_grobid_tei_xml,
    screen_abstract,
)


def test_normalize_doi_and_deduplicate_works():
    assert normalize_doi("https://doi.org/10.1016/J.TSF.2025.01.001/") == "10.1016/j.tsf.2025.01.001"
    hits = [
        {"url": "https://openalex.org/W1", "title": "Paper A", "provider_metadata": {"work_id": "W1", "doi": "https://doi.org/10.1000/abc"}},
        {"url": "https://openalex.org/W1_dup", "title": "Paper A (copy)", "provider_metadata": {"work_id": "W2", "doi": "10.1000/ABC"}},
        {"url": "https://openalex.org/W3", "title": "Paper B", "provider_metadata": {"work_id": "W3", "doi": "10.1000/xyz"}},
    ]
    dedup = deduplicate_works(hits)
    assert len(dedup) == 2
    assert dedup[0]["provider_metadata"]["work_id"] == "W1"
    assert dedup[1]["provider_metadata"]["work_id"] == "W3"


def test_screen_abstract_filters_theory_and_keeps_experimental():
    ok_exp, r_exp = screen_abstract(
        {"title": "RF magnetron sputtered CuI thin films", "excerpts": ["Films were deposited on glass substrates at 200 C."]}
    )
    assert ok_exp is True
    assert r_exp == "experimental_fit"

    ok_th, r_th = screen_abstract(
        {"title": "First-principles DFT study of halide perovskites", "excerpts": ["We perform density functional theory calculations."]}
    )
    assert ok_th is False
    assert r_th == "theory_simulation_or_review_only"


def test_extract_targeted_sections_and_record_scope():
    text = (
        "Title Header\n"
        + ("Intro filler text. " * 200)
        + "\nExperimental Methods\nFilms were grown by thermal evaporation at 1e-6 mbar.\n"
        + ("Middle noise. " * 300)
        + "\nResults and Discussion\nThickness uniformity varied by 15% across 2-inch wafer.\n"
        + "\nAcknowledgments\nSupported by ANRF CRG/2025/001.\n"
    )
    digest = extract_targeted_sections(text, max_chars=2500)
    assert len(digest) <= 2500
    assert "Experimental Methods" in digest
    assert "Results and Discussion" in digest

    rec = PaperEvidenceRecord(
        work_id="W1",
        title="Test",
        source_url="https://example.org/p1",
        content_scope="abstract_only",
    )
    assert rec.content_scope == "abstract_only"
    assert rec.evidence_confidence == "low"
    assert rec.full_text_source == "none"


def test_openalex_short_id_and_grobid_tei_xml_parsing():
    assert extract_openalex_short_id("https://openalex.org/W4406846456") == "W4406846456"
    assert extract_openalex_short_id("W12345") == "W12345"
    assert extract_openalex_short_id("invalid") is None

    tei = b"""<?xml version="1.0" encoding="UTF-8"?>
    <TEI xmlns="http://www.tei-c.org/ns/1.0">
      <teiHeader><profileDesc><abstract><p>Short abstract text.</p></abstract></profileDesc></teiHeader>
      <text>
        <body>
          <div><head>Experimental Methods</head><p>Deposited via thermal evaporation at 1e-6 mbar.</p></div>
        </body>
        <back>
          <div><head>Acknowledgments</head><p>Funded by ANRF grant.</p></div>
        </back>
      </text>
    </TEI>"""
    parsed = parse_grobid_tei_xml(tei)
    assert "## Abstract\nShort abstract text." in parsed
    assert "## Experimental Methods\nDeposited via thermal evaporation at 1e-6 mbar." in parsed
    assert "## Acknowledgments\nFunded by ANRF grant." in parsed
