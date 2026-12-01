"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { InvestigationSetup, InvestigationWorkspace, type Investigation } from "./investigation-workspace";

type Evidence = {
  source_url?: string;
  locator?: string;
  excerpt?: string;
  retrieved_at?: string;
  source_date?: string | null;
};

type RunSummary = {
  run_id: string;
  kind?: string;
  status?: string;
  run_status?: string;
  mode?: string;
  manufacturer?: string | null;
  family?: string | null;
  created_at?: string;
  artifact_integrity?: string;
};

type Opportunity = {
  finding_id: string;
  researcher?: string;
  institution?: string;
  publication?: string | null;
  publication_date?: string | null;
  method?: string;
  relevance?: string;
  rationale?: string;
  qualification?: {
    level?: string;
    explanation?: string;
    next_action?: string;
  };
  evidence?: Evidence[];
  product_evidence?: Evidence;
  unknowns?: string[];
};

type ValidationDecision = {
  candidate_id?: string;
  researcher?: string;
  institution?: string;
  status?: string;
  reason?: string;
  dimensions?: Record<string, string | { status?: string; reason?: string }>;
  evidence?: Evidence[];
  unknowns?: string[];
};

type ValidationSummary = {
  captured?: ValidationDecision[];
  supported?: ValidationDecision[];
  provisional?: ValidationDecision[];
  rejected?: ValidationDecision[];
  blocked?: ValidationDecision[];
  independent_review_status?: string;
  decision_source?: string;
  unknowns?: string[];
};

type ProgressEvent = {
  stage?: string;
  status?: string;
  message?: string;
  occurred_at?: string;
};

type RunDetail = RunSummary & {
  mode?: string;
  run_status?: string;
  product?: { manufacturer?: string | null; family?: string | null; category?: string };
  opportunities?: Opportunity[];
  validation?: ValidationSummary;
  progress?: ProgressEvent[];
  limitations?: string[];
  counts?: { researchers?: number; accounts?: number; qualified?: number; withheld?: number };
};

type UploadedDocument = {
  document_id: string;
  filename: string;
  sha256?: string;
  page_count?: number | null;
  extraction_status?: string;
  retrieved_at?: string;
};

type DocumentPage = { page_number: number; locator?: string; text: string };
type DocumentDetail = UploadedDocument & { pages: DocumentPage[] };
type ClaimDraft = {
  id: string;
  document_id: string;
  kind: "capability" | "method" | "application" | "material" | "experiment";
  term: string;
  field: string;
  status: "documented" | "optional" | "unknown" | "excluded" | "disputed";
  quote: string;
  page_number: number;
  locator: string;
  configuration_dependency: string;
};

type Citation = {
  document_id?: string;
  filename?: string;
  locator?: string;
  excerpt?: string;
  retrieved_at?: string;
};

type Assignment = {
  assignment_id: string;
  status?: string;
  assignment_text: string;
  cited_sources?: Citation[];
  unknowns?: string[];
};

const MAX_FILES = 5;
const MAX_FILE_BYTES = 10 * 1024 * 1024;
const validationGroups = [
  ["captured", "Captured candidates"],
  ["supported", "Supported findings"],
  ["provisional", "Provisional findings"],
  ["rejected", "Rejected findings"],
  ["blocked", "Blocked findings"],
] as const;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function messageFrom(payload: unknown): string {
  if (isRecord(payload) && isRecord(payload.error) && typeof payload.error.message === "string") {
    return payload.error.message;
  }
  return "The local workflow request failed.";
}

function clean(value: unknown): string {
  return typeof value === "string" && value.trim() ? value : "Not reported";
}

function dateLabel(value?: string | null): string {
  if (!value) return "Date not reported";
  return value.slice(0, 10);
}

function safeHttpUrl(value?: string): string | null {
  if (!value) return null;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function formatStatus(value?: string): string {
  return clean(value).replaceAll("_", " ");
}

function makeReport(run: RunDetail): string {
  const title = run.product?.family ?? run.family ?? "Saved research run";
  const lines = [
    `# Scientra research report — ${title}`,
    "",
    `- Run ID: ${run.run_id}`,
    `- Status: ${formatStatus(run.run_status ?? run.status)}`,
    `- Mode: ${clean(run.mode)}`,
    `- Manufacturer: ${clean(run.product?.manufacturer ?? run.manufacturer)}`,
    `- Artifact integrity: ${clean(run.artifact_integrity)}`,
    `- Created: ${clean(run.created_at)}`,
    "",
    "## Validation record",
    `- Decision source: ${clean(run.validation?.decision_source)}`,
    `- Independent review status: ${clean(run.validation?.independent_review_status)}`,
    "",
    "Decision counts below are included only when the saved artifact contains that state.",
  ];

  for (const [key, label] of validationGroups) {
    const rows = run.validation?.[key];
    if (!Array.isArray(rows)) continue;
    lines.push("", `### ${label} (${rows.length})`);
    for (const row of rows) {
      lines.push("", `#### ${row.researcher ?? row.candidate_id ?? "Candidate"}`);
      if (row.institution) lines.push(`- Institution: ${row.institution}`);
      if (row.status) lines.push(`- Status: ${row.status}`);
      if (row.reason) lines.push(`- Review reason: ${row.reason}`);
      for (const unknown of row.unknowns ?? []) lines.push(`- Unknown: ${unknown}`);
      for (const evidence of row.evidence ?? []) {
        lines.push(`- Evidence: ${evidence.source_url ?? "Source URL unavailable"} (${evidence.locator ?? "locator not reported"})`);
        if (evidence.excerpt) lines.push(`  - Excerpt: ${evidence.excerpt}`);
      }
    }
  }

  lines.push("", "## Evidence-backed opportunities");
  for (const opportunity of run.opportunities ?? []) {
    lines.push(
      "",
      `### ${opportunity.researcher ?? "Researcher not reported"}`,
      `- Institution: ${clean(opportunity.institution)}`,
      `- Publication: ${clean(opportunity.publication)}`,
      `- Research date: ${dateLabel(opportunity.publication_date)}`,
      `- Method: ${clean(opportunity.method)}`,
      `- Qualification: ${clean(opportunity.qualification?.level)}`,
      `- Qualification basis: ${clean(opportunity.qualification?.explanation)}`,
      `- Next action: ${clean(opportunity.qualification?.next_action)}`,
      `- Unknowns: ${(opportunity.unknowns ?? []).join("; ") || "Not reported"}`,
    );
    for (const evidence of opportunity.evidence ?? []) {
      lines.push(`- Evidence: ${evidence.source_url ?? "Source URL unavailable"} (${evidence.locator ?? "locator not reported"}; retrieved ${dateLabel(evidence.retrieved_at)})`);
      if (evidence.excerpt) lines.push(`  - Excerpt: ${evidence.excerpt}`);
    }
  }

  lines.push(
    "",
    "## Limitations",
    "This export reflects saved run artifacts. Model review is not qualified human domain review. Scientific relevance does not establish equipment demand, purchase intent, or L6 sales qualification.",
    ...(run.limitations ?? []).map((limitation) => `- ${limitation}`),
    "",
  );
  return lines.join("\n");
}

function downloadReport(run: RunDetail) {
  const blob = new Blob([makeReport(run)], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `scientra-${run.run_id}-report.md`;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

function EvidenceCard({ evidence }: { evidence: Evidence }) {
  const href = safeHttpUrl(evidence.source_url);
  return (
    <article className="mt-3 rounded-lg border border-slate-200 bg-white p-4">
      {href ? (
        <a href={href} target="_blank" rel="noopener noreferrer" className="break-all text-sm font-medium text-teal-800 underline">
          Open original source
        </a>
      ) : (
        <p className="text-sm text-slate-500">Source link unavailable</p>
      )}
      <p className="mt-1 text-xs text-slate-500">
        {clean(evidence.locator)} · source date {dateLabel(evidence.source_date)} · retrieved {dateLabel(evidence.retrieved_at)}
      </p>
      {evidence.excerpt && <blockquote className="mt-3 border-l-2 border-teal-700 pl-3 text-sm leading-6 text-slate-700">{evidence.excerpt}</blockquote>}
    </article>
  );
}

function ValidationPanel({ validation }: { validation?: ValidationSummary }) {
  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-lg font-semibold">Independent validation record</h3>
          <p className="mt-1 max-w-3xl text-sm text-slate-600">Rows below come from the saved research artifact. A model review is separate from qualified human domain review.</p>
        </div>
        <span className="rounded-full border border-slate-300 bg-slate-50 px-3 py-1 text-xs text-slate-700">{clean(validation?.decision_source)}</span>
      </div>
      <dl className="mt-4 grid gap-3 rounded-lg bg-slate-50 p-4 text-sm sm:grid-cols-2">
        <div><dt className="text-xs uppercase tracking-wide text-slate-500">Independent review</dt><dd className="mt-1 font-medium">{formatStatus(validation?.independent_review_status)}</dd></div>
        <div><dt className="text-xs uppercase tracking-wide text-slate-500">Unresolved information</dt><dd className="mt-1 font-medium">{validation?.unknowns?.length ?? "Not reported"}</dd></div>
      </dl>
      <div className="mt-4 grid gap-3 lg:grid-cols-2">
        {validationGroups.map(([key, title]) => {
          const rows = validation?.[key];
          return (
            <section key={key} className="rounded-lg border border-slate-200 p-4">
              <h4 className="font-semibold">{title}</h4>
              {Array.isArray(rows) ? (
                rows.length ? (
                  <>
                    <p className="mt-1 text-xs text-slate-500">{rows.length} row{rows.length === 1 ? "" : "s"} recorded</p>
                    <div className="mt-3 space-y-3">
                      {rows.map((row, index) => (
                        <article key={row.candidate_id ?? `${key}-${index}`} className="rounded-md bg-slate-50 p-3 text-sm">
                          <p className="font-medium">{row.researcher ?? row.candidate_id ?? "Candidate not named in artifact"}</p>
                          <p className="mt-1 text-slate-600">{row.institution ?? "Institution not reported"}</p>
                          {row.reason && <p className="mt-2">{row.reason}</p>}
                          {row.dimensions && <dl className="mt-3 grid gap-x-3 gap-y-2 border-t border-slate-200 pt-3 sm:grid-cols-2">{Object.entries(row.dimensions).map(([name, value]) => <div key={name}><dt className="text-xs capitalize text-slate-500">{name.replaceAll("_", " ")}</dt><dd className="mt-0.5">{typeof value === "string" ? value : [value.status, value.reason].filter(Boolean).join(" · ") || "Not reported"}</dd></div>)}</dl>}
                          {!!row.unknowns?.length && <p className="mt-2 text-amber-800">Unknown: {row.unknowns.join("; ")}</p>}
                          {(row.evidence ?? []).map((item, evidenceIndex) => <EvidenceCard key={`${key}-${index}-e${evidenceIndex}`} evidence={item} />)}
                        </article>
                      ))}
                    </div>
                  </>
                ) : <p className="mt-2 text-sm text-slate-500">No rows recorded for this state.</p>
              ) : <p className="mt-2 text-sm text-slate-500">This state is not reported by the artifact.</p>}
            </section>
          );
        })}
      </div>
    </section>
  );
}

export default function WorkflowClient() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [run, setRun] = useState<RunDetail | null>(null);
  const [runsLoading, setRunsLoading] = useState(true);
  const [runLoading, setRunLoading] = useState(false);
  const [error, setError] = useState("");
  const [view, setView] = useState<"runs" | "new">("runs");

  const [files, setFiles] = useState<File[]>([]);
  const [documents, setDocuments] = useState<UploadedDocument[]>([]);
  const [documentDetails, setDocumentDetails] = useState<Record<string, { loading: boolean; detail?: DocumentDetail; error?: string }>>({});
  const [selectedDocumentIds, setSelectedDocumentIds] = useState<string[]>([]);
  const [manufacturer, setManufacturer] = useState("");
  const [family, setFamily] = useState("");
  const [category, setCategory] = useState("");
  const [claims, setClaims] = useState<ClaimDraft[]>([]);
  const [activeClaimId, setActiveClaimId] = useState("");
  const [assignment, setAssignment] = useState<Assignment | null>(null);
  const [requestResult, setRequestResult] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState<"upload" | "preview" | "request" | "">("");
  const [limits, setLimits] = useState({ max_candidates: 5, max_searches: 4, max_source_fetches: 8, max_model_attempts: 6 });

  const selectedSummary = useMemo(() => runs.find((item) => item.run_id === selectedRunId), [runs, selectedRunId]);

  const updateInvestigation = useCallback((investigation: Investigation) => {
    setRuns((current) => {
      const { run_id, kind, status, manufacturer, family, created_at } = investigation;
      const summary = { run_id, kind, status, manufacturer, family, created_at };
      return current.some((item) => item.run_id === run_id)
        ? current.map((item) => item.run_id === run_id ? { ...item, ...summary } : item)
        : [summary, ...current];
    });
  }, []);

  const refreshRuns = useCallback(async (chooseLatest = false) => {
    setRunsLoading(true);
    setError("");
    try {
      const response = await fetch("/api/workflow/runs", { cache: "no-store" });
      const payload: unknown = await response.json();
      if (!response.ok) throw new Error(messageFrom(payload));
      if (!isRecord(payload) || !Array.isArray(payload.runs)) throw new Error("The local service returned an invalid run list.");
      const items = payload.runs.filter((item): item is RunSummary => isRecord(item) && typeof item.run_id === "string");
      setRuns(items);
      if (chooseLatest && items[0]) setSelectedRunId(items[0].run_id);
      if (items[0]) setSelectedRunId((current) => current || items[0].run_id);
      if (!items.length) {
        setSelectedRunId("");
        setRun(null);
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The saved run list could not be loaded.");
      setRuns([]);
      setRun(null);
    } finally {
      setRunsLoading(false);
    }
  }, []);

  useEffect(() => { void refreshRuns(); }, [refreshRuns]);

  useEffect(() => {
    if (!selectedRunId) return;
    let cancelled = false;
    if (run?.run_id === selectedRunId) return;
    setRunLoading(true);
    fetch(`/api/workflow/runs/${encodeURIComponent(selectedRunId)}`, { cache: "no-store" })
      .then(async (response) => {
        const payload: unknown = await response.json();
        if (!response.ok) throw new Error(messageFrom(payload));
        if (!isRecord(payload) || typeof payload.run_id !== "string") throw new Error("The saved run detail is invalid.");
        if (!cancelled) setRun(payload as RunDetail);
      })
      .catch((caught: unknown) => {
        if (!cancelled) {
          setRun(null);
          setError(caught instanceof Error ? caught.message : "The saved run could not be loaded.");
        }
      })
      .finally(() => { if (!cancelled) setRunLoading(false); });
    return () => { cancelled = true; };
  }, [selectedRunId, run?.run_id]);

  async function uploadDocuments(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    if (!files.length || files.length > MAX_FILES || documents.length + files.length > MAX_FILES) {
      setError(`Choose between 1 and ${MAX_FILES} PDF documents.`);
      return;
    }
    if (files.some((file) => !file.name.toLowerCase().endsWith(".pdf") || file.size < 1 || file.size > MAX_FILE_BYTES)) {
      setError("Choose PDF files that are 10 MiB or smaller.");
      return;
    }
    setBusy("upload");
    const uploaded: UploadedDocument[] = [];
    try {
      for (const file of files) {
        const response = await fetch("/api/workflow/documents", {
          method: "POST",
          headers: { "Content-Type": "application/pdf", "X-Filename": encodeURIComponent(file.name) },
          body: file,
        });
        const payload: unknown = await response.json();
        if (!response.ok) throw new Error(`${file.name}: ${messageFrom(payload)}`);
        if (!isRecord(payload) || typeof payload.document_id !== "string" || typeof payload.filename !== "string") {
          throw new Error(`${file.name}: the local service returned an invalid document result.`);
        }
        const item = payload as UploadedDocument;
        uploaded.push(item);
        setDocuments((existing) => existing.some(({ document_id }) => document_id === item.document_id) ? existing : [...existing, item]);
        setSelectedDocumentIds((existing) => existing.includes(item.document_id) ? existing : [...existing, item.document_id]);
      }
      setAssignment(null);
      setClaims([]);
      setActiveClaimId("");
      const input = document.getElementById("product-documents") as HTMLInputElement | null;
      if (input) input.value = "";
      setFiles([]);
    } catch (caught) {
      const message = caught instanceof Error ? caught.message : "The documents could not be processed.";
      setError(uploaded.length ? `${message} ${uploaded.length} document${uploaded.length === 1 ? " was" : "s were"} saved; reselect only the remaining file.` : message);
      const input = document.getElementById("product-documents") as HTMLInputElement | null;
      if (input) input.value = "";
      setFiles([]);
    } finally {
      setBusy("");
    }
  }

  async function previewAssignment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    if (!selectedDocumentIds.length || !manufacturer.trim() || !family.trim() || !category.trim()) {
      setError("Select uploaded documents and enter manufacturer, product family, and category.");
      return;
    }
    if (manufacturer.trim().length > 120 || family.trim().length > 200 || category.trim().length > 160) {
      setError("Manufacturer is limited to 120 characters, product family to 200, and category to 160.");
      return;
    }
    if (claims.some((claim) => !selectedDocumentIds.includes(claim.document_id) || !claim.term.trim() || !claim.field.trim() || claim.quote.trim().length < 12 || claim.quote.length > 2000 || !claim.locator.trim() || !Number.isInteger(claim.page_number) || claim.page_number < 1)) {
      setError("Each claim needs a selected document, term, field, exact quote, page number, and locator.");
      return;
    }
    setBusy("preview");
    setAssignment(null);
    setRequestResult(null);
    try {
      const response = await fetch("/api/workflow/assignments/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          document_ids: selectedDocumentIds,
          product: {
            manufacturer: manufacturer.trim(),
            family: family.trim(),
            category: category.trim(),
          },
          claims: claims.map((claim) => ({
            document_id: claim.document_id,
            kind: claim.kind,
            term: claim.term.trim(),
            field: claim.field.trim(),
            status: claim.status,
            exact_quote: claim.quote,
            page_number: claim.page_number,
            locator: claim.locator.trim(),
            configuration_dependency: claim.configuration_dependency.trim() || null,
          })),
        }),
      });
      const payload: unknown = await response.json();
      if (!response.ok) throw new Error(messageFrom(payload));
      if (!isRecord(payload) || typeof payload.assignment_id !== "string" || typeof payload.assignment_text !== "string") {
        throw new Error("The local service returned an invalid assignment preview.");
      }
      setAssignment(payload as Assignment);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The assignment preview could not be created.");
    } finally {
      setBusy("");
    }
  }

  function addClaim() {
    const documentId = selectedDocumentIds[0] ?? documents[0]?.document_id ?? "";
    const id = crypto.randomUUID();
    setClaims((current) => [...current, {
      id,
      document_id: documentId,
      kind: "application",
      term: "",
      field: "scientific_application",
      status: "unknown",
      quote: "",
      page_number: 1,
      locator: "",
      configuration_dependency: "",
    }]);
    setActiveClaimId(id);
    setAssignment(null);
  }

  async function inspectDocument(documentId: string) {
    setDocumentDetails((current) => ({ ...current, [documentId]: { loading: true } }));
    try {
      const response = await fetch(`/api/workflow/documents/${encodeURIComponent(documentId)}`, { cache: "no-store" });
      const payload: unknown = await response.json();
      if (!response.ok) throw new Error(messageFrom(payload));
      if (!isRecord(payload) || typeof payload.document_id !== "string" || !Array.isArray(payload.pages)) {
        throw new Error("The local service returned invalid extracted document text.");
      }
      const detail: DocumentDetail = {
        document_id: payload.document_id,
        filename: typeof payload.filename === "string" ? payload.filename : "Document",
        sha256: typeof payload.sha256 === "string" ? payload.sha256 : undefined,
        page_count: typeof payload.page_count === "number" ? payload.page_count : undefined,
        extraction_status: typeof payload.extraction_status === "string" ? payload.extraction_status : undefined,
        pages: payload.pages.filter((page): page is DocumentPage => isRecord(page) && typeof page.page_number === "number" && typeof page.text === "string"),
      };
      setDocumentDetails((current) => ({ ...current, [documentId]: { loading: false, detail } }));
    } catch (caught) {
      setDocumentDetails((current) => ({ ...current, [documentId]: { loading: false, error: caught instanceof Error ? caught.message : "Document text could not be loaded." } }));
    }
  }

  function applySelectedExcerpt(documentId: string, pageNumber: number, locator: string) {
    const excerpt = window.getSelection()?.toString().trim();
    if (!excerpt || !activeClaimId) {
      setError("Select a claim, then highlight the exact brochure excerpt to attach.");
      return;
    }
    setClaims((current) => current.map((claim) => claim.id === activeClaimId ? { ...claim, document_id: documentId, page_number: pageNumber, quote: excerpt, locator } : claim));
    setError("");
  }

  async function recordResearchRequest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!assignment) return;
    setError("");
    setBusy("request");
    setRequestResult(null);
    try {
      const response = await fetch("/api/workflow/research-runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ assignment_id: assignment.assignment_id, limits }),
      });
      const payload: unknown = await response.json();
      if (!response.ok) throw new Error(messageFrom(payload));
      if (!isRecord(payload)) throw new Error("The local service returned an invalid research request.");
      setRequestResult(payload);
      await refreshRuns(true);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The bounded research request could not be recorded.");
    } finally {
      setBusy("");
    }
  }

  return (
    <main className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white px-6 py-5 lg:px-12">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-sm font-medium text-teal-800">Manufacturer research workflow</p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">Scientra <span className="ml-2 hidden text-sm font-normal text-slate-500 sm:inline">Local workspace</span></h1>
          </div>
          <div className="flex items-center gap-3">
            <span className="rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-xs font-medium text-amber-900">Local development · no tenant isolation</span>
            <a className="text-sm text-teal-800 underline" href="/showcase">Legacy replay view</a>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-7xl px-6 py-8 lg:px-12">
        <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-sm text-slate-500">Documents → assignment → bounded investigation → evidence review</p>
            <h2 className="mt-2 text-2xl font-semibold tracking-tight">Research workspace</h2>
            <p className="mt-2 max-w-3xl text-sm text-slate-600">Upload public manufacturer brochures, review a cited assignment, and investigate research evidence with an owner authorized budget.</p>
          </div>
          <button type="button" onClick={() => void refreshRuns()} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium">Refresh saved runs</button>
        </div>

        {error && <div role="alert" className="mb-5 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900">{error}</div>}

        <nav aria-label="Research workflow sections" className="mb-6 flex gap-3 border-b border-slate-200">
          <button type="button" aria-pressed={view === "runs"} onClick={() => setView("runs")} className={`border-b-2 px-2 py-3 text-sm font-medium ${view === "runs" ? "border-teal-700 text-teal-800" : "border-transparent text-slate-500"}`}>Saved runs</button>
          <button type="button" aria-pressed={view === "new"} onClick={() => setView("new")} className={`border-b-2 px-2 py-3 text-sm font-medium ${view === "new" ? "border-teal-700 text-teal-800" : "border-transparent text-slate-500"}`}>New research</button>
        </nav>

        {view === "new" ? (
          <div className="grid gap-5 xl:grid-cols-[minmax(0,1.2fr)_minmax(320px,0.8fr)]">
            <div className="space-y-5">
              <section className="rounded-xl border border-slate-200 bg-white p-5">
                <div className="flex items-center gap-3"><span className="grid h-8 w-8 place-items-center rounded-full bg-teal-100 text-sm font-semibold text-teal-900">1</span><div><h3 className="font-semibold">Provide manufacturer documents</h3><p className="text-sm text-slate-500">PDF only · up to {MAX_FILES} files · {MAX_FILE_BYTES / 1024 / 1024} MiB per file</p></div></div>
                <form className="mt-4" onSubmit={uploadDocuments}>
                  <label htmlFor="product-documents" className="block text-sm font-medium">Public or authorized brochure files</label>
                  <input id="product-documents" type="file" accept="application/pdf,.pdf" multiple onChange={(event) => setFiles(Array.from(event.target.files ?? []))} className="mt-2 block w-full rounded-lg border border-slate-300 p-3 text-sm file:mr-4 file:rounded-md file:border-0 file:bg-slate-100 file:px-3 file:py-2" />
                  {files.length > 0 && <p className="mt-2 text-xs text-slate-600">Selected: {files.map((file) => file.name).join(", ")}. Files remain in memory only until upload.</p>}
                  <button disabled={busy !== "" || files.length === 0} className="mt-3 rounded-lg bg-teal-800 px-4 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50">{busy === "upload" ? "Processing documents…" : "Upload and inspect"}</button>
                </form>
                {documents.length > 0 && <div className="mt-5 space-y-3">
                  <h4 className="text-sm font-semibold">Uploaded document records</h4>
                  {documents.map((item) => <article key={item.document_id} className="rounded-lg border border-slate-200 p-3 text-sm">
                    <div className="flex gap-3">
                      <input aria-label={`Use ${item.filename} for assignment`} type="checkbox" checked={selectedDocumentIds.includes(item.document_id)} onChange={(event) => setSelectedDocumentIds((current) => event.target.checked ? [...current, item.document_id] : current.filter((id) => id !== item.document_id))} />
                      <span className="min-w-0 flex-1"><span className="block font-medium">{item.filename}</span><span className="mt-1 block break-all text-xs text-slate-500">{item.document_id} · {item.sha256 ? `SHA-256 ${item.sha256}` : "hash not reported"} · {item.page_count ?? "?"} pages · {formatStatus(item.extraction_status)}</span></span>
                      <button type="button" onClick={() => void inspectDocument(item.document_id)} className="h-fit text-xs font-medium text-teal-800 underline">{documentDetails[item.document_id]?.detail ? "Refresh text" : "Inspect pages"}</button>
                    </div>
                    {documentDetails[item.document_id]?.loading && <p className="mt-3 text-xs text-slate-500">Loading extracted page text…</p>}
                    {documentDetails[item.document_id]?.error && <p role="alert" className="mt-3 text-xs text-red-700">{documentDetails[item.document_id]?.error}</p>}
                    {documentDetails[item.document_id]?.detail && <div className="mt-3 space-y-3">
                      <p className="text-xs text-slate-600">Highlight an exact source excerpt below, choose a claim in the form, then attach the excerpt and page locator.</p>
                      {documentDetails[item.document_id]?.detail?.pages.map((page) => <article key={page.page_number} className="rounded-md bg-slate-50 p-3">
                        <p className="mb-2 text-xs font-semibold text-slate-600">{page.locator ?? `PDF page ${page.page_number}`}</p>
                        <pre className="max-h-64 overflow-auto whitespace-pre-wrap text-xs leading-5 text-slate-700">{page.text}</pre>
                        <button type="button" onMouseDown={(event) => event.preventDefault()} onClick={() => applySelectedExcerpt(item.document_id, page.page_number, page.locator ?? `PDF page ${page.page_number}`)} className="mt-2 text-xs font-medium text-teal-800 underline">Use selected excerpt for active claim</button>
                      </article>)}
                    </div>}
                  </article>)}
                </div>}
              </section>

              <InvestigationSetup documentIds={selectedDocumentIds} onCreated={(investigation) => {
                updateInvestigation(investigation);
                setRun(investigation);
                setSelectedRunId(investigation.run_id);
                setView("runs");
              }} />

              <section className="rounded-xl border border-slate-200 bg-white p-5">
                <h3 className="font-semibold">Manual assignment preview</h3>
                <p className="mt-1 text-sm text-slate-500">Draft an assignment offline from exact, reviewed brochure quotes.</p>
                <form className="mt-4 grid gap-3 sm:grid-cols-2" onSubmit={previewAssignment}>
                  <label className="text-sm">Manufacturer<input required maxLength={120} value={manufacturer} onChange={(event) => setManufacturer(event.target.value)} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2" placeholder="Manufacturer name" /></label>
                  <label className="text-sm">Product family or model<input required maxLength={200} value={family} onChange={(event) => setFamily(event.target.value)} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2" placeholder="Family or model" /></label>
                  <label className="text-sm">Instrument category<input required maxLength={160} value={category} onChange={(event) => setCategory(event.target.value)} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2" placeholder="For example: thin-film deposition" /></label>
                  <div className="sm:col-span-2">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <p className="text-sm font-medium">Document-backed product claims</p>
                      <button type="button" onClick={addClaim} disabled={!selectedDocumentIds.length} className="rounded-md border border-slate-300 px-3 py-2 text-xs font-medium disabled:opacity-50">Add claim</button>
                    </div>
                    <p className="mt-1 text-xs text-slate-500">Use an exact brochure quote and its page or section. Keep optional, unknown, excluded, and disputed scope explicit. Leaving claims empty creates an explicitly incomplete assignment that cannot start research.</p>
                    <div className="mt-3 space-y-3">
                      {claims.map((claim, index) => <article key={claim.id} className="rounded-lg border border-slate-200 p-4">
                        <div className="flex items-center justify-between gap-3"><h4 className="text-sm font-semibold">Claim {index + 1}</h4><button type="button" onClick={() => { setClaims((current) => current.filter((item) => item.id !== claim.id)); if (activeClaimId === claim.id) setActiveClaimId(""); setAssignment(null); }} className="text-xs text-red-700 underline">Remove</button></div>
                        <label className="mt-3 block text-xs font-medium">Source document<select value={claim.document_id} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, document_id: event.target.value } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm">{documents.filter((item) => selectedDocumentIds.includes(item.document_id)).map((item) => <option key={item.document_id} value={item.document_id}>{item.filename}</option>)}</select></label>
                        <div className="mt-3 grid gap-3 sm:grid-cols-2">
                          <label className="text-xs font-medium">Claim kind<select value={claim.kind} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, kind: event.target.value as ClaimDraft["kind"] } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm">{["capability", "method", "application", "material", "experiment"].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
                          <label className="text-xs font-medium">Evidence status<select value={claim.status} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, status: event.target.value as ClaimDraft["status"] } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm">{["documented", "optional", "unknown", "excluded", "disputed"].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
                          <label className="text-xs font-medium">Claim term<input value={claim.term} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, term: event.target.value } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="e.g. reactive DC magnetron sputtering" /></label>
                          <label className="text-xs font-medium">Profile field<input value={claim.field} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, field: event.target.value } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="e.g. scientific_application" /></label>
                          <label className="text-xs font-medium sm:col-span-2">Exact brochure excerpt<textarea value={claim.quote} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, quote: event.target.value } : item))} className="mt-1 block min-h-20 w-full rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="Highlight text on an inspected source page, then attach it from that page." /></label>
                          <label className="text-xs font-medium">PDF page number<input type="number" min={1} value={claim.page_number} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, page_number: Number(event.target.value) } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm" /></label>
                          <label className="text-xs font-medium">Page or section locator<input value={claim.locator} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, locator: event.target.value } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="e.g. PDF page 4" /></label>
                          <label className="text-xs font-medium">Configuration dependency<input value={claim.configuration_dependency} onFocus={() => setActiveClaimId(claim.id)} onChange={(event) => setClaims((current) => current.map((item) => item.id === claim.id ? { ...item, configuration_dependency: event.target.value } : item))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm" placeholder="Optional or required configuration" /></label>
                        </div>
                      </article>)}
                    </div>
                  </div>
                  <div className="sm:col-span-2"><button disabled={busy !== "" || !documents.length} className="rounded-lg bg-teal-800 px-4 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50">{busy === "preview" ? "Preparing preview…" : claims.length ? "Generate assignment preview" : "Create incomplete assignment"}</button></div>
                </form>
                {assignment && <article className="mt-5 rounded-lg border border-teal-200 bg-teal-50 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2"><h4 className="font-semibold">Assignment draft</h4><span className="rounded-full border border-teal-300 bg-white px-3 py-1 text-xs">{formatStatus(assignment.status ?? "provisional")}</span></div>
                  <p className="mt-1 text-xs text-slate-600">Assignment ID: {assignment.assignment_id}</p>
                  {assignment.status === "draft_needs_source_terms" && <p role="status" className="mt-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950">Incomplete assignment: no source-backed research terms were supplied. The run request will be recorded as blocked until documented terms are added.</p>}
                  <pre className="mt-4 max-h-[28rem] overflow-auto whitespace-pre-wrap rounded-md bg-white p-4 text-sm leading-6">{assignment.assignment_text}</pre>
                  {!!assignment.cited_sources?.length && <div className="mt-4"><h5 className="text-sm font-semibold">Brochure evidence used</h5>{assignment.cited_sources.map((source, index) => <article key={`${source.document_id ?? "doc"}-${index}`} className="mt-2 rounded-md border border-teal-100 bg-white p-3 text-sm"><p className="font-medium">{source.filename ?? source.document_id ?? "Source document"} · {clean(source.locator)}</p>{source.retrieved_at && <p className="mt-1 text-xs text-slate-500">Retrieved {source.retrieved_at}</p>}{source.excerpt && <blockquote className="mt-2 border-l-2 border-teal-700 pl-3">{source.excerpt}</blockquote>}</article>)}</div>}
                  {!!assignment.unknowns?.length && <p className="mt-3 text-sm text-amber-900">Unknown: {assignment.unknowns.join("; ")}</p>}
                </article>}
              </section>

              <section className="rounded-xl border border-slate-200 bg-white p-5">
                <div className="flex items-center gap-3"><span className="grid h-8 w-8 place-items-center rounded-full bg-amber-100 text-sm font-semibold text-amber-900">3</span><div><h3 className="font-semibold">Record a bounded research request</h3><p className="text-sm text-slate-500">No research starts from this local workflow. Incomplete assignments are blocked for missing source-backed terms; complete requests are blocked until fresh inference and source budgets are authorized.</p></div></div>
                <form className="mt-4" onSubmit={recordResearchRequest}>
                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{([
                    ["max_candidates", "Candidates", 1, 12],
                    ["max_searches", "Searches", 0, 20],
                    ["max_source_fetches", "Source fetches", 0, 25],
                    ["max_model_attempts", "Model attempt ceiling", 1, 12],
                  ] as const).map(([key, label, minimum, maximum]) => <label key={key} className="text-sm">{label}<input type="number" min={minimum} max={maximum} value={limits[key]} onChange={(event) => setLimits((current) => ({ ...current, [key]: Number(event.target.value) }))} className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2" /></label>)}</div>
                  <button disabled={!assignment || busy !== ""} className="mt-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-2 text-sm font-medium text-amber-950 disabled:cursor-not-allowed disabled:opacity-50">{busy === "request" ? "Recording request…" : "Record blocked research request"}</button>
                </form>
                {requestResult && <div role="status" className="mt-4 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950"><p className="font-semibold">Request status: {formatStatus(typeof requestResult.status === "string" ? requestResult.status : undefined)}</p><p className="mt-1">{typeof requestResult.blocked_reason === "string" ? requestResult.blocked_reason : "No model or external provider call was made."}</p>{typeof requestResult.run_id === "string" && <p className="mt-1 text-xs">Run ID: {requestResult.run_id}</p>}</div>}
              </section>
            </div>

            <aside className="h-fit rounded-xl border border-slate-200 bg-white p-5">
              <h3 className="font-semibold">Local data handling</h3>
              <ul className="mt-3 space-y-2 text-sm leading-6 text-slate-600">
                <li>Uploads are sent to the configured local backend; this page does not store files in browser storage.</li>
                <li>Only PDF brochures up to the displayed limit are accepted.</li>
                <li>Assignment preview is provisional until product claims are reviewed.</li>
                <li>The research request is recorded as blocked until a separate, fresh resource authorization exists.</li>
                <li>This local interface does not provide organization isolation or customer document access controls.</li>
              </ul>
            </aside>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(260px,0.38fr)_minmax(0,1fr)]">
            <aside className="h-fit min-w-0 rounded-xl border border-slate-200 bg-white p-4">
              <div className="flex items-center justify-between gap-2"><h3 className="font-semibold">Saved research runs</h3><span className="text-xs text-slate-500">{runsLoading ? "Loading…" : `${runs.length} recorded`}</span></div>
              {runsLoading ? <p className="mt-4 text-sm text-slate-500">Loading saved run index…</p> : runs.length ? <div className="mt-3 space-y-2">{runs.map((item) => <button type="button" key={item.run_id} onClick={() => setSelectedRunId(item.run_id)} className={`block w-full rounded-lg border p-3 text-left ${selectedRunId === item.run_id ? "border-teal-700 bg-teal-50" : "border-slate-200 hover:bg-slate-50"}`}><span className={`block font-medium ${item.family ? "" : "break-all"}`}>{item.family ?? item.run_id}</span><span className="mt-1 block text-xs text-slate-600">{item.manufacturer ?? "Manufacturer not reported"}</span><span className="mt-2 flex flex-wrap gap-2 text-xs text-slate-500"><span>{formatStatus(item.run_status ?? item.status)}</span><span>·</span><span>{dateLabel(item.created_at)}</span></span></button>)}</div> : <p className="mt-4 text-sm text-slate-600">No saved research artifacts were found. New research requests require fresh authorization before any inference can run.</p>}
              <button type="button" onClick={() => setView("new")} className="mt-4 w-full rounded-lg bg-teal-800 px-4 py-2 text-sm font-medium text-white">Prepare a new assignment</button>
            </aside>

            <section className="min-w-0 space-y-5">
              {runLoading && <div className="rounded-xl border border-slate-200 bg-white p-5 text-sm text-slate-500">Loading saved research artifact…</div>}
              {!runLoading && !run && <div className="rounded-xl border border-slate-200 bg-white p-6"><h3 className="font-semibold">No run selected</h3><p className="mt-2 text-sm text-slate-600">Choose an actual saved run to inspect its status, evidence, validation decisions, and unresolved information.</p></div>}
              {run?.kind === "investigation" && <InvestigationWorkspace key={run.run_id} initial={run as Investigation} onStateChange={updateInvestigation} />}
              {run && run.kind !== "investigation" && <>
                <section className="rounded-xl border border-slate-200 bg-white p-5">
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div><p className="text-xs font-semibold uppercase tracking-wide text-teal-800">{run.run_id}</p><h3 className="mt-1 text-xl font-semibold">{run.product?.family ?? run.family ?? "Research run"}</h3><p className="mt-1 text-sm text-slate-600">{run.product?.manufacturer ?? run.manufacturer ?? "Manufacturer not reported"} · {formatStatus(run.run_status ?? run.status)} · {clean(run.mode)}</p><p className="mt-1 text-xs text-slate-500">Artifact integrity: {clean(run.artifact_integrity)} · created {dateLabel(run.created_at)}</p></div>
                    <button type="button" onClick={() => downloadReport(run)} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium">Export saved report</button>
                  </div>
                  <p className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">A saved research result can be partial. Publications and scientific fit do not establish current equipment need, buying intent, budget, or L6.</p>
                </section>

                <section className="rounded-xl border border-slate-200 bg-white p-5">
                  <h3 className="text-lg font-semibold">Research progress</h3>
                  {Array.isArray(run.progress) && run.progress.length ? <ol className="mt-4 space-y-3">{run.progress.map((item, index) => <li key={`${item.stage ?? "event"}-${index}`} className="flex gap-3 border-l-2 border-teal-200 pl-4"><span className="min-w-0"><span className="font-medium">{formatStatus(item.stage)}</span><span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-xs">{formatStatus(item.status)}</span>{item.message && <span className="mt-1 block text-sm text-slate-600">{item.message}</span>}<span className="mt-1 block text-xs text-slate-500">{dateLabel(item.occurred_at)}</span></span></li>)}</ol> : <p className="mt-2 text-sm text-slate-500">No progress events are reported in this artifact.</p>}
                </section>

                <ValidationPanel validation={run.validation} />

                <section className="rounded-xl border border-slate-200 bg-white p-5">
                  <h3 className="text-lg font-semibold">Evidence-backed opportunities</h3>
                  {run.opportunities?.length ? <div className="mt-4 space-y-4">{run.opportunities.map((item) => <article key={item.finding_id} className="rounded-lg border border-slate-200 p-4"><div className="flex flex-wrap justify-between gap-2"><div><h4 className="font-semibold">{item.researcher ?? "Researcher not reported"}</h4><p className="text-sm text-slate-600">{item.institution ?? "Institution not reported"} · {item.publication ?? "Publication not reported"}</p></div><span className="h-fit rounded-full bg-slate-100 px-3 py-1 text-xs">{item.qualification?.level ?? "Qualification unknown"}</span></div><p className="mt-3 text-sm">{item.method ?? "Method not reported"} · {item.relevance ?? "Relevance not reported"}</p>{item.rationale && <p className="mt-2 text-sm text-slate-600">{item.rationale}</p>}<p className="mt-2 text-xs text-slate-500">{item.qualification?.explanation ?? "Qualification basis not reported"}</p>{(item.unknowns ?? []).map((unknown, index) => <p key={index} className="mt-2 text-sm text-amber-800">Unknown: {unknown}</p>)}<h5 className="mt-4 text-sm font-semibold">Original research evidence</h5>{(item.evidence ?? []).map((evidence, index) => <EvidenceCard key={index} evidence={evidence} />)}</article>)}</div> : <p className="mt-2 text-sm text-slate-500">No opportunity rows were recorded in this run artifact.</p>}
                </section>

                {!!run.limitations?.length && <section className="rounded-xl border border-slate-200 bg-white p-5"><h3 className="font-semibold">Run limitations</h3><ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-slate-600">{run.limitations.map((limitation, index) => <li key={index}>{limitation}</li>)}</ul></section>}
              </>}
              {selectedSummary && !runLoading && !run && <p className="text-sm text-slate-500">Selected run detail could not be loaded.</p>}
            </section>
          </div>
        )}
      </div>
    </main>
  );
}
