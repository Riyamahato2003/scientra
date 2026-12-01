import { expect, test } from "@playwright/test";

const brochureText = "The instrument supports magnetron sputtering for coating research.";

const savedRun = {
  run_id: "saved-run-1",
  run_status: "partial_discovery",
  status: "partial_discovery",
  mode: "offline_replay",
  created_at: "2026-11-29T10:00:00Z",
  artifact_integrity: "verified_local_hash_chain",
  product: { manufacturer: "Example Instruments", family: "Coat 4", category: "thin-film deposition" },
  validation: {
    decision_source: "saved verification journal",
    independent_review_status: "model_review_only",
    captured: [],
    supported: [{
      candidate_id: "candidate-1",
      researcher: "Dr Example",
      institution: "Example University",
      status: "supported",
      reason: "Source-backed method and application review.",
      evidence: [{
        source_url: "https://example.edu/research",
        locator: "page 4",
        excerpt: "The group reports the experimental method.",
        retrieved_at: "2026-11-28T00:00:00Z",
      }],
      unknowns: ["Current role date is not reported."],
    }],
    rejected: [],
  },
  progress: [{ stage: "source_capture", status: "completed", message: "Saved source evidence was captured.", occurred_at: "2026-11-29T10:01:00Z" }],
  opportunities: [{
    finding_id: "finding-1",
    researcher: "Dr Example",
    institution: "Example University",
    publication: "An example method paper",
    publication_date: "2026-11-20",
    method: "magnetron sputtering",
    relevance: "potential_relevance",
    rationale: "The publication documents a relevant method.",
    qualification: { level: "unknown", explanation: "No direct demand evidence.", next_action: "Verify current research and equipment need." },
    evidence: [{
      source_url: "https://example.edu/research",
      locator: "page 4",
      excerpt: "The group reports the experimental method.",
      retrieved_at: "2026-11-28T00:00:00Z",
    }],
    unknowns: ["Current affiliation", "Existing equipment"],
  }],
  limitations: ["No human domain review is recorded."],
};

test("saved runs show only artifact-recorded validation states and export evidence", async ({ page }) => {
  await page.route("**/api/workflow/runs", async (route) => {
    expect(route.request().headers()["x-showcase-token"]).toBeUndefined();
    await route.fulfill({ json: { runs: [{
      run_id: "saved-run-1",
      run_status: "partial_discovery",
      manufacturer: "Example Instruments",
      family: "Coat 4",
      created_at: "2026-11-29T10:00:00Z",
    }] } });
  });
  await page.route("**/api/workflow/runs/saved-run-1", async (route) => {
    await route.fulfill({ json: savedRun });
  });

  await page.goto("/workflow");
  await expect(page.getByRole("heading", { name: "Research workspace" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Dr Example", exact: true })).toBeVisible();
  await expect(page.getByText("model review only")).toBeVisible();
  await expect(page.getByText("Current role date is not reported.")).toBeVisible();
  await expect(page.getByText("This state is not reported by the artifact.")).toHaveCount(2);
  await expect(page.getByText("No rows recorded for this state.")).toHaveCount(2);
  await expect(page.getByRole("link", { name: "Open original source" }).first()).toHaveAttribute("href", "https://example.edu/research");
  await expect(page.getByText("No human domain review is recorded.")).toBeVisible();

  const downloadEvent = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export saved report" }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe("scientra-saved-run-1-report.md");
});

test("local document-to-assignment flow records a blocked run request without live calls", async ({ page }) => {
  let runRows: Record<string, unknown>[] = [];
  const captured: { assignmentBody: Record<string, unknown> | null; runRequestBody: Record<string, unknown> | null } = {
    assignmentBody: null,
    runRequestBody: null,
  };

  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: runRows } });
  });
  await page.route("**/api/workflow/runs/blocked-run-1", async (route) => {
    await route.fulfill({ json: {
      run_id: "blocked-run-1",
      run_status: "blocked_authorization_required",
      validation: { decision_source: "request journal", independent_review_status: "not_started" },
      opportunities: [],
      progress: [{ stage: "authorization", status: "blocked", message: "No inference was started." }],
    } });
  });
  await page.route("**/api/workflow/documents", async (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().headers()["content-type"]).toBe("application/pdf");
    expect(route.request().headers()["x-showcase-token"]).toBeUndefined();
    await route.fulfill({ json: {
      document_id: "doc-1",
      filename: "example-brochure.pdf",
      sha256: "a".repeat(64),
      page_count: 1,
      extraction_status: "complete",
    } });
  });
  await page.route("**/api/workflow/documents/doc-1", async (route) => {
    await route.fulfill({ json: {
      document_id: "doc-1",
      filename: "example-brochure.pdf",
      sha256: "a".repeat(64),
      page_count: 1,
      extraction_status: "complete",
      pages: [{ page_number: 1, locator: "PDF page 1", text: brochureText }],
    } });
  });
  await page.route("**/api/workflow/assignments/preview", async (route) => {
    captured.assignmentBody = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({ json: {
      assignment_id: "assignment-1",
      status: "provisional",
      assignment_text: "Investigate researchers using source-documented magnetron sputtering applications.",
      cited_sources: [{ document_id: "doc-1", filename: "example-brochure.pdf", locator: "PDF page 1", excerpt: brochureText }],
      unknowns: ["Configuration-dependent capabilities need review."],
    } });
  });
  await page.route("**/api/workflow/research-runs", async (route) => {
    captured.runRequestBody = route.request().postDataJSON() as Record<string, unknown>;
    const created = {
      run_id: "blocked-run-1",
      run_status: "blocked_authorization_required",
      manufacturer: "Example Instruments",
      family: "Coat 4",
      created_at: "2026-11-29T11:00:00Z",
    };
    runRows = [created];
    await route.fulfill({ status: 201, json: {
      run_id: "blocked-run-1",
      status: "blocked_authorization_required",
      blocked_reason: "No fresh inference authorization is available.",
    } });
  });

  await page.goto("/workflow");
  await page.getByRole("button", { name: "New research" }).click();
  await page.locator("#product-documents").setInputFiles({
    name: "example-brochure.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 test-only document"),
  });
  await page.getByRole("button", { name: "Upload and inspect" }).click();
  await expect(page.getByText(/SHA-256 a{64}/)).toBeVisible();
  await page.getByRole("button", { name: "Inspect pages" }).click();
  await expect(page.getByText(brochureText)).toBeVisible();
  await page.getByRole("button", { name: "Add claim" }).click();

  const sourcePage = page.locator("pre", { hasText: brochureText });
  await sourcePage.evaluate((element) => {
    const node = element.firstChild;
    if (!node) throw new Error("Missing extracted page text");
    const index = node.textContent?.indexOf("magnetron sputtering for coating research") ?? -1;
    if (index < 0) throw new Error("Expected test excerpt was not present");
    const range = document.createRange();
    range.setStart(node, index);
    range.setEnd(node, index + "magnetron sputtering for coating research".length);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
  });
  await page.getByRole("button", { name: "Use selected excerpt for active claim" }).click();
  await page.getByLabel("Claim term").fill("magnetron sputtering");
  await page.getByLabel("Evidence status").selectOption("documented");
  await page.getByLabel("Manufacturer").fill("Example Instruments");
  await page.getByLabel("Product family or model").fill("Coat 4");
  await page.getByLabel("Instrument category").fill("thin-film deposition");
  await page.getByRole("button", { name: "Generate assignment preview" }).click();
  await expect(page.getByRole("heading", { name: "Assignment draft" })).toBeVisible();
  await expect(page.getByText("Configuration-dependent capabilities need review.")).toBeVisible();
  expect(captured.assignmentBody).not.toBeNull();
  const postedAssignment = captured.assignmentBody as Record<string, unknown>;
  expect(postedAssignment.product).toEqual({ manufacturer: "Example Instruments", family: "Coat 4", category: "thin-film deposition" });
  expect((postedAssignment.claims as Array<Record<string, unknown>>)[0]).toMatchObject({
    document_id: "doc-1",
    kind: "application",
    term: "magnetron sputtering",
    status: "documented",
    exact_quote: "magnetron sputtering for coating research",
    page_number: 1,
    locator: "PDF page 1",
  });

  await page.getByRole("button", { name: "Record blocked research request" }).click();
  await expect(page.getByText("Request status: blocked authorization required")).toBeVisible();
  await expect(page.getByText("No fresh inference authorization is available.")).toBeVisible();
  const postedRunRequest = captured.runRequestBody as Record<string, unknown>;
  expect(postedRunRequest.assignment_id).toBe("assignment-1");
  expect(postedRunRequest.limits).toMatchObject({ max_candidates: 5, max_searches: 4, max_source_fetches: 8, max_model_attempts: 6 });
  await page.getByRole("button", { name: "Saved runs", exact: true }).click();
  await expect(page.getByText("blocked-run-1")).toBeVisible();
});

test("empty saved-run index shows no substitute lead records", async ({ page }) => {
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [] } });
  });

  await page.goto("/workflow");
  await expect(page.getByText("0 recorded")).toBeVisible();
  await expect(page.getByText("No saved research artifacts were found.", { exact: false })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No run selected" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Dr Example" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Gouranga Maharana" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Evidence-backed opportunities" })).toHaveCount(0);
});

test("cancelled synthetic saved run remains empty and shows only recorded progress", async ({ page }) => {
  // Synthetic API artifact for cancelled-run UI coverage; it contains no candidate or lead rows.
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [{
      run_id: "cancelled-test-run",
      run_status: "cancelled",
      family: "Synthetic test product",
      created_at: "2026-11-29T12:00:00Z",
    }] } });
  });
  await page.route("**/api/workflow/runs/cancelled-test-run", async (route) => {
    await route.fulfill({ json: {
      run_id: "cancelled-test-run",
      run_status: "cancelled",
      status: "cancelled",
      mode: "synthetic_ui_test",
      product: { manufacturer: "Synthetic test manufacturer", family: "Synthetic test product", category: "test only" },
      validation: {
        decision_source: "synthetic UI test artifact",
        independent_review_status: "not_started",
        captured: [],
        supported: [],
        provisional: [],
        rejected: [],
        blocked: [],
        unknowns: ["Research was cancelled before discovery began."],
      },
      progress: [{ stage: "cancelled", status: "cancelled", message: "Cancelled before any candidate was captured.", occurred_at: "2026-11-29T12:01:00Z" }],
      opportunities: [],
      limitations: ["Synthetic UI test artifact; no research was performed."],
    } });
  });

  await page.goto("/workflow");
  await expect(page.getByText("cancelled-test-run")).toBeVisible();
  await expect(page.getByText("Cancelled before any candidate was captured.")).toBeVisible();
  await expect(page.getByText("No opportunity rows were recorded in this run artifact.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Synthetic test product", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Dr Example" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Gouranga Maharana" })).toHaveCount(0);
});

test("zero-claim assignment is explicit and the run request is blocked as incomplete", async ({ page }) => {
  let runRows: Record<string, unknown>[] = [];
  const captured: { assignmentBody: Record<string, unknown> | null } = { assignmentBody: null };

  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: runRows } });
  });
  await page.route("**/api/workflow/documents", async (route) => {
    await route.fulfill({ json: {
      document_id: "doc-incomplete-1",
      filename: "incomplete-test-brochure.pdf",
      sha256: "b".repeat(64),
      page_count: 1,
      extraction_status: "complete",
    } });
  });
  await page.route("**/api/workflow/assignments/preview", async (route) => {
    captured.assignmentBody = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({ json: {
      assignment_id: "assignment-incomplete-1",
      status: "draft_needs_source_terms",
      assignment_text: "No source-backed research terms were supplied.",
      cited_sources: [],
      unknowns: ["No source-backed research terms were supplied."],
    } });
  });
  await page.route("**/api/workflow/research-runs", async (route) => {
    const created = {
      run_id: "incomplete-run-1",
      run_status: "blocked_assignment_incomplete",
      manufacturer: "Synthetic test manufacturer",
      family: "Synthetic test product",
      created_at: "2026-11-29T12:10:00Z",
    };
    runRows = [created];
    await route.fulfill({ status: 201, json: {
      run_id: "incomplete-run-1",
      status: "blocked_assignment_incomplete",
      blocked_reason: "Add source-backed research terms before starting an investigation.",
    } });
  });

  await page.goto("/workflow");
  await page.getByRole("button", { name: "New research" }).click();
  await page.locator("#product-documents").setInputFiles({
    name: "incomplete-test-brochure.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 synthetic assignment test"),
  });
  await page.getByRole("button", { name: "Upload and inspect" }).click();
  await page.getByLabel("Manufacturer").fill("Synthetic test manufacturer");
  await page.getByLabel("Product family or model").fill("Synthetic test product");
  await page.getByLabel("Instrument category").fill("test only");

  await expect(page.getByRole("button", { name: "Create incomplete assignment" })).toBeEnabled();
  await page.getByRole("button", { name: "Create incomplete assignment" }).click();
  await expect(page.getByRole("status")).toContainText("Incomplete assignment");
  await expect(page.getByText("No source-backed research terms were supplied.").first()).toBeVisible();
  expect(captured.assignmentBody).not.toBeNull();
  expect((captured.assignmentBody as Record<string, unknown>).claims).toEqual([]);

  await page.getByRole("button", { name: "Record blocked research request" }).click();
  await expect(page.getByText("Request status: blocked assignment incomplete")).toBeVisible();
  await expect(page.getByText("Add source-backed research terms before starting an investigation.")).toBeVisible();
  await expect(page.getByText("incomplete-run-1")).toBeVisible();
});
