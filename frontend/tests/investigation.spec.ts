import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

const documentId = "a".repeat(64);
const runId = "investigation-e2e-01";

const uploaded = {
  run_id: runId,
  kind: "investigation",
  status: "uploaded",
  manufacturer: "Example Instruments",
  family: "Atlas Series",
  created_at: "2026-11-29T10:00:00Z",
  request: { limits: { max_candidates: 5, max_model_attempts: 12, max_searches: 8, max_source_fetches: 12 } },
};

const interpreted = {
  assignments: [{
    manufacturer: "Example Instruments",
    product_family: "Atlas Series",
    instrument_category: "X-ray diffractometer",
    publication_queries: ["powder diffraction experimental methods"],
    institution_queries: ["powder diffraction laboratory research India"],
  }],
  assignment_texts: ["Provisional assignment backed by the uploaded brochure quote."],
  coverage: { included_pages: 1, total_pages: 1 },
  model_usage: { attempted_turns: 1, input_tokens: 1800, output_tokens: 320 },
};

const completed = {
  ...uploaded,
  mode: "owner_authorized_investigation",
  status: "completed",
  interpretation_started: true,
  research_started: true,
  interpretation: interpreted,
  progress: [
    { stage: "product_interpretation", status: "completed", message: "Assignment reviewed against the uploaded brochure." },
    { stage: "research_running", status: "completed", message: "Research completed and candidates independently checked." },
  ],
  research_result: {
    mode: "synthetic_ui_test",
    candidates: [
      {
        lead_id: "lead-supported",
        name: "Dr Example",
        institution: "Example Institute",
        disposition: "supported_scientific_candidate",
        rationale: "The source describes current powder diffraction research.",
        researcher_identity: "Supported by an official profile.",
        scientific_relevance: "The documented method is relevant.",
        publication_affiliation: "Example Institute, 2025 paper.",
        current_affiliation_assessment: "Current profile confirms the role.",
        research_currency: "Recent publication in 2025.",
        technical_compatibility: "Research fit only; setup is unconfirmed.",
        commercial_demand: "Unknown",
        commercial_qualification: "No equipment purchase requirement is confirmed.",
        independent_followup_attempts: 3,
        independent_followup_source_ids: ["source-followup-1", "source-followup-2"],
        independent_direct_document_count: 2,
        supported_direct_document_count: 1,
        independent_validation_satisfied: true,
        evidence_attribution: {
          publication_authorship: "publication_byline_supported",
          study_method: "study_level_only",
          individual_instrument_operation: "unknown",
        },
        claims: [{ kind: "publication", statement: "Reports powder diffraction research.", citation: { source_id: "source-1", quote: "The group reports powder diffraction research." }, source_date: "2025-04-01" }],
        review: { rationale: "Identity and source fit were checked.", claim_verdicts: ["supported"] },
      },
      {
        lead_id: "lead-rejected",
        name: "Dr Other",
        institution: "Other Institute",
        disposition: "rejected",
        rationale: "The retrieved record is unrelated.",
      },
    ],
    source_evidence: { "source-1": { url: "https://example.edu/lab", locator: "Research page, paragraph 2", retrieved_at: "2026-11-29T10:10:00Z", route: "institution_site", original_sha256: "f".repeat(64), retained_sha256: "a".repeat(64) } },
    web_attempts: 7,
    model_usage: { attempted_turns: 4, input_tokens: 6200, output_tokens: 910 },
  },
  persistence: { run_id: runId, status: "recorded", record_sha256: "b".repeat(64), journal_head_sha256: "c".repeat(64), candidate_count: 2, claim_count: 1, evidence_count: 1, identity_conflict_lead_ids: ["lead-conflict"], replayed: false },
};

test("uploaded brochures create a retry-safe investigation, recover from blocked authorization, and export reviewed results", async ({ page }) => {
  const createBodies: Record<string, unknown>[] = [];
  let createAttempts = 0;
  let actionAttempts = 0;
  let interpretationPolls = 0;
  let researchPolls = 0;

  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [] } });
  });
  await page.route("**/api/workflow/documents", async (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().headers()["content-type"]).toBe("application/pdf");
    await route.fulfill({ json: {
      document_id: documentId,
      filename: "example-brochure.pdf",
      sha256: documentId,
      page_count: 1,
      extraction_status: "complete",
    } });
  });
  await page.route("**/api/workflow/investigations", async (route) => {
    const request = route.request();
    expect(request.method()).toBe("POST");
    createBodies.push(request.postDataJSON() as Record<string, unknown>);
    createAttempts += 1;
    if (createAttempts === 1) {
      await route.fulfill({ status: 503, json: { error: { message: "Temporary local service interruption." } } });
      return;
    }
    await route.fulfill({ status: 201, json: uploaded });
  });
  await page.route(`**/api/workflow/investigations/${runId}/actions`, async (route) => {
    actionAttempts += 1;
    const action = route.request().postDataJSON() as Record<string, unknown>;
    if (action.action === "interpret" && actionAttempts === 1) {
      await route.fulfill({ json: {
        ...uploaded,
        status: "blocked",
        blocker: "Owner authorization is missing for interpretation.",
        pending_step: "interpret",
      } });
      return;
    }
    if (action.action === "interpret") {
      await route.fulfill({ json: {
        ...uploaded,
        status: "product_interpretation",
        interpretation_started: true,
        pending_step: "interpret",
      } });
      return;
    }
    expect(action).toEqual({ action: "research", assignment_index: 0 });
    await route.fulfill({ json: {
      ...uploaded,
      status: "research_running",
      interpretation_started: true,
      research_started: true,
      interpretation: interpreted,
      pending_step: "research",
    } });
  });
  await page.route(`**/api/workflow/runs/${runId}`, async (route) => {
    if (actionAttempts === 2) {
      interpretationPolls += 1;
      await route.fulfill({ json: interpretationPolls === 1
        ? { ...uploaded, status: "product_interpretation", interpretation_started: true, pending_step: "interpret" }
        : { ...uploaded, status: "assignment_generated", interpretation_started: true, interpretation: interpreted, pending_step: "research" } });
      return;
    }
    if (actionAttempts >= 3) {
      researchPolls += 1;
      await route.fulfill({ json: researchPolls === 1
        ? { ...uploaded, status: "research_running", interpretation_started: true, research_started: true, interpretation: interpreted, pending_step: "research" }
        : completed });
      return;
    }
    await route.fulfill({ json: uploaded });
  });

  await page.goto("/workflow");
  await page.getByRole("button", { name: "New research" }).click();
  await page.locator("#product-documents").setInputFiles({
    name: "example-brochure.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 synthetic UI fixture only"),
  });
  await page.getByRole("button", { name: "Upload and inspect" }).click();
  await expect(page.getByText("example-brochure.pdf", { exact: true })).toBeVisible();
  await page.getByLabel("Create a new attempt for these same inputs").check();
  await page.getByRole("button", { name: "Create investigation" }).click();
  await expect(page.getByText("Temporary local service interruption.", { exact: true })).toBeVisible();
  const failedNonce = createBodies[0].attempt_nonce;
  expect(failedNonce).toMatch(/^[0-9a-f-]{36}$/i);
  await page.getByRole("button", { name: "Create investigation" }).click();
  await expect(page.getByRole("heading", { name: "Atlas Series" })).toBeVisible();
  expect(createBodies).toHaveLength(2);
  expect(createBodies[1].attempt_nonce).toBe(failedNonce);
  expect(createBodies[1].document_ids).toEqual([documentId]);

  await page.getByRole("button", { name: "Generate cited assignment" }).click();
  await expect(page.getByText("Owner authorization is missing for interpretation.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Generate cited assignment" })).toBeEnabled();
  await page.getByRole("button", { name: "Generate cited assignment" }).click();
  await expect(page.getByText("Provisional assignment backed by the uploaded brochure quote.")).toBeVisible({ timeout: 8_000 });
  await expect(page.getByRole("button", { name: "Approve assignment and start research" })).toBeVisible();
  expect(interpretationPolls).toBeGreaterThanOrEqual(2);

  await page.getByRole("button", { name: "Approve assignment and start research" }).click();
  await expect(page.getByRole("heading", { name: "Dr Example", exact: true })).toBeVisible({ timeout: 8_000 });
  await expect(page.getByRole("heading", { name: "Dr Other", exact: true })).toBeVisible();
  await expect(page.getByText("Synthetic test fixture")).toBeVisible();
  await expect(page.getByText(/Publication authorship: publication byline supported\. Study method: study level only\. Individual instrument operation: unknown\./)).toBeVisible();
  const exampleCard = page.getByRole("heading", { name: "Dr Example", exact: true }).locator("xpath=ancestor::article");
  await expect(exampleCard.getByText("Independent follow-up attempts").locator("..")).toContainText("3");
  await expect(exampleCard.getByText("Independent follow-up source IDs").locator("..")).toContainText("source-followup-1, source-followup-2");
  await expect(exampleCard.getByText("Independent direct documents").locator("..")).toContainText("2");
  await expect(exampleCard.getByText("Independent validation gate").locator("..")).toContainText("Satisfied");
  await expect(page.getByText("PostgreSQL receipt status").locator("..")).toContainText("recorded");
  await expect(page.getByText("Receipt claims").locator("..")).toContainText("1");
  await expect(page.getByText("Persistence replay").locator("..")).toContainText("No");
  await expect(page.getByText("Identity conflict candidate IDs").locator("..")).toContainText("lead-conflict");
  expect(researchPolls).toBeGreaterThanOrEqual(2);
  await expect(page.getByText("Model turns").nth(0).locator(".." )).toContainText("1");
  await expect(page.getByText("Research web attempts").locator(".." )).toContainText("7");
  await page.getByText("Review evidence (1)").click();
  await expect(page.getByRole("link", { name: "Open original source" })).toHaveAttribute("href", "https://example.edu/lab");
  await page.screenshot({ path: "/tmp/scientra-synthetic-investigation.png", fullPage: true });

  await page.getByLabel("Search findings").fill("Dr Example");
  await page.getByLabel("Decision").selectOption("supported_scientific_candidate");
  await expect(page.getByText("1 of 2 candidates")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Dr Other", exact: true })).toHaveCount(0);

  const downloadEvent = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export research report" }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe(`scientra-${runId}-report.md`);
  const downloadPath = await download.path();
  expect(downloadPath).toBeTruthy();
  const markdown = await readFile(downloadPath!, "utf8");
  expect(markdown).toContain("# Scientra research report · Atlas Series");
  expect(markdown).toContain("- Mode: synthetic ui test");
  expect(markdown).toContain("Dr Example · Example Institute");
  expect(markdown).toContain("- Publication authorship: publication byline supported");
  expect(markdown).toContain("- Study method attribution: study level only");
  expect(markdown).toContain("- Individual instrument operation: unknown");
  expect(markdown).toContain("https://example.edu/lab");
  expect(markdown).toContain("purchase requirement is confirmed");
  expect(markdown).toContain("## PostgreSQL persistence receipt");
  expect(markdown).toContain(`- Receipt run ID: ${runId}`);
  expect(markdown).toContain("- Claim count: 1");
  expect(markdown).toContain("- Replayed: No");
  expect(markdown).toContain("- Independent follow-up attempts: 3");
  expect(markdown).toContain("- Independent follow-up source IDs: source-followup-1, source-followup-2");
  expect(markdown).toContain("- Independent validation gate: Satisfied");
});

test("default investigation submission keeps stable duplicate semantics without a nonce", async ({ page }) => {
  let submitted: Record<string, unknown> | undefined;
  await page.route("**/api/workflow/runs", async (route) => route.fulfill({ json: { runs: [] } }));
  await page.route("**/api/workflow/documents", async (route) => route.fulfill({ json: {
    document_id: documentId,
    filename: "example-brochure.pdf",
    sha256: documentId,
    page_count: 1,
    extraction_status: "complete",
  } }));
  await page.route("**/api/workflow/investigations", async (route) => {
    submitted = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({ status: 201, json: uploaded });
  });
  await page.goto("/workflow");
  await page.getByRole("button", { name: "New research" }).click();
  await page.locator("#product-documents").setInputFiles({ name: "example-brochure.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4 fixture") });
  await page.getByRole("button", { name: "Upload and inspect" }).click();
  await page.getByRole("button", { name: "Create investigation" }).click();
  expect(submitted).toBeDefined();
  expect(submitted).not.toHaveProperty("attempt_nonce");
});

test("a blocked investigation exports the stop reason and captures without candidate claims", async ({ page }) => {
  const blocked = {
    ...completed,
    status: "blocked",
    research_result: {
      ...completed.research_result,
      blocked_stage: "adaptive_research",
      error_type: "AppServerProtocolError",
      error_category: "invalid_typed_research_plan",
      candidates: [],
    },
  };
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [blocked] } });
  });
  await page.route(`**/api/workflow/runs/${runId}`, async (route) => {
    await route.fulfill({ json: blocked });
  });

  await page.goto("/workflow");
  await expect(page.getByText(/Engine stopped during adaptive research.*invalid typed research plan/)).toBeVisible();
  await expect(page.getByText("No candidate findings were recorded.")).toBeVisible();
  await expect(page.getByRole("status")).toContainText("2 candidates not shown in the returned result lanes");
  await page.getByText("Captured sources (1)").click();
  await expect(page.getByRole("link", { name: "https://example.edu/lab" })).toBeVisible();
  await expect(page.getByText(/Original SHA-256 f{64}/)).toBeVisible();
  await expect(page.getByText(/retained-text SHA-256 a{64}/)).toBeVisible();
  const downloadEvent = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export research report" }).click();
  const report = await readFile((await (await downloadEvent).path())!, "utf8");
  expect(report).toContain("Stopped during: adaptive research");
  expect(report).toContain("Recorded failure: invalid typed research plan");
  expect(report).toContain("No candidate rows were recorded.");
  expect(report).toContain("These captures contain no validated candidate claims.");
  expect(report).toContain("https://example.edu/lab");
  expect(report).toContain("Persisted candidates omitted from result lanes: 2 (review status unavailable)");
  expect(report).toContain(`Original SHA-256: ${"f".repeat(64)}`);
  expect(report).toContain(`retained-text SHA-256: ${"a".repeat(64)}`);
});

test("saved report exports the selected assignment and flags same-study rows without merging them", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const assignmentRunId = "investigation-e2e-assignment-export";
  const publicationTitle = "Nickel Thin Films Synthesized by Electron Beam Evaporation";
  const publicationDoi = "10.56042/ijpap.v63i7.17311";
  const assignmentQuote = "The Fission source enables magnetron sputtering of metal films.";
  const assignmentText = [
    "Assignment status: provisional Luna interpretation.",
    `Magnetron sputtering — optional; ${assignmentQuote}`,
    "Configuration dependency: Availability for a specific configuration needs confirmation.",
    "Publication-first queries:",
    "- magnetron sputtering experimental methods",
    "Institution/lab-first queries:",
    "- magnetron sputtering laboratory research India",
  ].join("\n");
  const sameStudyCandidate = (leadId: string, disposition: string) => ({
    lead_id: leadId,
    name: "Minakshi",
    institution: "Guru Jambheshwar University of Science & Technology",
    disposition,
    claims: [{
      kind: "research_identity",
      statement: "Minakshi is listed as an author of this article.",
      publication: { title: publicationTitle, doi: publicationDoi },
      citation: { source_id: "source-1", quote: `${publicationTitle} Minakshi DOI ${publicationDoi}` },
    }],
    review: { rationale: "Current role remains unresolved.", claim_verdicts: ["supported"] },
  });
  const savedRun = {
    ...completed,
    run_id: assignmentRunId,
    family: "HEX Series",
    manufacturer: "Korvus Technology",
    assignment_index: 0,
    interpretation: {
      assignments: [{
        manufacturer: "Korvus Technology",
        product_family: "HEX Series",
        instrument_category: "Thin film deposition systems",
        publication_queries: ["magnetron sputtering experimental methods"],
        institution_queries: ["magnetron sputtering laboratory research India"],
      }],
      assignment_texts: [assignmentText],
      warnings: ["The assignment has partial brochure coverage; omitted source-listed topics remain unassessed."],
      coverage: { included_pages: 15, total_pages: 15 },
    },
    research_result: {
      ...completed.research_result,
      candidates: [
        sameStudyCandidate("minakshi-unresolved-a", "unresolved"),
        sameStudyCandidate("minakshi-unresolved-b", "unresolved"),
        sameStudyCandidate("minakshi-provisional", "provisional"),
      ],
    },
    persistence: { record_sha256: "d".repeat(64), journal_head_sha256: "e".repeat(64), candidate_count: 3 },
  };
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [savedRun] } });
  });
  await page.route(`**/api/workflow/runs/${assignmentRunId}`, async (route) => {
    await route.fulfill({ json: savedRun });
  });

  await page.goto("/workflow");
  await expect(page.getByText("15 of 15", { exact: false })).toBeVisible();
  await expect(page.getByText("The assignment has partial brochure coverage; omitted source-listed topics remain unassessed.")).toBeVisible();
  await expect(page.getByText(assignmentQuote)).toBeVisible();
  await expect(page.locator("pre")).toContainText("magnetron sputtering experimental methods");
  await expect(page.locator("pre")).toContainText("magnetron sputtering laboratory research India");
  await expect(page.getByText("3 of 3 candidates", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Minakshi", exact: true })).toHaveCount(3);
  const viewport = await page.evaluate(() => ({
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
  }));
  expect(viewport.scrollWidth).toBeLessThanOrEqual(viewport.clientWidth);
  const groupingNotices = page.getByRole("note").filter({ hasText: "This groups same-study evidence only; it does not resolve researcher identity." });
  await expect(groupingNotices).toHaveCount(3);
  await expect(groupingNotices.first()).toContainText("3 rows share the displayed author token “Minakshi”");

  const downloadEvent = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export research report" }).click();
  const download = await downloadEvent;
  const markdown = await readFile((await download.path())!, "utf8");
  expect(markdown).toContain("## Cited research assignment");
  expect(markdown).toContain("Brochure pages included: 15 of 15");
  expect(markdown).toContain("Assignment warning: The assignment has partial brochure coverage");
  expect(markdown).toContain(assignmentQuote);
  expect(markdown).toContain("Availability for a specific configuration needs confirmation.");
  expect(markdown).toContain("magnetron sputtering experimental methods");
  expect(markdown).toContain("magnetron sputtering laboratory research India");
  expect(markdown).toContain("Same-study record grouping: 3 rows share the displayed author token");
  expect(markdown).toContain("This groups same-study evidence only; it does not resolve researcher identity.");
});

test("assignment warnings require acknowledgment while required coverage blockers disable research", async ({ page }) => {
  const warnedRun = {
    ...uploaded,
    status: "assignment_generated",
    assignment_index: 0,
    interpretation: {
      ...interpreted,
      warnings: ["Some brochure pages have no extracted text and could not be interpreted."],
    },
  };
  let current: Record<string, unknown> = warnedRun;
  let postedAction: Record<string, unknown> | undefined;
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [current] } });
  });
  await page.route(`**/api/workflow/runs/${runId}`, async (route) => {
    await route.fulfill({ json: current });
  });
  await page.route(`**/api/workflow/investigations/${runId}/actions`, async (route) => {
    postedAction = route.request().postDataJSON() as Record<string, unknown>;
    current = {
      ...current,
      status: "research_running",
      research_started: true,
      pending_step: "research",
    };
    await route.fulfill({ json: current });
  });

  await page.goto("/workflow");
  const researchButton = page.getByRole("button", { name: "Approve assignment and start research" });
  await expect(researchButton).toBeDisabled();
  await page.getByRole("checkbox").check();
  await expect(researchButton).toBeEnabled();
  await researchButton.click();
  await expect.poll(() => postedAction).toEqual({
    action: "research",
    assignment_index: 0,
    acknowledge_assignment_warnings: true,
  });

  const blockedRun = {
    ...warnedRun,
    interpretation: {
      ...interpreted,
      coverage_blockers: ["Required magnetron sputtering method coverage is unresolved."],
    },
  };
  await page.unroute(`**/api/workflow/investigations/${runId}/actions`);
  await page.unroute("**/api/workflow/runs");
  await page.unroute(`**/api/workflow/runs/${runId}`);
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [blockedRun] } });
  });
  await page.route(`**/api/workflow/runs/${runId}`, async (route) => {
    await route.fulfill({ json: blockedRun });
  });
  await page.reload();
  await expect(page.getByText("Research is blocked until required product coverage gaps are resolved.", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve assignment and start research" })).toHaveCount(0);
});

test("saved runs without a family label wrap long run IDs inside the sidebar", async ({ page }) => {
  const longRunId = `investigation-${"a".repeat(64)}`;
  const runWithoutFamily = {
    ...uploaded,
    run_id: longRunId,
    family: undefined,
    status: "blocked",
    blocker: "A new owner authorization is required.",
    pending_step: "interpret",
  };
  await page.route("**/api/workflow/runs", async (route) => {
    await route.fulfill({ json: { runs: [runWithoutFamily] } });
  });
  await page.route(`**/api/workflow/runs/${longRunId}`, async (route) => {
    await route.fulfill({ json: runWithoutFamily });
  });

  await page.goto("/workflow");
  const runLabel = page.locator("aside").getByText(longRunId, { exact: true });
  await expect(runLabel).toBeVisible();
  const dimensions = await runLabel.evaluate((element) => ({
    clientWidth: element.clientWidth,
    scrollWidth: element.scrollWidth,
    height: element.getBoundingClientRect().height,
  }));
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth);
  expect(dimensions.height).toBeGreaterThan(16);
});
