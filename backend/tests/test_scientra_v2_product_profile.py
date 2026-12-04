"""Source-grounded profile extraction and cache-integrity regressions."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import fitz

from app.research_harness.product_profile import (
    ProfileEvidence,
    build_product_profile_from_brochure,
)
from app.scientra_v2.tools import _normalize_profile_category, load_product_profile

CLAIMS = [
    ("technique", "RF and DC magnetron sputtering", "PDF page 1"),
    ("specification", "Base pressure below 5e-8 mbar", "PDF page 1"),
    ("optional", "An optional load lock chamber supports sample transfer", "PDF page 2"),
    ("application", "Suitable for oxide and nitride thin film growth", "PDF page 2"),
    ("standard", "Magnetron sources include a water-cooled cathode", "PDF page 3"),
]


def _brochure(path: Path) -> None:
    document = fitz.open()
    for content in (
        "PREVAC Sputtering Systems\nRF and DC magnetron sputtering\nBase pressure below 5e-8 mbar",
        "An optional load lock chamber supports sample transfer\n"
        "Suitable for oxide and nitride thin film growth",
        "Magnetron sources include a water-cooled cathode",
    ):
        page = document.new_page()
        page.insert_text((50, 70), content)
    document.save(path)
    document.close()


class _ProfileTransport:
    def __init__(self, *, omit: int = 0) -> None:
        self.calls = 0
        self.omit = omit

    def invoke(
        self,
        prompt: str,
        *,
        role: str,
        deadline: float | None = None,
        cancelled: Any | None = None,
    ) -> str:
        self.calls += 1
        evidence = [
            {
                "category": category,
                "claim": quote,
                "source_locator": locator,
                "source_quote": quote,
            }
            for category, quote, locator in CLAIMS[self.omit :]
            if quote in prompt and locator in prompt
        ]
        locators_match = re.search(r"Allowed source locators: (\[[^\n]+\])", prompt)
        if locators_match:
            allowed = set(json.loads(locators_match.group(1)))
            evidence = [item for item in evidence if item["source_locator"] in allowed]
        return json.dumps(
            {
                "manufacturer": "PREVAC",
                "product_family": "Sputtering Systems",
                "models": ["Project 500"],
                "evidence": evidence,
            }
        )


def test_page_extraction_builds_located_capabilities_and_configurations(tmp_path: Path) -> None:
    brochure = tmp_path / "PREVAC-Sputtering.pdf"
    _brochure(brochure)
    transport = _ProfileTransport()
    profile = load_product_profile(
        brochure,
        product_key="prevac_sputtering",
        cache_dir=tmp_path / "cache",
        use_llm=True,
        transport=transport,
    )
    assert profile.is_usable_for_research()
    assert profile.manufacturer == "PREVAC"
    assert profile.supported_techniques == ["RF and DC magnetron sputtering"]
    assert profile.optional_configurations[0].source_locator == "PDF page 2"
    specification = next(
        item for item in profile.source_evidence if item.category == "specification"
    )
    assert specification.source_quote == "Base pressure below 5e-8 mbar"
    assert len(profile.source_evidence) == 5
    assert transport.calls == 1


def test_profile_scope_guard_separates_holder_fit_and_control_capability() -> None:
    holder = ProfileEvidence(
        category="technique",
        claim="Substrate holders are dedicated for several deposition techniques.",
        source_locator="PDF page 3",
        source_quote="Holders are dedicated for different deposition techniques.",
    )
    control = ProfileEvidence(
        category="technique",
        claim="Control system supports automated recipes and manual control.",
        source_locator="PDF page 4",
        source_quote="Automated control by recipes or manual control of system elements.",
    )
    assert _normalize_profile_category(holder) == "compatibility"
    assert _normalize_profile_category(control) == "capability"


def test_incomplete_legacy_profile_cache_is_not_reused_for_live_research(tmp_path: Path) -> None:
    brochure = tmp_path / "PREVAC-Sputtering.pdf"
    cache = tmp_path / "cache"
    _brochure(brochure)
    old = build_product_profile_from_brochure(
        brochure, product_key="prevac_sputtering", cache_dir=cache, use_llm=False
    )
    assert not old.is_usable_for_research()
    transport = _ProfileTransport()
    profile = load_product_profile(
        brochure,
        product_key="prevac_sputtering",
        cache_dir=cache,
        use_llm=True,
        transport=transport,
    )
    assert profile.is_usable_for_research()
    assert transport.calls == 1
    saved = json.loads(
        (cache / f"prevac_sputtering_{profile.brochure_sha256[:12]}.profile.json").read_text()
    )
    assert saved["extraction_source"] == "brochure_llm"
    assert len(saved["source_evidence"]) >= 3


def test_empty_extraction_returns_unusable_profile_without_caching_success(tmp_path: Path) -> None:
    brochure = tmp_path / "empty.html"
    brochure.write_text("<html><body><script>no visible product text</script></body></html>")
    cache = tmp_path / "cache"
    transport = _ProfileTransport()
    profile = load_product_profile(
        brochure,
        product_key="empty-product",
        cache_dir=cache,
        use_llm=True,
        transport=transport,
    )
    assert not profile.is_usable_for_research()
    assert transport.calls == 0
    assert not list(cache.glob("*.profile.json"))
