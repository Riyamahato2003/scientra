from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import fitz
from fastapi.testclient import TestClient

from app.main import app

TOKEN = "local-workflow-test-token-0123456789"


def _pdf(text: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    payload = document.tobytes()
    document.close()
    return payload


def _client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setenv("SCIENTRA_SHOWCASE_TOKEN", TOKEN)
    monkeypatch.setenv("SCIENTRA_WORKFLOW_DATA_DIR", str(tmp_path / "local-workflow"))
    monkeypatch.setenv("SCIENTRA_WORKFLOW_RUNS_ROOT", str(tmp_path / "research-runs"))
    return TestClient(app, client=("127.0.0.1", 50000))


def _upload(client: TestClient, content: bytes, filename: str = "brochure.pdf") -> dict:
    response = client.post(
        "/v1/workflow/documents",
        headers={
            "X-Showcase-Token": TOKEN,
            "X-Filename": filename,
            "Content-Type": "application/pdf",
        },
        content=content,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_local_upload_and_document_detail_are_bounded_and_path_free(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    document = _upload(
        client,
        _pdf("Optional magnetron sputtering source. Applications include battery research."),
        filename="../../private brochure.pdf",
    )

    assert document["extraction_status"] == "extracted"
    assert document["source_date"] is None
    assert document["source_date_precision"] is None
    assert len(document["sha256"]) == 64
    assert "/" not in document["filename"]

    detail = client.get(
        f"/v1/workflow/documents/{document['document_id']}",
        headers={"X-Showcase-Token": TOKEN},
    )
    assert detail.status_code == 200
    assert "Optional magnetron sputtering source." in detail.json()["pages"][0]["text"]
    assert "/private/" not in detail.text


def test_assignment_preview_requires_quotes_from_the_selected_document(
    tmp_path, monkeypatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    uploaded = _upload(
        client,
        _pdf(
            "Optional FISSION magnetron sputtering source. "
            "Battery research applications are described."
        ),
    )
    document = client.get(
        f"/v1/workflow/documents/{uploaded['document_id']}",
        headers={"X-Showcase-Token": TOKEN},
    ).json()
    page = document["pages"][0]
    request = {
        "document_ids": [uploaded["document_id"]],
        "product": {
            "manufacturer": "Test Manufacturer",
            "family": "Test Family",
            "category": "physical_vapor_deposition",
        },
        "claims": [
            {
                "document_id": uploaded["document_id"],
                "page_number": page["page_number"],
                "locator": page["locator"],
                "exact_quote": "Optional FISSION magnetron sputtering source.",
                "term": "magnetron sputtering",
                "kind": "method",
                "field": "technique",
                "status": "optional",
                "configuration_dependency": "Requires FISSION source selection.",
            }
        ],
    }

    response = client.post(
        "/v1/workflow/assignments/preview",
        headers={"X-Showcase-Token": TOKEN},
        json=request,
    )
    assert response.status_code == 200, response.text
    assignment = response.json()
    assert assignment["status"] == "draft_operator_input"
    assert assignment["model_calls"] == 0
    assert assignment["external_provider_calls"] == 0
    assert "optional/configuration-dependent" in assignment["assignment_text"]
    assert "Requires FISSION source selection" in assignment["assignment_text"]
    assert assignment["cited_sources"][0]["document_id"] == uploaded["document_id"]
    assert assignment["cited_sources"][0]["excerpt"] == request["claims"][0]["exact_quote"]
    assert assignment["cited_sources"][0]["retrieved_at"] == uploaded["retrieved_at"]
    assert assignment["documents"][0]["retrieved_at"] == uploaded["retrieved_at"]
    citation_retrieved = assignment["assignment"]["claims"][0]["source"]["retrieved_at"]
    assert datetime.fromisoformat(
        citation_retrieved.replace("Z", "+00:00")
    ) == datetime.fromisoformat(uploaded["retrieved_at"])
    assert "/private/" not in assignment["assignment_text"]

    stored = client.get(
        f"/v1/workflow/assignments/{assignment['assignment_id']}",
        headers={"X-Showcase-Token": TOKEN},
    )
    assert stored.status_code == 200
    assert stored.json()["assignment_text"] == assignment["assignment_text"]

    invalid = {
        **request,
        "claims": [
            {
                **request["claims"][0],
                "exact_quote": "This quote is not present in the selected brochure.",
            }
        ],
    }
    rejected = client.post(
        "/v1/workflow/assignments/preview",
        headers={"X-Showcase-Token": TOKEN},
        json=invalid,
    )
    assert rejected.status_code == 422


def test_local_upload_decodes_encoded_filename_and_rejects_symlinked_storage(
    tmp_path, monkeypatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    uploaded = _upload(client, _pdf("A dated manufacturer brochure."), "Brochure%20%E2%82%AC.pdf")
    assert uploaded["filename"] == "Brochure €.pdf"

    data_root = tmp_path / "local-workflow"
    (data_root / "documents").rename(data_root / "documents-saved")
    (data_root / "documents").symlink_to(tmp_path / "outside", target_is_directory=True)
    blocked = client.post(
        "/v1/workflow/documents",
        headers={
            "X-Showcase-Token": TOKEN,
            "X-Filename": "another.pdf",
            "Content-Type": "application/pdf",
        },
        content=_pdf("A second manufacturer brochure."),
    )
    assert blocked.status_code == 503


def test_document_detail_rejects_changed_stored_pdf_bytes(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    uploaded = _upload(client, _pdf("Original manufacturer brochure content."))
    stored_pdf = tmp_path / "local-workflow" / "documents" / f"{uploaded['document_id']}.pdf"
    stored_pdf.write_bytes(_pdf("Different manufacturer brochure content."))

    response = client.get(
        f"/v1/workflow/documents/{uploaded['document_id']}",
        headers={"X-Showcase-Token": TOKEN},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Stored PDF hash does not match its document ID"


def test_repeat_upload_rejects_corrupted_content_addressed_file(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    original_pdf = _pdf("Original content-addressed manufacturer brochure.")
    uploaded = _upload(client, original_pdf)
    stored_pdf = tmp_path / "local-workflow" / "documents" / f"{uploaded['document_id']}.pdf"
    stored_pdf.write_bytes(stored_pdf.read_bytes() + b"\n% altered stored bytes\n")

    retry = client.post(
        "/v1/workflow/documents",
        headers={
            "X-Showcase-Token": TOKEN,
            "X-Filename": "brochure.pdf",
            "Content-Type": "application/pdf",
        },
        content=original_pdf,
    )

    assert retry.status_code == 503
    assert retry.json()["detail"] == "Stored PDF hash does not match its content ID"


def test_research_request_is_durably_blocked_without_inference_or_provider_calls(
    tmp_path, monkeypatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    uploaded = _upload(client, _pdf("Documented instrument research method."))
    page = client.get(
        f"/v1/workflow/documents/{uploaded['document_id']}",
        headers={"X-Showcase-Token": TOKEN},
    ).json()["pages"][0]
    assignment = client.post(
        "/v1/workflow/assignments/preview",
        headers={"X-Showcase-Token": TOKEN},
        json={
            "document_ids": [uploaded["document_id"]],
            "product": {"manufacturer": "M", "family": "F", "category": "instrument"},
            "claims": [
                {
                    "document_id": uploaded["document_id"],
                    "page_number": page["page_number"],
                    "locator": page["locator"],
                    "exact_quote": "Documented instrument research method.",
                    "term": "research method",
                    "kind": "method",
                    "field": "method",
                    "status": "documented",
                }
            ],
        },
    ).json()
    start_request = {
        "assignment_id": assignment["assignment_id"],
        "limits": {
            "max_candidates": 5,
            "max_model_attempts": 6,
            "max_searches": 8,
            "max_source_fetches": 10,
        },
    }

    first = client.post(
        "/v1/workflow/research-runs",
        headers={"X-Showcase-Token": TOKEN},
        json=start_request,
    )
    second = client.post(
        "/v1/workflow/research-runs",
        headers={"X-Showcase-Token": TOKEN},
        json=start_request,
    )
    assert first.status_code == second.status_code == 200
    job = first.json()
    assert job["run_id"] == second.json()["run_id"]
    assert job["status"] == "blocked_authorization_required"
    assert job["execution_started"] is False
    assert job["resource_usage"] == {"model_attempts": 0, "external_provider_calls": 0}

    runs = client.get("/v1/workflow/runs", headers={"X-Showcase-Token": TOKEN})
    assert runs.status_code == 200
    assert sum(row["run_id"] == job["run_id"] for row in runs.json()["runs"]) == 1
    detail = client.get(
        f"/v1/workflow/runs/{job['run_id']}",
        headers={"X-Showcase-Token": TOKEN},
    )
    assert detail.status_code == 200
    assert detail.json()["validation"]["independent_review_status"] == "not_started"


def test_incomplete_assignment_stays_unknown_and_blocks_research(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    uploaded = _upload(client, _pdf("Synthetic test brochure without declared applications."))
    response = client.post(
        "/v1/workflow/assignments/preview",
        headers={"X-Showcase-Token": TOKEN},
        json={
            "document_ids": [uploaded["document_id"]],
            "product": {
                "manufacturer": "Synthetic Test Manufacturer",
                "family": "Synthetic Instrument",
                "category": "scientific instrument",
            },
            "claims": [],
        },
    )

    assert response.status_code == 200, response.text
    assignment = response.json()
    assert assignment["status"] == "draft_needs_source_terms"
    assert assignment["assignment"]["terms"] == []
    assert "No source-backed research terms were supplied." in assignment["unknowns"]

    blocked = client.post(
        "/v1/workflow/research-runs",
        headers={"X-Showcase-Token": TOKEN},
        json={
            "assignment_id": assignment["assignment_id"],
            "limits": {
                "max_candidates": 4,
                "max_model_attempts": 6,
                "max_searches": 4,
                "max_source_fetches": 5,
            },
        },
    )
    assert blocked.status_code == 200
    assert blocked.json()["status"] == "blocked_assignment_incomplete"
    assert blocked.json()["resource_usage"] == {
        "model_attempts": 0,
        "external_provider_calls": 0,
    }


def test_local_workflow_rejects_remote_peers_bad_tokens_and_oversized_uploads(
    tmp_path, monkeypatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    denied = client.get("/v1/workflow/runs", headers={"X-Showcase-Token": "wrong"})
    assert denied.status_code == 403

    unauthenticated_assignment = client.post(
        "/v1/workflow/assignments/preview",
        headers={"Content-Type": "application/json"},
        content=b"not json" * 100_000,
    )
    assert unauthenticated_assignment.status_code == 403

    oversized_research_request = client.post(
        "/v1/workflow/research-runs",
        headers={
            "X-Showcase-Token": TOKEN,
            "Content-Type": "application/json",
        },
        content=b" " * 16_385,
    )
    assert oversized_research_request.status_code == 413

    remote = TestClient(app, client=("198.51.100.8", 50000))
    denied_remote = remote.get("/v1/workflow/runs", headers={"X-Showcase-Token": TOKEN})
    assert denied_remote.status_code == 403

    oversized = client.post(
        "/v1/workflow/documents",
        headers={
            "X-Showcase-Token": TOKEN,
            "Content-Type": "application/pdf",
            "X-Filename": "large.pdf",
        },
        content=b"x" * (10 * 1024 * 1024 + 1),
    )
    assert oversized.status_code == 413


def test_run_listing_is_empty_when_no_local_data_or_saved_runs_exist(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SCIENTRA_SHOWCASE_TOKEN", TOKEN)
    monkeypatch.delenv("SCIENTRA_WORKFLOW_DATA_DIR", raising=False)
    monkeypatch.setenv("SCIENTRA_WORKFLOW_RUNS_ROOT", str(tmp_path / "empty-runs"))
    client = TestClient(app, client=("127.0.0.1", 50000))

    response = client.get("/v1/workflow/runs", headers={"X-Showcase-Token": TOKEN})

    assert response.status_code == 200
    assert response.json() == {"runs": [], "invalid_artifact_count": 0}


def test_empty_success_and_cancelled_saved_artifacts_remain_distinct(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    run_root = tmp_path / "research-runs"
    artifacts = {
        "synthetic-empty-success": "partial_no_supported_findings",
        "synthetic-cancelled": "cancelled",
    }
    for run_id, status in artifacts.items():
        run_directory = run_root / run_id
        run_directory.mkdir(parents=True)
        (run_directory / "result.json").write_text(
            json.dumps(
                {
                    "mode": "offline_replay",
                    "status": status,
                    "product_plan": {},
                    "accepted": [],
                    "withheld": [],
                    "limitations": ["Synthetic state fixture; no researcher data is included."],
                }
            ),
            encoding="utf-8",
        )
        (run_directory / "events.jsonl").write_text("", encoding="utf-8")

    listing = client.get("/v1/workflow/runs", headers={"X-Showcase-Token": TOKEN})
    assert listing.status_code == 200
    rows = {row["run_id"]: row for row in listing.json()["runs"]}
    assert rows["synthetic-empty-success"]["status"] == "partial_no_supported_findings"
    assert rows["synthetic-cancelled"]["status"] == "cancelled"

    for run_id, expected_status in artifacts.items():
        detail = client.get(
            f"/v1/workflow/runs/{run_id}",
            headers={"X-Showcase-Token": TOKEN},
        )
        assert detail.status_code == 200
        payload = detail.json()
        assert payload["run_status"] == expected_status
        assert payload["opportunities"] == []
        assert payload["validation"]["captured"] == []
        assert payload["limitations"] == [
            "Synthetic state fixture; no researcher data is included."
        ]
