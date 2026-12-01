"use client";

import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";

const limitFields = [
  { key: "max_candidates", label: "Researcher candidates", initial: 5, min: 1, max: 12 },
  { key: "max_model_attempts", label: "Shared Luna attempts", initial: 12, min: 2, max: 40 },
  { key: "max_searches", label: "Search requests", initial: 8, min: 0, max: 20 },
  { key: "max_source_fetches", label: "Source fetch attempts", initial: 12, min: 0, max: 25 },
] as const;

const activeStages = new Set([
  "queued", "product_interpretation", "research_running", "candidate_investigation",
  "independent_validation", "persistence",
]);

const button = "rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50";
const primary = "rounded-lg bg-teal-800 px-4 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50";
const panel = "rounded-xl border border-slate-200 bg-white p-5";
const input = "mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm";

type Limit = typeof limitFields[number]["key"];
type Action = "interpret" | "research" | "cancel" | "resume";
type Progress = { stage?: string; status?: string; message?: string; occurred_at?: string };
type Source = {
  url?: string;
  locator?: string;
  retrieved_at?: string;
  route?: string;
  original_sha256?: string | null;
  retained_sha256?: string;
  original_length?: number;
  truncated?: boolean;
};
type Citation = { source_id: string; quote?: string };
type Claim = {
  kind: string;
  statement?: string;
  citation?: Citation;
  institution?: string;
  publication?: { title?: string; doi?: string; method?: string };
  source_date?: string;
  source_year?: number;
};
type Candidate = {
  lead_id: string;
  name?: string;
  institution?: string;
  disposition?: string;
  rationale?: string;
  researcher_identity?: string;
  scientific_relevance?: string;
  publication_affiliation?: string;
  current_affiliation_assessment?: string;
  research_currency?: string;
  technical_compatibility?: string;
  commercial_qualification?: string;
  commercial_demand?: string;
  evidence_attribution?: {
    publication_authorship?: string;
    study_method?: string;
    individual_instrument_operation?: string;
  };
  claims?: Claim[];
  review?: { rationale?: string; claim_verdicts?: string[] } | null;
  unresolved?: string[];
  unresolved_reason?: string;
  unresolved_sources?: { url?: string; question?: string; status?: string }[];
  independent_followup_attempts?: number;
  independent_followup_source_ids?: string[];
  independent_direct_document_count?: number;
  supported_direct_document_count?: number;
  independent_validation_satisfied?: boolean;
  publication_blocker?: string;
};
type SameStudyRecordGroup = {
  candidateIds: string[];
  authorToken: string;
  publication: string;
};
type Assignment = {
  manufacturer?: string;
  product_family?: string;
  instrument_category?: string;
  publication_queries?: string[];
  institution_queries?: string[];
};
type ModelUsage = {
  attempted_turns?: number;
  input_tokens?: number;
  output_tokens?: number;
};

export type Investigation = {
  run_id: string;
  kind: "investigation";
  status: string;
  mode?: string;
  manufacturer?: string | null;
  family?: string | null;
  created_at?: string;
  blocker?: string;
  failure_type?: string;
  progress?: Progress[];
  pending_step?: "interpret" | "research" | "persist";
  cancel_requested?: boolean;
  interpretation_started?: boolean;
  research_started?: boolean;
  assignment_index?: number | null;
  assignment_warning_acknowledgement?: {
    assignment_index?: number;
    acknowledged_at?: string;
    warning_sha256?: string;
  } | null;
  request?: { limits?: Partial<Record<Limit, number>> };
  interpretation?: {
    assignments?: Assignment[];
    assignment_texts?: string[];
    warnings?: string[];
    coverage_blockers?: string[];
    coverage?: { included_pages?: number; total_pages?: number };
    model_usage?: ModelUsage | null;
    web_attempts?: number | null;
  };
  research_result?: {
    mode?: string;
    candidates?: Candidate[];
    source_evidence?: Record<string, Source>;
    web_attempts?: number | null;
    model_usage?: ModelUsage | null;
    blocked_stage?: string | null;
    error_type?: string | null;
    error_category?: string | null;
  };
  persistence?: {
    run_id?: string;
    status?: string;
    record_sha256?: string;
    journal_head_sha256?: string;
    candidate_count?: number;
    claim_count?: number;
    evidence_count?: number;
    identity_conflict_lead_ids?: string[];
    replayed?: boolean;
  };
};

function human(value?: string | null): string {
  if (!value) return "Unknown";
  return value === "supported_scientific_candidate" ? "Supported scientific candidate" : value.replaceAll("_", " ");
}

function dateOnly(value?: string): string {
  return value ? value.slice(0, 10) : "Unknown";
}

function urlFor(value?: string) {
  if (!value) return;
  try {
    const url = new URL(value);
    if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch {
    return;
  }
}

function normalizedRecordKey(value?: string) {
  return (value ?? "")
    .normalize("NFKD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase()
    .replace(/[^\p{Letter}\p{Number}]+/gu, " ")
    .trim();
}

function sameStudyRecordGroups(candidates: Candidate[]) {
  const aliases = new Map<string, { ids: Set<string>; authorToken: string; publication: string }>();
  for (const candidate of candidates) {
    const authorKey = normalizedRecordKey(candidate.name);
    if (!candidate.lead_id || !authorKey) continue;
    for (const claim of candidate.claims ?? []) {
      const publication = claim.publication;
      if (!publication) continue;
      const doi = normalizedRecordKey(
        publication.doi?.replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, ""),
      );
      const title = normalizedRecordKey(publication.title);
      const displayPublication = publication.title || publication.doi;
      if (!displayPublication) continue;
      const keys = [
        ...(doi ? [`${authorKey}|doi:${doi}`] : []),
        ...(title ? [`${authorKey}|title:${title}`] : []),
      ];
      for (const key of keys) {
        const group = aliases.get(key) ?? {
          ids: new Set<string>(),
          authorToken: candidate.name ?? "",
          publication: displayPublication,
        };
        group.ids.add(candidate.lead_id);
        if (displayPublication.length > group.publication.length) group.publication = displayPublication;
        aliases.set(key, group);
      }
    }
  }

  const groups = new Map<string, SameStudyRecordGroup>();
  for (const group of aliases.values()) {
    if (group.ids.size < 2) continue;
    const candidateIds = [...group.ids].sort();
    const key = `${candidateIds.join("|")}|${normalizedRecordKey(group.publication)}`;
    const existing = groups.get(key);
    if (existing) {
      if (group.publication.length > existing.publication.length) existing.publication = group.publication;
    } else {
      groups.set(key, { candidateIds, authorToken: group.authorToken, publication: group.publication });
    }
  }
  const byCandidate = new Map<string, SameStudyRecordGroup[]>();
  for (const group of groups.values()) {
    for (const id of group.candidateIds) {
      byCandidate.set(id, [...(byCandidate.get(id) ?? []), group]);
    }
  }
  return byCandidate;
}

function sameStudyGroupingText(group: SameStudyRecordGroup) {
  return `Same-study record grouping: ${group.candidateIds.length} rows share the displayed author token “${group.authorToken}” and publication “${group.publication}”. This groups same-study evidence only; it does not resolve researcher identity.`;
}

function markdownFence(value: string) {
  const longest = Math.max(0, ...(value.match(/`+/g) ?? []).map((match) => match.length));
  const fence = "`".repeat(Math.max(3, longest + 1));
  return `${fence}text\n${value}\n${fence}`;
}

async function readInvestigation(response: Response): Promise<Investigation> {
  const data = await response.json() as Partial<Investigation> & { error?: { message?: string } };
  if (!response.ok) throw new Error(data.error?.message ?? "The local workflow request failed.");
  if (data.kind !== "investigation" || typeof data.run_id !== "string" || typeof data.status !== "string") {
    throw new Error("The local service returned an invalid investigation.");
  }
  return data as Investigation;
}

export function InvestigationSetup({
  documentIds, onCreated,
}: {
  documentIds: string[];
  onCreated: (investigation: Investigation) => void;
}) {
  const [limits, setLimits] = useState<Record<Limit, number>>(
    () => Object.fromEntries(limitFields.map(({ key, initial }) => [key, initial])) as Record<Limit, number>,
  );
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [newAttempt, setNewAttempt] = useState(false);
  const attemptNonce = useRef<{ signature: string; value: string } | null>(null);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!documentIds.length || busy) return;
    setError("");
    setBusy(true);
    const signature = JSON.stringify({ document_ids: documentIds, limits });
    const body: { document_ids: string[]; limits: Record<Limit, number>; attempt_nonce?: string } = {
      document_ids: documentIds,
      limits,
    };
    if (newAttempt) {
      if (!attemptNonce.current || attemptNonce.current.signature !== signature) {
        attemptNonce.current = { signature, value: crypto.randomUUID() };
      }
      body.attempt_nonce = attemptNonce.current.value;
    }
    try {
      const state = await readInvestigation(await fetch("/api/workflow/investigations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }));
      attemptNonce.current = null;
      onCreated(state);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The investigation could not be created.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className={panel}>
      <h3 className="font-semibold">New investigation</h3>
      <p className="mt-1 text-sm text-slate-600">Create a run from the selected public brochures and limits. Use its run ID for the owner authorization, then generate and review the assignment.</p>
      <form onSubmit={create} className="mt-4">
        <div className="grid gap-3 sm:grid-cols-2">
          {limitFields.map(({ key, label, min, max }) => (
            <label key={key} className="text-sm font-medium">
              {label}
              <input className={input} type="number" required min={min} max={max} value={Number.isNaN(limits[key]) ? "" : limits[key]} onChange={(event) => {
                const value = event.currentTarget.valueAsNumber;
                setLimits((current) => ({ ...current, [key]: value }));
              }} />
            </label>
          ))}
        </div>
        <label className="mt-3 flex items-start gap-2 text-sm text-slate-700">
          <input type="checkbox" checked={newAttempt} onChange={(event) => {
            setNewAttempt(event.currentTarget.checked);
            attemptNonce.current = null;
          }} />
          <span><span className="font-medium">Create a new attempt for these same inputs</span><span className="mt-0.5 block text-xs text-slate-500">Use this after an interrupted dispatch. A retry of the same submission keeps its attempt ID.</span></span>
        </label>
        {error && <p role="alert" className="mt-3 text-sm text-red-800">{error}</p>}
        <button className={`${primary} mt-4`} disabled={busy || !documentIds.length}>
          {busy ? "Creating investigation…" : "Create investigation"}
        </button>
      </form>
    </section>
  );
}

function candidateDimensions(candidate: Candidate): [string, string | undefined][] {
  return [
    ["Researcher identity", candidate.researcher_identity],
    ["Scientific relevance", candidate.scientific_relevance],
    ["Publication affiliation", candidate.publication_affiliation],
    ["Current affiliation", candidate.current_affiliation_assessment],
    ["Recent research", candidate.research_currency],
    ["Technical compatibility", candidate.technical_compatibility],
    ["Commercial demand", candidate.commercial_demand],
    ["Commercial qualification", candidate.commercial_qualification],
  ];
}

function md(value?: string | number | null) {
  return String(value ?? "Unknown").replace(/\s+/g, " ").replace(/[\\`*_\[\]<>]/g, "\\$&");
}

function exportInvestigation(state: Investigation) {
  const effectiveMode = state.research_result?.mode ?? state.mode;
  const rows = [
    `# Scientra research report · ${md(state.family ?? "Investigation")}`,
    "",
    `- Run: ${md(state.run_id)}`,
    `- Mode: ${md(human(effectiveMode))}`,
    `- Status: ${md(human(state.status))}`,
    `- Manufacturer: ${md(state.manufacturer)}`,
    `- Created: ${md(state.created_at)}`,
    "",
    "## PostgreSQL persistence receipt",
    `- Receipt run ID: ${md(state.persistence?.run_id)}`,
    `- Receipt status: ${md(human(state.persistence?.status))}`,
    `- Record SHA-256: ${md(state.persistence?.record_sha256)}`,
    `- Journal head SHA-256: ${md(state.persistence?.journal_head_sha256)}`,
    `- Candidate count: ${md(state.persistence?.candidate_count)}`,
    `- Claim count: ${md(state.persistence?.claim_count)}`,
    `- Evidence count: ${md(state.persistence?.evidence_count)}`,
    `- Replayed: ${state.persistence?.replayed === undefined ? "Unknown" : state.persistence.replayed ? "Yes" : "No"}`,
    `- Identity conflict candidate IDs: ${md(state.persistence?.identity_conflict_lead_ids?.join(", "))}`,
  ];
  const result = state.research_result;
  const resultCandidateCount = result?.candidates?.length ?? 0;
  const omittedPersistedCandidates = Math.max(0, (state.persistence?.candidate_count ?? 0) - resultCandidateCount);
  if (omittedPersistedCandidates > 0) {
    rows.push(`- Persisted candidates omitted from result lanes: ${omittedPersistedCandidates} (review status unavailable)`);
  }
  if (result?.blocked_stage) rows.push(`- Stopped during: ${md(human(result.blocked_stage))}`);
  if (result?.error_category || result?.error_type) {
    rows.push(`- Recorded failure: ${md(human(result.error_category ?? result.error_type))}`);
  }
  if (typeof result?.web_attempts === "number") rows.push(`- Web attempts: ${result.web_attempts}`);
  const interpretation = state.interpretation;
  if (interpretation) {
    rows.push("", "## Cited research assignment");
    if (interpretation.coverage) {
      rows.push(
        `- Brochure pages included: ${interpretation.coverage.included_pages ?? "Unknown"} of ${interpretation.coverage.total_pages ?? "Unknown"}`,
      );
    }
    for (const warning of interpretation.warnings ?? []) rows.push(`- Assignment warning: ${md(warning)}`);
    const warningAcknowledgement = state.assignment_warning_acknowledgement;
    if (warningAcknowledgement) {
      rows.push(
        `- Assignment warning acknowledgement: assignment ${warningAcknowledgement.assignment_index ?? "Unknown"}, ${warningAcknowledgement.acknowledged_at ?? "time unknown"}, warning SHA-256 ${warningAcknowledgement.warning_sha256 ?? "Unknown"}`,
      );
    } else if (interpretation.warnings?.length) {
      rows.push("- Assignment warning acknowledgement: not recorded");
    }
    for (const blocker of interpretation.coverage_blockers ?? []) {
      rows.push(`- Assignment coverage blocker: ${md(blocker)}`);
    }
    const assignments = interpretation.assignments ?? [];
    const selectedIndex = Math.min(
      Math.max(0, state.assignment_index ?? 0),
      Math.max(0, assignments.length - 1),
    );
    const selectedAssignment = assignments[selectedIndex];
    const selectedText = interpretation.assignment_texts?.[selectedIndex];
    if (selectedAssignment) {
      rows.push(
        `- Selected product: ${md(selectedAssignment.manufacturer)} · ${md(selectedAssignment.product_family)}`,
        `- Instrument category: ${md(selectedAssignment.instrument_category)}`,
      );
    }
    rows.push("", "### Exact assignment text");
    rows.push(selectedText ? markdownFence(selectedText) : "No assignment text was recorded.");
  }
  rows.push(
    "",
    "## Independent candidate decisions",
    "Scientific relevance, commercial qualification, and qualified human review are separate assessments.",
  );
  if (!result?.candidates?.length) {
    rows.push("", "No candidate rows were recorded.");
    const captured = Object.values(result?.source_evidence ?? {}).filter((source) => urlFor(source.url));
    if (captured.length) {
      rows.push("", "## Captured sources", "", "These captures contain no validated candidate claims.");
      for (const source of captured) {
        rows.push(`- ${md(urlFor(source.url))} · ${md(source.locator)} · retrieved ${md(source.retrieved_at)}`);
        rows.push(`  - Original SHA-256: ${md(source.original_sha256)} · retained-text SHA-256: ${md(source.retained_sha256)}`);
      }
    }
  }
  const candidates = state.research_result?.candidates ?? [];
  const groupingByCandidate = sameStudyRecordGroups(candidates);
  for (const candidate of candidates) {
    rows.push("", `### ${md(candidate.name)} · ${md(candidate.institution)}`,
      `- Decision: ${md(human(candidate.disposition))}`,
      ...candidateDimensions(candidate).map(([label, value]) => `- ${label}: ${md(human(value))}`));
    for (const group of groupingByCandidate.get(candidate.lead_id) ?? []) {
      rows.push(`- ${md(sameStudyGroupingText(group))}`);
    }
    if (candidate.rationale) rows.push(`- Discovery rationale: ${md(candidate.rationale)}`);
    if (candidate.review?.rationale) rows.push(`- Verification rationale: ${md(candidate.review.rationale)}`);
    rows.push(
      `- Independent follow-up attempts: ${md(candidate.independent_followup_attempts)}`,
      `- Independent follow-up source IDs: ${md(candidate.independent_followup_source_ids?.join(", "))}`,
      `- Independent direct documents: ${md(candidate.independent_direct_document_count)}`,
      `- Supported direct documents: ${md(candidate.supported_direct_document_count)}`,
      `- Independent validation gate: ${candidate.independent_validation_satisfied === undefined ? "Unknown" : candidate.independent_validation_satisfied ? "Satisfied" : "Not satisfied"}`,
    );
    if (candidate.publication_blocker) rows.push(`- Publication blocker: ${md(candidate.publication_blocker)}`);
    if (candidate.evidence_attribution) {
      rows.push(
        `- Publication authorship: ${md(human(candidate.evidence_attribution.publication_authorship))}`,
        `- Study method attribution: ${md(human(candidate.evidence_attribution.study_method))}`,
        `- Individual instrument operation: ${md(human(candidate.evidence_attribution.individual_instrument_operation))}`,
      );
    }
    if (candidate.unresolved_reason) rows.push(`- Open review: ${md(human(candidate.unresolved_reason))}`);
    for (const issue of candidate.unresolved ?? []) rows.push(`- Open issue: ${md(issue)}`);
    for (const source of candidate.unresolved_sources ?? []) {
      rows.push(`- Source gap: ${md(source.question)} · ${md(human(source.status))} · ${md(urlFor(source.url))}`);
    }
    for (const [index, claim] of (candidate.claims ?? []).entries()) {
      const source = state.research_result?.source_evidence?.[claim.citation?.source_id ?? ""];
      rows.push(
        `- ${md(human(claim.kind))} (${md(human(candidate.review?.claim_verdicts?.[index]))}): ${md(claim.statement)}`,
        `  - Source: ${md(urlFor(source?.url))} · ${md(source?.locator)} · dated ${md(claim.source_date ?? claim.source_year)} · retrieved ${md(source?.retrieved_at)}`,
      );
      if (claim.citation?.quote) rows.push(`  - Reported citation: ${md(claim.citation.quote)}`);
      if (claim.publication?.title) rows.push(`  - Study: ${md(claim.publication.title)} · DOI ${md(claim.publication.doi)}`);
    }
  }
  const file = new Blob([rows.join("\n") + "\n"], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(file);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `scientra-${state.run_id}-report.md`;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

function CandidateCard({
  candidate,
  sources,
  sameStudyGroups,
}: {
  candidate: Candidate;
  sources: Record<string, Source>;
  sameStudyGroups: SameStudyRecordGroup[];
}) {
  return (
    <article className="rounded-lg border border-slate-200 p-4">
      <header className="flex flex-wrap justify-between gap-2">
        <div>
          <h4 className="font-semibold">{candidate.name ?? "Unnamed candidate"}</h4>
          <p className="text-sm text-slate-600">{candidate.institution ?? "Institution unknown"}</p>
        </div>
        <span className="h-fit rounded-full bg-teal-50 px-3 py-1 text-xs text-teal-950">{human(candidate.disposition)}</span>
      </header>
      {sameStudyGroups.map((group) => (
        <p key={`${group.candidateIds.join("|")}|${group.publication}`} role="note" className="mt-3 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950">
          {sameStudyGroupingText(group)}
        </p>
      ))}
      {candidate.rationale && <p className="mt-3 text-sm">{candidate.rationale}</p>}
      {candidate.review?.rationale && <p className="mt-2 text-sm text-slate-600"><strong>Independent review</strong> {candidate.review.rationale}</p>}
      <dl className="mt-3 grid gap-2 rounded-md bg-slate-50 p-3 text-sm sm:grid-cols-2">
        <div><dt className="text-xs text-slate-600">Independent follow-up attempts</dt><dd>{candidate.independent_followup_attempts ?? "Unknown"}</dd></div>
        <div><dt className="text-xs text-slate-600">Independent follow-up source IDs</dt><dd className="break-all">{candidate.independent_followup_source_ids?.length ? candidate.independent_followup_source_ids.join(", ") : "None recorded"}</dd></div>
        <div><dt className="text-xs text-slate-600">Independent direct documents</dt><dd>{candidate.independent_direct_document_count ?? "Unknown"}</dd></div>
        <div><dt className="text-xs text-slate-600">Supported direct documents</dt><dd>{candidate.supported_direct_document_count ?? "Unknown"}</dd></div>
        <div><dt className="text-xs text-slate-600">Independent validation gate</dt><dd>{candidate.independent_validation_satisfied === undefined ? "Unknown" : candidate.independent_validation_satisfied ? "Satisfied" : "Not satisfied"}</dd></div>
        {candidate.publication_blocker && <div><dt className="text-xs text-slate-600">Publication blocker</dt><dd>{candidate.publication_blocker}</dd></div>}
      </dl>
      {candidate.evidence_attribution && (
        <p className="mt-2 rounded-md bg-amber-50 p-3 text-sm text-amber-950">
          Publication authorship: {human(candidate.evidence_attribution.publication_authorship)}. Study method: {human(candidate.evidence_attribution.study_method)}. Individual instrument operation: {human(candidate.evidence_attribution.individual_instrument_operation)}.
        </p>
      )}
      <dl className="mt-3 grid gap-2 rounded-md bg-slate-50 p-3 text-sm sm:grid-cols-2">
        {candidateDimensions(candidate).map(([label, value]) => (
          <div key={label}><dt className="text-xs text-slate-600">{label}</dt><dd>{human(value)}</dd></div>
        ))}
      </dl>
      {candidate.unresolved_reason && <p className="mt-3 text-sm text-amber-900">{human(candidate.unresolved_reason)}</p>}
      {!!candidate.unresolved?.length && <ul className="mt-3 list-disc pl-4 text-sm text-amber-900">{candidate.unresolved.map((item, index) => <li key={index}>{item}</li>)}</ul>}
      {!!candidate.claims?.length && (
        <details className="mt-3 rounded-md border border-slate-200 p-3">
          <summary className="cursor-pointer text-sm font-medium">Review evidence ({candidate.claims.length})</summary>
          <ul className="mt-3 space-y-3">
            {candidate.claims.map((claim, index) => {
              const source = sources[claim.citation?.source_id ?? ""];
              const href = urlFor(source?.url);
              const verdict = candidate.review?.claim_verdicts?.[index];
              return (
                <li key={index} className="border-t border-slate-200 pt-3 text-sm">
                  <p className="font-medium">{human(claim.kind)} · {human(verdict)}</p>
                  <p className="mt-1">{claim.statement}</p>
                  {claim.publication?.title && <p className="mt-1 text-slate-600">{claim.publication.title}{claim.publication.doi ? ` · DOI ${claim.publication.doi}` : ""}</p>}
                  {claim.citation?.quote && <blockquote className="mt-2 break-words border-l-2 border-teal-700 pl-3 text-slate-700">{claim.citation.quote}</blockquote>}
                  <p className="mt-2 text-xs text-slate-600">{source?.locator ?? "Locator unknown"} · source date {claim.source_date ?? claim.source_year ?? "Unknown"} · retrieved {dateOnly(source?.retrieved_at)}</p>
                  {href && <a href={href} rel="noopener noreferrer" target="_blank" className="mt-1 block text-xs text-teal-800 underline">Open original source</a>}
                </li>
              );
            })}
          </ul>
        </details>
      )}
      {!!candidate.unresolved_sources?.length && (
        <details className="mt-3 rounded-md border border-amber-200 p-3">
          <summary className="cursor-pointer text-sm font-medium text-amber-900">Source gaps ({candidate.unresolved_sources.length})</summary>
          <ul className="mt-2 space-y-2 text-sm">
            {candidate.unresolved_sources.map((source, index) => <li key={index}>{source.question} · {human(source.status)}{source.url && <span className="mt-1 block break-all text-xs text-slate-600">{source.url}</span>}</li>)}
          </ul>
        </details>
      )}
    </article>
  );
}

function InvestigationResults({ state }: { state: Investigation }) {
  const [query, setQuery] = useState("");
  const [decision, setDecision] = useState("");
  const [sort, setSort] = useState("review");
  const results = state.research_result;
  const candidates = useMemo(() => {
    const term = query.trim().toLowerCase();
    const matches = (results?.candidates ?? []).filter((row) =>
      (!term || [row.name, row.institution, row.rationale, ...(row.claims ?? []).map((claim) => claim.publication?.title)]
        .some((value) => value?.toLowerCase().includes(term))) &&
      (!decision || row.disposition === decision),
    );
    if (sort === "name") matches.sort((left, right) => (left.name ?? "").localeCompare(right.name ?? ""));
    if (sort === "institution") matches.sort((left, right) => (left.institution ?? "").localeCompare(right.institution ?? ""));
    return matches;
  }, [results, query, decision, sort]);
  const sameStudyGroupsByCandidate = sameStudyRecordGroups(results?.candidates ?? []);

  if (!results) return null;
  const capturedSources = results.candidates?.length
    ? []
    : Object.entries(results.source_evidence ?? {}).filter(([, source]) => urlFor(source.url));
  const resultCandidateCount = results.candidates?.length ?? 0;
  const omittedPersistedCandidates = Math.max(0, (state.persistence?.candidate_count ?? 0) - resultCandidateCount);
  return (
    <section className={panel}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h3 className="font-semibold">Research findings</h3><p className="mt-1 text-sm text-slate-600">Review the evidence and decision for each researcher.</p></div>
        <button type="button" className={button} onClick={() => exportInvestigation(state)}>Export research report</button>
      </div>
      <div className="mt-4 grid gap-3 sm:grid-cols-[1.2fr_1fr_1fr]">
        <label className="text-sm">Search findings<input type="search" className={input} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Researcher, institution or study" /></label>
        <label className="text-sm">Decision<select className={input} value={decision} onChange={(event) => setDecision(event.target.value)}>
          <option value="">All decisions</option>
          <option value="supported_scientific_candidate">Supported</option>
          <option value="provisional">Provisional</option>
          <option value="rejected">Rejected</option>
          <option value="unresolved">Unresolved</option>
        </select></label>
        <label className="text-sm">Sort by<select className={input} value={sort} onChange={(event) => setSort(event.target.value)}>
          <option value="review">Review order</option><option value="name">Researcher</option><option value="institution">Institution</option>
        </select></label>
      </div>
      <p className="mt-3 text-sm text-slate-600">{candidates.length} of {results.candidates?.length ?? 0} candidates</p>
      {omittedPersistedCandidates > 0 && <p role="status" className="mt-2 rounded-md bg-amber-50 p-3 text-sm text-amber-950">Persistence receipt lists {omittedPersistedCandidates} candidate{omittedPersistedCandidates === 1 ? "" : "s"} not shown in the returned result lanes. Their review status is unavailable in this response; treat them as pending or unreviewed until reconciled.</p>}
      <div className="mt-3 space-y-3">
        {candidates.length ? candidates.map((candidate) => <CandidateCard key={candidate.lead_id} candidate={candidate} sources={results.source_evidence ?? {}} sameStudyGroups={sameStudyGroupsByCandidate.get(candidate.lead_id) ?? []} />) : (
          <p className="text-sm text-slate-600">{results.candidates?.length ? "No findings match these filters." : "No candidate findings were recorded."}</p>
        )}
      </div>
      <div className="mt-4 rounded-md bg-slate-50 p-3">
        <h4 className="text-sm font-medium">Recorded usage by stage</h4>
        {capturedSources.length > 0 && (
        <details className="mt-4 rounded-md border border-slate-200 p-3 text-sm">
          <summary className="cursor-pointer font-medium">Captured sources ({capturedSources.length})</summary>
          <p className="mt-2 text-slate-600">These captures contain no validated candidate claims.</p>
          <ul className="mt-2 space-y-2">
            {capturedSources.map(([id, source]) => (
              <li key={id}>
                <a href={urlFor(source.url)} target="_blank" rel="noopener noreferrer" className="break-all text-teal-800 underline">{source.url}</a>
                <p className="text-xs text-slate-600">{source.locator ?? "Locator unknown"} · retrieved {dateOnly(source.retrieved_at)}</p>
                <p className="break-all text-xs text-slate-600">Original SHA-256 {source.original_sha256 ?? "Unknown"} · retained-text SHA-256 {source.retained_sha256 ?? "Unknown"}</p>
              </li>
            ))}
          </ul>
        </details>
      )}
      <dl className="mt-2 grid gap-x-4 gap-y-2 text-sm sm:grid-cols-4">
          <div><dt className="text-xs text-slate-600">Stage</dt><dd>Product interpretation</dd></div>
          <div><dt className="text-xs text-slate-600">Model turns</dt><dd>{state.interpretation?.model_usage?.attempted_turns ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Input tokens</dt><dd>{state.interpretation?.model_usage?.input_tokens ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Output tokens</dt><dd>{state.interpretation?.model_usage?.output_tokens ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Stage</dt><dd>Research</dd></div>
          <div><dt className="text-xs text-slate-600">Model turns</dt><dd>{results.model_usage?.attempted_turns ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Input tokens</dt><dd>{results.model_usage?.input_tokens ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Output tokens</dt><dd>{results.model_usage?.output_tokens ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">PostgreSQL receipt status</dt><dd>{human(state.persistence?.status)}</dd></div>
          <div><dt className="text-xs text-slate-600">Receipt run ID</dt><dd className="break-all">{state.persistence?.run_id ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Receipt candidates</dt><dd>{state.persistence?.candidate_count ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Receipt claims</dt><dd>{state.persistence?.claim_count ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Receipt evidence</dt><dd>{state.persistence?.evidence_count ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Persistence replay</dt><dd>{state.persistence?.replayed === undefined ? "Unknown" : state.persistence.replayed ? "Yes" : "No"}</dd></div>
          <div><dt className="text-xs text-slate-600">Identity conflict candidate IDs</dt><dd className="break-all">{state.persistence?.identity_conflict_lead_ids?.length ? state.persistence.identity_conflict_lead_ids.join(", ") : state.persistence?.identity_conflict_lead_ids ? "None" : "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Record SHA-256</dt><dd className="break-all">{state.persistence?.record_sha256 ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Journal head SHA-256</dt><dd className="break-all">{state.persistence?.journal_head_sha256 ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Interpretation web attempts</dt><dd>{state.interpretation?.web_attempts ?? "Unknown"}</dd></div>
          <div><dt className="text-xs text-slate-600">Research web attempts</dt><dd>{results.web_attempts ?? "Unknown"}</dd></div>
        </dl>
      </div>
    </section>
  );
}

export function InvestigationWorkspace({
  initial, onStateChange,
}: {
  initial: Investigation;
  onStateChange: (state: Investigation) => void;
}) {
  const [state, setState] = useState(initial);
  const [selected, setSelected] = useState(initial.assignment_index ?? 0);
  const [warningsAcknowledged, setWarningsAcknowledged] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const lastAction = useRef(0);
  const active = activeStages.has(state.status);
  const assignments = state.interpretation?.assignments ?? [];
  const assignment = assignments[selected];
  const hasQueries = !!(assignment?.publication_queries?.length || assignment?.institution_queries?.length);
  const assignmentWarnings = state.interpretation?.warnings ?? [];
  const coverageBlockers = state.interpretation?.coverage_blockers ?? [];
  const legacyCoverageBlocker = assignmentWarnings.some((warning) =>
    warning.toLowerCase().includes("partial brochure coverage")
    && warning.toLowerCase().includes("omitted source-listed topics"),
  );
  const hasBlockingCoverage = coverageBlockers.length > 0 || legacyCoverageBlocker;
  const needsWarningAcknowledgement = assignmentWarnings.length > 0 && !hasBlockingCoverage;
  const canResearch = !active && !state.research_started && hasQueries && !hasBlockingCoverage && ["assignment_generated", "blocked"].includes(state.status);
  const failedInterpretation = state.status === "failed"
    && state.pending_step === "interpret"
    && state.interpretation_started
    && state.failure_type === "ProductInterpretationError";
  const canCancelPreDispatch = !active && !state.research_started && (
    state.status === "assignment_generated"
    || (state.status === "blocked" && state.pending_step === "interpret" && state.interpretation_started)
    || failedInterpretation
  );
  const canInterpret = !active && !state.interpretation_started && ["uploaded", "blocked"].includes(state.status);
  const canResume = ["failed", "interrupted", "cancelled"].includes(state.status)
    && !!state.pending_step && !failedInterpretation;

  useEffect(() => {
    if (!active || busy) return;
    const controller = new AbortController();
    const actionVersion = lastAction.current;
    let timer: ReturnType<typeof setTimeout>;

    async function poll() {
      let keepPolling = true;
      try {
        const latest = await readInvestigation(await fetch(`/api/workflow/runs/${state.run_id}`, {
          cache: "no-store", signal: controller.signal,
        }));
        if (controller.signal.aborted || actionVersion !== lastAction.current) return;
        setError("");
        setState(latest);
        onStateChange(latest);
        keepPolling = activeStages.has(latest.status);
      } catch (caught) {
        if (!controller.signal.aborted && actionVersion === lastAction.current) {
          setError(caught instanceof Error ? caught.message : "Could not refresh progress.");
        }
      }
      if (keepPolling && !controller.signal.aborted) timer = setTimeout(() => void poll(), 1200);
    }

    timer = setTimeout(() => void poll(), 600);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [active, busy, onStateChange, state.run_id]);

  async function perform(action: Action, acknowledgeWarnings = false) {
    lastAction.current += 1;
    setError("");
    setBusy(true);
    try {
      const latest = await readInvestigation(await fetch(`/api/workflow/investigations/${state.run_id}/actions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(action === "research"
          ? {
            action,
            assignment_index: selected,
            ...(acknowledgeWarnings ? { acknowledge_assignment_warnings: true } : {}),
          }
          : { action }),
      }));
      setState(latest);
      onStateChange(latest);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The investigation action did not finish.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <section className={panel}>
        <div className="flex flex-wrap justify-between gap-3">
          <div>
            <h3 className="text-xl font-semibold">{state.family ?? "Brochure investigation"}</h3>
            {state.manufacturer && <p className="mt-1 text-sm text-slate-600">{state.manufacturer}</p>}
            <p className="mt-2 break-all font-mono text-xs text-slate-600">{state.run_id}</p>
          </div>
          <span aria-live="polite" className="h-fit rounded-full bg-teal-50 px-3 py-1 text-sm text-teal-950">{human(state.status)}</span>
        </div>
        {(state.research_result?.mode ?? state.mode)?.includes("synthetic") && <p className="mt-3 text-sm font-medium text-amber-900">Synthetic test fixture</p>}
        {state.request?.limits && (
          <dl className="mt-4 grid gap-3 rounded-md bg-slate-50 p-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
            {limitFields.map(({ key, label }) => <div key={key}><dt className="text-xs text-slate-600">{label}</dt><dd>{state.request?.limits?.[key] ?? "Unknown"}</dd></div>)}
          </dl>
        )}
        {state.blocker && <p role="status" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-950">{state.blocker}</p>}
        {state.failure_type && <p className="mt-3 text-sm text-red-900">Stage failure · {state.failure_type}</p>}
        {state.research_result?.blocked_stage && <p className="mt-3 text-sm text-amber-900">Engine stopped during {human(state.research_result.blocked_stage)}{state.research_result.error_category || state.research_result.error_type ? ` · ${human(state.research_result.error_category ?? state.research_result.error_type)}` : ""}</p>}
        {error && <p role="alert" className="mt-3 rounded-md bg-red-50 p-3 text-sm text-red-900">{error}</p>}
        <div className="mt-4 flex flex-wrap gap-2">
          {canInterpret && <button type="button" className={primary} disabled={busy} onClick={() => void perform("interpret")}>Generate cited assignment</button>}
          {active && <button type="button" className={button} disabled={busy || !!state.cancel_requested} onClick={() => void perform("cancel")}>{state.cancel_requested ? "Cancellation requested" : "Cancel investigation"}</button>}
          {canCancelPreDispatch && <button type="button" className={button} disabled={busy} onClick={() => void perform("cancel")}>Cancel investigation</button>}
          {canResume && <button type="button" className={button} disabled={busy} onClick={() => void perform("resume")}>Resume saved stage</button>}
        </div>
      </section>

      {state.interpretation && (
        <section className={panel}>
          <h3 className="font-semibold">Cited research assignment</h3>
          {state.interpretation.coverage?.total_pages !== undefined && <p className="mt-1 text-sm text-slate-600">Brochure pages included in interpretation {state.interpretation.coverage.included_pages ?? 0} of {state.interpretation.coverage.total_pages}</p>}
          {!!state.interpretation.warnings?.length && <ul className="mt-3 list-disc space-y-1 pl-4 text-sm text-amber-900">{state.interpretation.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>}
          {!!coverageBlockers.length && <div role="alert" className="mt-3 rounded-md bg-red-50 p-3 text-sm text-red-950"><p className="font-medium">Research is blocked until required product coverage gaps are resolved.</p><ul className="mt-2 list-disc space-y-1 pl-4">{coverageBlockers.map((blocker, index) => <li key={index}>{blocker}</li>)}</ul></div>}
          {legacyCoverageBlocker && !coverageBlockers.length && <p role="alert" className="mt-3 rounded-md bg-red-50 p-3 text-sm text-red-950">Research is blocked until required product coverage gaps are resolved.</p>}
          {assignments.length > 1 && <label className="mt-4 block text-sm font-medium">Product assignment<select className={input} value={selected} onChange={(event) => { setSelected(Number(event.target.value)); setWarningsAcknowledged(false); }}>
            {assignments.map((item, index) => <option key={index} value={index}>{[item.manufacturer, item.product_family].filter(Boolean).join(" · ") || `Product ${index + 1}`}</option>)}
          </select></label>}
          {assignment ? (
            <>
              <p className="mt-3 text-sm font-medium">{assignment.product_family}{assignment.instrument_category ? ` · ${assignment.instrument_category}` : ""}</p>
              <pre className="mt-3 max-h-[28rem] overflow-auto whitespace-pre-wrap break-words rounded-md bg-slate-50 p-3 text-sm leading-6">{state.interpretation.assignment_texts?.[selected]}</pre>
              {!hasQueries && <p className="mt-3 text-sm text-amber-900">The selected assignment contains no grounded research queries.</p>}
              {needsWarningAcknowledgement && <label className="mt-4 flex items-start gap-2 text-sm text-slate-800"><input type="checkbox" className="mt-1" checked={warningsAcknowledged} onChange={(event) => setWarningsAcknowledged(event.target.checked)} /><span>I reviewed the assignment warnings and accept its documented scope limits. This does not resolve any required coverage blocker.</span></label>}
              {hasBlockingCoverage && <p className="mt-3 text-sm font-medium text-red-950">Correct the assignment before starting research.</p>}
              {canResearch && <button type="button" className={`${primary} mt-4`} disabled={busy || (needsWarningAcknowledgement && !warningsAcknowledged)} onClick={() => void perform("research", warningsAcknowledged)}>Approve assignment and start research</button>}
            </>
          ) : <p className="mt-3 text-sm text-slate-600">No usable assignment was generated.</p>}
        </section>
      )}

      <section className={panel}>
        <h3 className="font-semibold">Investigation progress</h3>
        <ol className="mt-3 space-y-3">
          {(state.progress ?? []).map((event, index) => <li key={index} className="border-l-2 border-teal-200 pl-3 text-sm">
            <p className="font-medium">{human(event.stage)}</p>
            <p className="mt-1 text-slate-600">{event.message}</p>
            {event.occurred_at && <time dateTime={event.occurred_at} className="mt-1 block text-xs text-slate-500">{event.occurred_at.slice(0, 19).replace("T", " ")} UTC</time>}
          </li>)}
        </ol>
      </section>
      <InvestigationResults key={state.run_id} state={state} />
    </>
  );
}
