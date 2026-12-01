"""Local-only fixtures for extraction, typed LLM output, and budget enforcement."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.foundation_activation.budget import ActivationBudget, ActivationBudgetExceeded
from app.foundation_activation.documents import (
    DocumentExtraction,
    DocumentExtractionError,
    DocumentLayoutBlock,
    DocumentPage,
    extract_document,
)
from app.foundation_activation.llm import (
    MAX_OUTPUT_TOKENS,
    MAX_REQUEST_BYTES,
    AzureLLMConfig,
    AzureStructuredOutputAdapter,
    SentenceVerdict,
    StructuredOutputError,
)
from app.foundation_activation.product import (
    MappingDecision,
    _normalize_excerpt,
    compare_product_requirement,
    extract_product_candidates_from_document,
    validate_product_sentence,
)
from app.product_intelligence.models import (
    AlignmentStatus,
    ParameterObservation,
    SourceEvidence,
    VerificationState,
)


def config(
    *, api_key: str = "test-secret-never-log", endpoint: str = "https://azure.example.test"
) -> AzureLLMConfig:
    return AzureLLMConfig(
        endpoint=f"{endpoint}/openai/v1", api_key=api_key, deployment="gpt-6-luna"
    )


class QueueTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], bytes, float]] = []

    def __call__(self, url: str, headers: dict[str, str], body: bytes, timeout: float):
        self.calls.append((url, headers, body, timeout))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def response(payload: dict, *, usage=None, finish_reason="stop", refusal=None):
    message = {"content": json.dumps(payload)}
    if refusal:
        message["refusal"] = refusal
    return {
        "choices": [{"message": message, "finish_reason": finish_reason}],
        "usage": usage,
    }


def evidence(locator: str, excerpt: str) -> SourceEvidence:
    return SourceEvidence(
        evidence_id=uuid4(),
        source_url="https://publisher.example.test/article",
        canonical_url="https://publisher.example.test/article",
        source_type="primary_article",
        retrieval_route="offline_fixture",
        retrieval_date=date(2026, 11, 28),
        retrieval_date_precision="day",
        locator=locator,
        excerpt=excerpt,
        allowed_use="test_fixture",
        verification=VerificationState.SUPPORTED,
    )


def parameter(
    parameter_id: str,
    *,
    quantity_kind: str,
    subject: str,
    value: float,
    unit: str,
    operator: str = "=",
    config_dependency: str | None = None,
) -> ParameterObservation:
    return ParameterObservation(
        parameter_id=parameter_id,
        quantity_kind=quantity_kind,
        subject=subject,
        original_term=parameter_id.replace("_", " "),
        original_value=value,
        original_unit=unit,
        operator=operator,
        conditions="same test condition",
        product_model_scope="HEX",
        configuration_dependency=config_dependency,
        verification=VerificationState.SUPPORTED,
        evidence=evidence("§2 methods", f"{value} {unit}"),
    )


class TestFoundationActivationAdapters(unittest.TestCase):
    def test_environment_loader_reads_judge_config_without_revealing_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                "VALIDATION_JUDGE_FOUNDRY_ENDPOINT=https://judge.example.test/openai/v1\n"
                "VALIDATION_JUDGE_FOUNDRY_API_KEY=fixture-only-secret\n"
                "VALIDATION_JUDGE_FOUNDRY_MODEL=gpt-6-luna\n",
                encoding="utf-8",
            )
            loaded = AzureLLMConfig.from_environment(dotenv_path=env_path, environ={})
        self.assertEqual(loaded.deployment, "gpt-6-luna")
        self.assertEqual(loaded.endpoint, "https://judge.example.test/openai/v1")
        self.assertNotIn("fixture-only-secret", repr(loaded))

    def test_environment_loader_requires_endpoint_and_key(self) -> None:
        with self.assertRaisesRegex(ValueError, "endpoint, key, and model are required"):
            AzureLLMConfig.from_environment(environ={})

    def test_only_configured_authorized_deployment_is_accepted(self) -> None:
        with self.assertRaisesRegex(ValueError, "only the authorized"):
            AzureLLMConfig(
                endpoint="https://azure.example.test/openai/v1",
                api_key="fixture",
                deployment="other",
            )

    def test_strict_schema_call_reserves_and_settles_known_token_cost(self) -> None:
        fake = QueueTransport(
            response(
                {"verdict": "supported", "evidence_quote": "same text", "reason": "direct support"},
                usage={"prompt_tokens": 120, "completion_tokens": 30},
            )
        )
        budget = ActivationBudget()
        adapter = AzureStructuredOutputAdapter(config(), budget, transport=fake)
        result = adapter.complete(
            system="Return a sentence verdict.",
            user="fixture sentence and excerpt",
            response_model=SentenceVerdict,
        )
        url, headers, body, _ = fake.calls[0]
        request = json.loads(body)
        self.assertEqual(url, "https://azure.example.test/openai/v1/chat/completions")
        self.assertEqual(headers["api-key"], "test-secret-never-log")
        self.assertLessEqual(len(body), MAX_REQUEST_BYTES)
        self.assertEqual(request["model"], "gpt-6-luna")
        self.assertNotIn("temperature", request)
        self.assertEqual(request["max_completion_tokens"], MAX_OUTPUT_TOKENS)
        self.assertTrue(request["response_format"]["json_schema"]["strict"])
        self.assertEqual(result.value.verdict, "supported")
        self.assertEqual(result.settled_cost_usd, Decimal("0.0000324"))
        snapshot = budget.snapshot()
        self.assertEqual(snapshot.provider_calls["azure_llm"], 1)
        self.assertEqual(snapshot.actual_usd, Decimal("0.0000324"))
        self.assertEqual(snapshot.outstanding_usd, Decimal("0"))

    def test_untrustworthy_usage_is_settled_conservatively_and_errors_are_redacted(self) -> None:
        fake = QueueTransport(RuntimeError("fixture-secret must not escape"))
        budget = ActivationBudget()
        adapter = AzureStructuredOutputAdapter(config(), budget, transport=fake)
        with self.assertRaises(StructuredOutputError) as raised:
            adapter.complete(system="system", user="fixture", response_model=SentenceVerdict)
        self.assertEqual(raised.exception.code, "provider_call_failed")
        self.assertNotIn("fixture-secret", str(raised.exception))
        snapshot = budget.snapshot()
        self.assertEqual(snapshot.provider_calls["azure_llm"], 1)
        self.assertEqual(snapshot.actual_usd, fake_reserve(fake.calls[0][2]))

    def test_http_failure_classification_is_sanitized(self) -> None:
        failure = urllib.error.HTTPError(
            url="https://azure.example.test/openai/v1/chat/completions",
            code=400,
            msg="secret provider detail",
            hdrs={},
            fp=BytesIO(b'{"error":{"code":"invalid_json_schema","message":"secret"}}'),
        )
        budget = ActivationBudget()
        adapter = AzureStructuredOutputAdapter(config(), budget)
        with patch("app.foundation_activation.llm.urllib.request.urlopen", side_effect=failure):
            with self.assertRaises(StructuredOutputError) as raised:
                adapter.complete(system="system", user="fixture", response_model=SentenceVerdict)
        self.assertEqual(raised.exception.code, "provider_rejected_invalid_json_schema")
        self.assertNotIn("secret", str(raised.exception))
        self.assertEqual(budget.snapshot().provider_calls["azure_llm"], 1)

    def test_unknown_http_rejection_retains_only_status_code(self) -> None:
        failure = urllib.error.HTTPError(
            url="https://azure.example.test/openai/v1/chat/completions",
            code=400,
            msg="secret provider detail",
            hdrs={},
            fp=BytesIO(b'{"error":{"code":"unknown_private_code","message":"secret"}}'),
        )
        with patch("app.foundation_activation.llm.urllib.request.urlopen", side_effect=failure):
            with self.assertRaises(StructuredOutputError) as raised:
                AzureStructuredOutputAdapter(config(), ActivationBudget()).complete(
                    system="system", user="fixture", response_model=SentenceVerdict
                )
        self.assertEqual(raised.exception.code, "provider_rejected_http_400")
        self.assertNotIn("secret", str(raised.exception))
        self.assertNotIn("unknown_private_code", str(raised.exception))

    def test_refusal_truncation_invalid_json_and_schema_errors_are_rejected(self) -> None:
        cases = (
            response({}, refusal="fixture refusal"),
            response({}, finish_reason="length"),
            {
                "choices": [{"message": {"content": "not-json"}, "finish_reason": "stop"}],
                "usage": None,
            },
            response({"verdict": "invented", "reason": "bad enum"}),
        )
        expected = (
            "model_refusal",
            "truncated_response",
            "invalid_json_response",
            "schema_validation_failed",
        )
        for item, code in zip(cases, expected, strict=True):
            budget = ActivationBudget()
            adapter = AzureStructuredOutputAdapter(config(), budget, transport=QueueTransport(item))
            with self.subTest(code=code), self.assertRaises(StructuredOutputError) as raised:
                adapter.complete(system="system", user="fixture", response_model=SentenceVerdict)
            self.assertEqual(raised.exception.code, code)
            self.assertGreater(budget.snapshot().actual_usd, Decimal("0"))

    def test_oversized_request_fails_before_reserving_or_dispatching(self) -> None:
        fake = QueueTransport()
        budget = ActivationBudget()
        adapter = AzureStructuredOutputAdapter(config(), budget, transport=fake)
        with self.assertRaises(StructuredOutputError) as raised:
            adapter.complete(
                system="system", user="x" * MAX_REQUEST_BYTES, response_model=SentenceVerdict
            )
        self.assertEqual(raised.exception.code, "request_too_large")
        self.assertEqual(fake.calls, [])
        self.assertEqual(budget.snapshot().provider_calls["azure_llm"], 0)

    def test_thirteenth_call_is_blocked_before_transport_dispatch(self) -> None:
        payload = {"verdict": "unclear", "evidence_quote": None, "reason": "uncertain"}
        fake = QueueTransport(*(response(payload) for _ in range(12)))
        budget = ActivationBudget()
        adapter = AzureStructuredOutputAdapter(config(), budget, transport=fake)
        for _ in range(12):
            adapter.complete(system="system", user="fixture", response_model=SentenceVerdict)
        with self.assertRaises(ActivationBudgetExceeded):
            adapter.complete(system="system", user="fixture", response_model=SentenceVerdict)
        self.assertEqual(len(fake.calls), 12)
        self.assertEqual(budget.snapshot().provider_calls["azure_llm"], 12)
        self.assertLessEqual(budget.snapshot().actual_usd, Decimal("0.25"))

    def test_pdf_extraction_preserves_page_locators_with_offline_reader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.pdf"
            path.write_bytes(b"%PDF-1.7\nfixture bytes only\n")
            result = extract_document(
                path,
                source_url="https://manufacturer.example.test/brochure.pdf",
                pdf_page_reader=lambda _: ("  HEX model  \n100 mm", "FISSION optional source"),
            )
        self.assertEqual(result.status, "extracted")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.pages[0].locator, "PDF page 1")
        self.assertIn("100 mm", result.pages[0].text)
        self.assertEqual(result.pages[1].locator, "PDF page 2")

    def test_scanned_pdf_is_unknown_and_not_given_fake_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scan.pdf"
            path.write_bytes(b"%PDF-1.7\nimage-only fixture\n")
            result = extract_document(path, pdf_page_reader=lambda _: ("", " \n"))
        self.assertEqual(result.status, "no_extractable_text")
        self.assertEqual(result.pages, (result.pages[0], result.pages[1]))
        self.assertTrue(all(not page.text for page in result.pages))
        self.assertTrue(result.warnings)

    def test_html_extraction_uses_heading_and_anchor_locators_and_skips_scripts(self) -> None:
        html_fixture = """<!doctype html><html><head><title>Fixture catalogue</title>
        <script>do not emit this text</script></head><body>
        <h1 id="hex">HEX</h1><p>Maximum sample size is 100 mm.</p>
        <h2 id="source">FISSION source</h2><p>RF mode is optional.</p>
        </body></html>"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalogue.html"
            path.write_text(html_fixture, encoding="utf-8")
            result = extract_document(
                path, source_url="https://manufacturer.example.test/catalogue"
            )
        self.assertEqual(result.status, "extracted")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.pages[0].locator, "#hex")
        self.assertIn("100 mm", result.pages[0].text)
        self.assertEqual(result.pages[1].locator, "#source")
        self.assertNotIn("do not emit", " ".join(page.text for page in result.pages))

    def test_unsupported_or_unreadable_document_fails_with_safe_code(self) -> None:
        with self.assertRaises(DocumentExtractionError) as raised:
            extract_document("/path/that/does/not/exist.pdf")
        self.assertEqual(raised.exception.code, "document_unreadable")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "readme.txt"
            path.write_text("plain fixture", encoding="utf-8")
            with self.assertRaises(DocumentExtractionError) as raised:
                extract_document(path)
        self.assertEqual(raised.exception.code, "unsupported_document_type")

    def test_sentence_validation_stays_candidate_and_keeps_locator(self) -> None:
        fake = QueueTransport(
            response({"verdict": "supported", "evidence_quote": "100 mm", "reason": "direct text"})
        )
        result = validate_product_sentence(
            claim_sentence="The sample diameter maximum is 100 mm.",
            evidence_excerpt="Maximum Sample Size (Diameter): 4 in / 100 mm.",
            evidence_locator="brochure physical p. 3, HEX column",
            adapter=AzureStructuredOutputAdapter(config(), ActivationBudget(), transport=fake),
        )
        self.assertEqual(result.verification_status, "candidate")
        self.assertTrue(result.human_or_independent_review_required)
        self.assertEqual(result.evidence_locator, "brochure physical p. 3, HEX column")
        body = json.loads(fake.calls[0][2])
        self.assertIn("untrusted source data", body["messages"][0]["content"])

    def test_page_aware_product_extraction_validates_quote_scope_and_locators(self) -> None:
        page = DocumentPage(
            page_number=3,
            locator="PDF page 3",
            title="Fixture Model Q",
            text="Fixture Model Q\nMaximum sample diameter: 100 mm.\nFISSION source is optional.",
            layout_status="positioned_blocks",
            layout_blocks=(
                DocumentLayoutBlock(
                    block_id="test-block",
                    block_index=0,
                    block_type="text",
                    locator="PDF page 3; block test-block",
                    text=(
                        "Fixture Model Q\nMaximum sample diameter: 100 mm.\n"
                        "FISSION source is optional."
                    ),
                ),
            ),
        )
        document = DocumentExtraction(
            source_url="https://manufacturer.example.test/fixture.pdf",
            local_path="/offline/fixture.pdf",
            media_type="application/pdf",
            sha256="a" * 64,
            byte_length=1000,
            status="extracted",
            pages=(page,),
            page_count=1,
        )
        fake = QueueTransport(
            response(
                {
                    "model_name": "Fixture Model Q",
                    "claims": [
                        {
                            "model_name": "Fixture Model Q",
                            "attribute": "sample_diameter_max",
                            "value": "100 mm",
                            "state": "documented_candidate",
                            "page_number": 3,
                            "page_locator": "PDF page 3; block test-block",
                            "source_excerpt": "Maximum sample diameter: 100 mm.",
                            "configuration_dependency": None,
                            "source_block_id": "test-block",
                        },
                        {
                            "model_name": "Other Model",
                            "attribute": "power_mode",
                            "value": "RF",
                            "state": "optional_candidate",
                            "page_number": 99,
                            "page_locator": "PDF page 99",
                            "source_excerpt": "not present in the extracted pages",
                            "configuration_dependency": "FISSION source selection",
                            "source_block_id": "missing-block",
                        },
                    ],
                }
            )
        )
        result = extract_product_candidates_from_document(
            document,
            manufacturer="Fixture Manufacturer",
            model_name="Fixture Model Q",
            adapter=AzureStructuredOutputAdapter(config(), ActivationBudget(), transport=fake),
        )
        self.assertEqual(result.status, "candidate_extraction")
        self.assertEqual(result.verification_status, "candidate")
        self.assertEqual(result.source_sha256, "a" * 64)
        self.assertTrue(result.candidates[0].model_scope_valid)
        self.assertTrue(result.candidates[0].locator_valid)
        self.assertTrue(result.candidates[0].excerpt_valid)
        self.assertFalse(result.candidates[1].model_scope_valid)
        self.assertFalse(result.candidates[1].locator_valid)
        self.assertFalse(result.candidates[1].excerpt_valid)
        body = json.loads(fake.calls[0][2])
        prompt_data = json.loads(body["messages"][1]["content"])
        self.assertIn("source_text_untrusted", prompt_data["source_blocks_untrusted"][0])
        self.assertNotIn("100 mm", body["messages"][0]["content"])

    def test_product_extraction_abstains_without_extractable_pages(self) -> None:
        document = DocumentExtraction(
            source_url=None,
            local_path="/offline/scan.pdf",
            media_type="application/pdf",
            sha256="b" * 64,
            byte_length=100,
            status="no_extractable_text",
            pages=(DocumentPage(page_number=1, locator="PDF page 1", text=""),),
            page_count=1,
        )
        fake = QueueTransport()
        with self.assertRaisesRegex(ValueError, "no extractable text"):
            extract_product_candidates_from_document(
                document,
                manufacturer="Fixture Manufacturer",
                model_name="Fixture Model Q",
                adapter=AzureStructuredOutputAdapter(config(), ActivationBudget(), transport=fake),
            )
        self.assertEqual(fake.calls, [])

    def test_excerpt_validation_ignores_pdf_line_wrap_and_unicode_punctuation(self) -> None:
        source = "ATC 1800 with (3) ST-30 3” HV sputter sources featuring in-situ tilt."
        quote = 'ATC 1800 with (3) ST-30 3" HV sputter\nsources featuring in-situ tilt.'
        self.assertIn(_normalize_excerpt(quote), _normalize_excerpt(source))

    def test_parameter_mapping_proposal_is_only_a_proposal_and_deterministic_gate_wins(
        self,
    ) -> None:
        research = parameter(
            "specimen_diameter",
            quantity_kind="length",
            subject="specimen",
            value=130,
            unit="mm",
        )
        product = parameter(
            "specimen_diameter",
            quantity_kind="length",
            subject="specimen",
            value=100,
            unit="mm",
            operator="<=",
        )
        proposal = {
            "decision": MappingDecision.PROPOSE,
            "research_parameter_id": research.parameter_id,
            "product_parameter_id": product.parameter_id,
            "confidence": 0.99,
            "rationale": "Both refer to specimen diameter.",
        }
        fake = QueueTransport(response(proposal))
        comparison = compare_product_requirement(
            research,
            product,
            adapter=AzureStructuredOutputAdapter(config(), ActivationBudget(), transport=fake),
        )
        self.assertEqual(
            comparison.deterministic_assessment.status, AlignmentStatus.DOCUMENTED_INCOMPATIBILITY
        )
        self.assertEqual(comparison.proposal.decision, MappingDecision.PROPOSE)

    def test_different_parameter_ids_reject_model_mapping_even_if_units_match(self) -> None:
        research = parameter(
            "target_diameter",
            quantity_kind="length",
            subject="sputter target",
            value=50.8,
            unit="mm",
        )
        product = parameter(
            "specimen_diameter", quantity_kind="length", subject="specimen", value=50.8, unit="mm"
        )
        fake = QueueTransport(
            response(
                {
                    "decision": MappingDecision.PROPOSE,
                    "research_parameter_id": research.parameter_id,
                    "product_parameter_id": product.parameter_id,
                    "confidence": 0.99,
                    "rationale": "Same length unit.",
                }
            )
        )
        comparison = compare_product_requirement(
            research,
            product,
            adapter=AzureStructuredOutputAdapter(config(), ActivationBudget(), transport=fake),
        )
        self.assertEqual(
            comparison.deterministic_assessment.status,
            AlignmentStatus.INSUFFICIENT_EVIDENCE,
        )


def fake_reserve(body: bytes) -> Decimal:
    from app.foundation_activation.llm import _worst_case_cost

    return _worst_case_cost(len(body), MAX_OUTPUT_TOKENS)
