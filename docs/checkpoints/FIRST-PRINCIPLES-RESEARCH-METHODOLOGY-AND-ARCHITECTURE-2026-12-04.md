# Scientra — First-Principles Research Methodology and Agent Harness Architecture

**Status:** proposal for owner review; no implementation authorized or performed
**Date:** 4 December 2026
**Repository snapshot:** `codex/keenable-tinyfish-retrieval` at `66e45d34ea0a85bd15473df9fb8a1353bf442ca8`, synchronized with origin. The existing untracked `inputs/` directory was preserved.

## A. Executive diagnosis

Scientra has accumulated capable pieces—product profiles, adaptive discovery, web and publication retrieval, durable source observations, bounded subprocesses, validators and structured dossiers—but the current canonical product flow still allocates expensive research through a hand-built funnel. The funnel's selection rule is a sum of lexical seed markers and fixed weights applied to a model-produced screen record; only the top `max_candidates` reach screening, and only the top screened rows use the investigation slots. That mechanism can reward a collection of indicators without asking whether the whole situation supports a material, timely, manufacturer-specific commercial hypothesis.

The evidence supports a **confirmed design constraint**, not yet a proven causal claim that this constraint explains weak commercial outcomes. In the 4 December bounded Sputtering run, the system reached 30 raw seeds, screened four and investigated two; it produced one complete dossier and one partial dossier, with zero qualified buyers. The chosen candidates were Ajay Soni (funding signal but no established sputtering need) and D. Pamu (relevant methods and a shared QPREP400, but a cited project ended in 2020 and no unmet requirement was established). Anand Das and Sanjay Singh were screened and deferred at the investigation cap. This outcome is consistent with poor comparative selection, weak candidates, limited budget, and incomplete evidence. It does not distinguish among those causes.

The artifact also shows promising cases that deserved *different questions*, not automatic promotion: two C-MET signals (active sputtering recruitment and a MeitY project), IIT Bhilai's DC sputtering tender alongside an existing RF/DC/HiPIMS facility, IIT Ropar's multi-source RF/DC tender and aligned lab, and IISc's planned 200-mm-compatible cleanroom. The retained candidate-waterfall artifact has one omitted IIT Ropar tender seed and multiple alias rows; the post-run correction report describes an offline fix to retain consolidated representatives and aliases in the final waterfall. The exact run artifact predates or does not fully reflect that corrected reporting behavior. None of these cases, on the available evidence, can be called a qualified purchase opportunity.

The recommended direction is **not a rewrite yet**. Keep the current system as the baseline while prototyping one persistent research agent that owns the commercial/scientific reasoning loop and can call the existing retrieval, scientific and evidence tools. Replace automatic numerical slot allocation experimentally with model-led comparative research decisions over concise, evidence-backed candidate state. Keep deterministic code responsible for provenance, identity integrity, temporal calculations, schemas, safe retrieval, cancellation, budgets, and publication gates. Keep independent factual review, but make it claim- and risk-focused, and do not represent missing evidence as a negative finding.

**Readiness:** good enough to design a controlled offline experiment; not enough evidence to freeze a replacement architecture or claim autonomous commercial reliability. Do not begin implementation until this proposal is reviewed. Do not launch another product campaign as part of this report.

## B. Existing architecture audit

### Actual execution path

The current canonical route in `backend/app/research_harness/canonical_pipeline.py` is approximately:

```mermaid
flowchart LR
  A[Brochure → product profile] --> B[Adaptive multi-strategy discovery]
  B --> C[Alias consolidation]
  C --> D[Seed lexical priority + top-N cutoff]
  D --> E[Bounded model screening]
  E --> F[Screen fields converted to fixed weights]
  F --> G[Investigation slot promotion]
  G --> H[Verified author publications for identified researchers]
  H --> I[Identified researcher investigation]
  G --> J[Optional isolated broad paper enrichment for unresolved identities]
  J --> K[Unresolved candidate investigation]
  I --> L[Independent validator subprocess]
  K --> L
  L --> M[Contract-checked dossier / partial states]
  C -. evidence-linked aliases .-> N[(Persisted source, publication, observation, decision state)]
  H --> N
  I --> N
  L --> N
```

The diagram is a simplification of the implementation; it does not imply every stage runs for every candidate. The adaptive planner chooses among a finite strategy set (researcher, emerging demand, funding, infrastructure and agent-generated) and persists a decision trace. The choices are therefore **adaptive within bounded strategy lanes**, not unrestricted source- and question-level planning. It can stop or replan, but the seed generation prompts and downstream waterfall impose shape and priority.

### Decision points and context limits

| Area | Current behavior observed in source | Consequence to test |
|---|---|---|
| Discovery | `adaptive_planner.py` asks a planner to choose a strategy; strategy templates return candidate arrays and use separate agent calls. Up to `min(8, strategies + 2)` planning rounds. | Additional planner calls and lane prompts may improve coverage, or may spend budget creating more seeds rather than resolving a commercial uncertainty. |
| Pre-screen gate | `rank_seeds_for_investigation()` adds `score_seed_for_promotion()` to `_screen_priority_score()`. `selected_seeds` is the top `max_candidates` by that rank. | Lower-ranked candidates cannot be recovered by later context unless they fit the top-N population. This is a hard research-allocation decision. |
| Seed score | `score_seed_for_promotion()` uses keyword groups for recruitment, funding, product-adjacent methods, equipment/facility changes and generic research terms, plus a reported-date bonus and a completed-purchase penalty. | Contextual distinctions are lost; keyword negation handling is local-window based. A relevant technical contact and a distinct purchase opportunity may be mixed in the same ordering. |
| Screen | `_V1_SCREEN_PROMPT` allows at most two searches and emits a compact categorical record. It appropriately says scientific fit is not buying intent and incomplete evidence is not an affirmative mismatch. | Two calls may be enough for clear cases but too little for a tender status check, an equipment access check or an ambiguous lab/project relationship. |
| Promotion | `_screen_priority_score()` adds fixed values for model categories (fit, recency, programme, lab development, equipment gap, financing, procurement, source quality and investigation value). Ties are deterministically broken by ID. | A contextual assessment becomes an additive score. The resulting ranking may mask interactions, such as a high fit with adequate equipment versus a weaker fit but a formal tender. |
| Investigation | `_V1_INVESTIGATE_PROMPT` permits at most six retrieval calls including author publications, requires incremental observation and decision-journal tools, prescribes first-call author retrieval when verified publications are absent, and stops after the principal questions or two unsuccessful checks. | Publication verification and evidence logging protect attribution and auditability, but they can consume the limited call allowance or distract from tender/status checks. The two-failed-check rule may stop on provider failure rather than research saturation. |
| Scientific enrichment | Identified promoted researchers receive author-specific retrieval and investigation before optional topic-level batch enrichment. Unresolved promoted candidates may use broad enrichment, isolated in a subprocess with a stage timeout and progress evidence. | The corrected path reduces a broad-extraction dependency. The bounded Sputtering run reused seed publications and skipped batch extraction, so it did not live-verify the broad-extraction timeout path. |
| Validation | Each promoted dossier gets a separate validator worker with up to seven model iterations and bounded timeout. Its context includes structured scientific records, all scoped observation groups, contradictions, source IDs/URLs/quotes, topic evidence marked unattributed, and only the first 900 characters of investigator narrative. | Structured evidence coverage is substantially better than “first ten observations”, but useful hypothesis revisions or nuances appearing only later in the narrative may be dropped. Validator behavior and timeout robustness need controlled evaluation. |
| Finalization | Investigation and validation status are separate; protected no-tool synthesis and incomplete validator reports exist. Dossier generation is distinct from buying qualification. | Preserve these contracts. Tests and prior bounded live evidence are not proof of every terminal path or full production reliability. |

Code references: [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:51) (screen and investigator prompts), [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:192) (seed scoring), [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:234) (screen weights), [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:265) (combined ranking), [adaptive_planner.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/adaptive_planner.py:242) (planning loop), [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:1600) (consolidate then prefilter), [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:1690) (identified researcher ordering), [canonical_pipeline.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/canonical_pipeline.py:825) (validator packet), and [paper_intelligence.py](/Users/devayushrout/Desktop/scientra/backend/app/research_harness/paper_intelligence.py:718) (isolated optional enrichment).

### What the retained PREVAC Sputtering case says

The report records 30 discovered seeds, 28 consolidated opportunities, four screened candidates, two investigations, one complete validator, one validator timeout, one completed dossier, one partial dossier, zero qualified buyers and zero actionable purchases. The earlier Sputtering run had three of five promotion slots occupied by Kannur aliases; evidence-linked consolidation is an appropriate correction to that specific identity failure, although that earlier run does not validate overall opportunity quality.

Important traces in `candidate-waterfall-complete.json`:

| Candidate / signal | Retained disposition | What is established and not established |
|---|---|---|
| Ajay Soni, IIT Mandi / ANRF award | Rank 1, promoted, score 26 | Awarded project context was found; sputtering use, equipment budget, current facility access, capability gap and purchase intent were not established. Investigation was partial and validator timed out. |
| D. Pamu, IIT Guwahati / BRNS AlN RF-window project | Rank 2, promoted, score 21 | DC/RF experience and shared QPREP400 listed; cited project ended 31 Mar 2020. No project-linked unmet need or purchase pathway established. Validator correctly retained the historical-date contradiction and unrelated 2025 tender caveat. |
| Anand Das, IISc MRC / CEFIPRA thin films | Rank 3, screened and deferred at investigation capacity, score 18 | Relevant methods and project context, but existing operational DC/RF sputtering and no verified procurement; author identity attribution was unresolved. This is a worthwhile “what distinct requirement, if any?” question, not proof of buyer quality. |
| Sanjay Singh, IIT BHU / quantum and advanced materials | Rank 4, screened and deferred at investigation capacity, score 14 | Role/science context existed, but sputtering use, funding, procurement, author identity and buying intent were unverified. |
| C-MET / sputtering recruitment and TH/SP/087 | Ranks 29 and 31, deferred for bounded capacity | One signal is active technical recruitment for DC/RF sputtering consultancy work; another is a MeitY-sponsored thin-film/surface-plasmon project through 2029. The artifacts do not establish equipment destination, instrument requirement or whether the need is for equipment versus services. |
| IIT Bhilai / tender `IITBh/Goods/MSME/2026-27/504` | Seed rows at ranks 37/43/45 deferred; aliases remain distinct in the run output | Official notice described a DC system; the institute's CIF also lists RF/DC/HiPIMS equipment. Current tender status, technical specification, destination, whether this is complementary, and contact are unresolved. |
| IIT Ropar / multi-source RF/DC tender | Candidate waterfall marks one procurement representative omitted; associated researcher and contact variants consolidated into aliases | Tender plus a lab's combinatorial RF/DC work gives strong product/application context. Status/award and decision contact were not established. This is exactly why opportunity identity must preserve multiple contacts while not allocating several deep slots to one purchase. |
| IISc / 200-mm cleanroom plan | Rank 35, deferred for bounded capacity | Facility plan is evidenced, but sputtering is not shown as a requirement and no deposition-tool lead or technical specification was identified. |

Evidence source: [PREVAC Sputtering live validation report](/Users/devayushrout/Desktop/scientra/docs/checkpoints/PREVAC-SPUTTERING-LIVE-VALIDATION-2026-12-04.md:5), [retained commercial summary](/Users/devayushrout/Desktop/scientra/docs/checkpoints/PREVAC-SPUTTERING-COMMERCIAL-SUMMARY-2026-12-04.md:1), [final accounting corrections](/Users/devayushrout/Desktop/scientra/docs/checkpoints/FINAL-ACCOUNTING-CORRECTIONS-2026-12-04.md:10), and the retained run directory `evaluations/v1_runs/bounded_live_validation_2026-12-04/prevac_sputtering/`. Rank values above describe the retained waterfall artifact; it includes an omitted IIT Ropar row as an explicit omission, so its ranking record is incomplete. The separate corrections report documents later output accounting fixes. Do not treat these ranks as a gold commercial judgment.

### Confirmed failures versus open hypotheses

**Confirmed:**

- Slot allocation uses lexical markers and manually assigned category weights; a model's compact screen assessment is converted back into a single sum.
- The system can defer candidates before an investigator examines the question that matters to them.
- The specific live run produced one partial investigation and one validator timeout. It recorded one call with unknown usage; actual external invoice cost and model inference cost were unknown.
- Broad batch extraction was skipped in the bounded live run. The run does not establish live success of its timeout/cancellation path.
- Previous alias duplication consumed investigation capacity in an earlier evaluation, motivating consolidation before allocation.

**Not proven:**

- That scoring, a short call limit, explicit evidence journals, isolated investigators, or independent review caused the absence of qualified buyers.
- That a single persistent agent will make better decisions, use fewer tokens, or discover stronger opportunities.
- That C-MET, IIT Bhilai, IIT Ropar, IISc, Anand Das or Sanjay Singh would produce a buyer if investigated.
- That zero buyers means poor commercial output; the evidence supports zero in this bounded population, and that may be correct.

The strongest explanatory candidates are retrieval/population quality, seed identity and opportunity fragmentation, thin initial evidence, a two-investigation cap, short role prompts, information handoffs, and insufficient time to validate equipment destination/status. These are competing hypotheses, not a finding.

## C. Commercial research methodology

### Define the object: a commercial lead is a reasoned account-level opportunity

Keep these entities separate: researcher/contact, laboratory or facility, organization, project/programme, procurement event, equipment asset, and product-specific commercial opportunity. One project may have multiple useful contacts; one institution may contain many unrelated labs and buying processes. Only merge opportunities when shared project/procurement/facility/application evidence supports the relationship, and retain all associated people, contacts, evidence and roles.

A useful lead is not “a researcher who publishes in the category”. It is an evidence-backed explanation of a *specific account or opportunity*: what the group is doing now, what instrumentation the work actually requires, what existing equipment or access is relevant, what distinctive need may remain, why the manufacturer fits, what commercial event or engagement makes action worthwhile, and what is unknown or contradicted. A qualified buyer is a much narrower finding; do not force one to exist.

### Reasoning sequence for the model (method, not a rigid tool sequence)

1. **Understand the manufacturer:** extract documented capabilities, configurations, intended applications, sample/substrate size, process control, throughput, integration and exclusions from issued brochures and source records. Mark unlisted or configuration-dependent details unknown. Never invent performance claims.
2. **Establish entities and temporal anchors:** distinguish current role from publication-time affiliation; capture event date, publication date, source date, retrieval date, start/end dates, status and status confidence. “No recent mention” is not proof that a project or instrument ended.
3. **Build the scientific picture:** determine actual experimental workflow, materials/devices, methods, scales, process sequence and whether deposition is central or incidental. Prefer relevant full-text methods/results where accessible; label abstract/title-only scope. Separate publication attribution from institutional and equipment claims.
4. **Build installed-base/access picture:** identify lab-owned, shared-facility, outsourced, inherited, prior-institution and planned equipment separately. Record model/configuration, owner, operational status, access rules, date and source. A service page or facility listing proves availability/listing, not that the group has adequate access or a constraint.
5. **State hypotheses and alternatives:** examples include incremental system, different configuration, expansion, replacement, shared facility, outsourcing, indigenous build, technical engagement, application partnership, or no current opportunity. Attach each hypothesis to evidence and uncertainty.
6. **Choose a material next question:** select the retrieval action most likely to change the decision—such as current tender status, equipment destination, award, lab access, grant destination, technical specification, or whether an experimental method belongs to the named group. Compare value against time/resource cost and competing opportunities. A failed source is “unknown”, not “no”.
7. **Seek contradictions and update:** check known equipment, completed procurement, adequate shared access, expired projects, changed affiliations, in-house builds and alternative processes. Revise the hypothesis, preserve the prior reasoning and its evidence, and avoid repeating a resolved query.
8. **Stop with a reason:** stop when the central scientific/product fit and commercial question are resolved enough for an action, when remaining unknowns cannot be resolved within budget, or when another lead has higher expected research value. Preserve revisit conditions.
9. **Verify claims then synthesize:** review material identity, date, attribution, equipment, capability and procurement claims against primary sources when possible. Produce an evidence-grounded dossier even when the answer is “hold”, “technical engagement only”, “unresolved” or “no current rationale”.

### Evidence dimensions are qualitative, separate judgments

- **Scientific relevance:** fit between actual experimental work and documented product capability.
- **Capability-gap confidence:** evidence that the current method/equipment/access falls short of a specific requirement; distinguish explicit limitation, strong inference and hypothesis.
- **Buying confidence:** evidence of a distinct acquisition route, funding allocation, approved requirement, active procurement or independently confirmed intention. Do not infer from grant totals, publications, old installations or a technical fit.
- **Outreach value:** whether a salesperson has a credible, useful reason to contact now, including technical qualification, demonstration, application discussion, or future planning.
- **Research confidence/completeness:** evidence quality, coverage and execution status; separate from commercial confidence.

Do not sum these dimensions. If customers request a numeric buying-confidence display, test whether calibrated labels plus an explanation are clearer. Any number must be secondary to evidence and uncertainty and validated against expert judgments. Do not make it a research gate.

### Minimal dossier contract

Required core: identity/account/opportunity scope; current research or procurement context and date; manufacturer-specific fit rationale; installed-base/access status; inferred or documented gap; commercial pathway/timing; recommended next action; evidence links with exact locator/excerpt and source/retrieval dates; contradictions; unknowns; research/validation status. Optional detail can cover technical configuration, publication methods, consortium roles and named contacts. Dossier generation must never imply L4/L5 qualification; L6 requires human sales confirmation under current project rules.

## D. External agent architecture research

The Agent Reach skill was read and its configured command route checked. `agent-reach` is not installed on this host (and therefore `mcporter`/its Exa route was unavailable). I used the connected public web-search service as a fallback and relied on primary documentation or first-party engineering posts; this is not a complete multi-platform survey. Current sources consulted:

- Anthropic describes a spectrum from augmented LLMs to workflows and autonomous agents, recommends starting with the simplest system that satisfies the need, and emphasizes tool design and evaluation. Its multi-agent research report documents an orchestrator/worker example and notes cost and context tradeoffs; results on its own internal evaluation do not establish Scientra performance. [Building effective agents](https://www.anthropic.com/research/building-effective-agents), [multi-agent research system](https://www.anthropic.com/research/multi-agent-research-system), [effective context engineering](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents).
- OpenAI's current developer material documents agent tool calls, conversation/state options and tracing/evaluation surfaces in its APIs/SDK. This shows available implementation patterns, not that an OpenAI framework should replace Scientra's Hermes integration. [Building agents](https://developers.openai.com/tracks/building-agents), [Responses migration and state](https://developers.openai.com/api/docs/guides/migrate-to-responses), [Agents SDK](https://developers.openai.com/learn/agents).
- LangGraph documentation describes checkpointed state, recovery and durable execution. It also warns implicitly through replay semantics that interrupted work may re-execute model/tool actions unless side effects are handled idempotently. Scientra already has process and evidence persistence; adopting a graph runtime would be a separate design decision, not a prerequisite. [Persistence](https://langchain-ai.github.io/langgraph/concepts/persistence/), [durable execution](https://langchain-ai.github.io/langgraph/concepts/durable_execution/).
- Anthropic's public agent-evaluation guidance emphasizes traces and task-specific success dimensions. This aligns with evaluating opportunity quality and process correctness separately. [Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents).

**Implication for Scientra (inference):** a persistent primary agent with selective subagents is a reasonable *experiment*, not a settled target. It could reduce lossy handoffs and give one model responsibility for comparing opportunities. A fixed workflow remains valuable around execution guarantees and deterministic gates. Multi-agent work is most defensible where independent tasks are parallelizable or evidence volume needs isolated context; it is not justified just because there are seven responsibilities in the original blueprint. No external source demonstrates that the existing Hermes harness is inherently unsuitable.

No Gemini, PydanticAI or Hermes-internals architectural claim is made here: no adequate primary-source audit was completed for those systems within this report. The absent Agent Reach CLI and lack of an explicit Gemini/Hermes source review are limitations, not grounds for framework recommendations.

## E. Component disposition matrix

| Component | Proposal | Reason and evidence boundary |
|---|---|---|
| Lexical seed score | **Replace in prototype** | It gates entry into screens using lexical groups and date presence. Compare model-led opportunity judgment against this baseline; keep only non-commercial integrity checks in deterministic code. |
| Hardcoded screen weights | **Replace in prototype** | Fixed additive values compress context into a ranking. Preserve screen facts/evidence as structured context; have the model compare whole opportunity hypotheses. |
| Top-N prefilter | **Redesign** | Necessary to control cost, but a hard unseen cutoff hides candidates. Prefer staged sampling/triage and a persistent deferred queue with revisit triggers. Test recall at equal budgets. |
| Mandatory technical screen | **Make optional/adaptive** | Reject only on affirmative mismatch or hard identity/scope error. Allow investigator to inspect evidence directly when screening would add no value; keep cheap triage where broad pools demand it. |
| Adaptive discovery planner | **Retain, simplify** | It already replans and records strategy trace. Test one controller directly choosing source/question from observed evidence rather than selecting among fixed lanes. |
| Fixed research strategies | **Make optional** | They provide source coverage but constrain inquiry to researcher/funding/infrastructure lanes. Keep as tool suggestions or fallback prompts, not compulsory passes. |
| Broad scientific enrichment | **Make optional** | Topic-level extraction can help unresolved identity/application questions but was previously a blocking concern. Keep isolated, bounded, status-bearing, and non-blocking; author retrieval remains callable. |
| Author/publication retrieval | **Retain as tool; remove sequence mandate** | Verified author IDs, DOI, work and publication-time affiliation are valuable. Use when identity/science questions justify it; never require it before a tender-status check. |
| Separate investigation workers | **Replace experimentally with persistent primary agent** | Per-candidate workers isolate failures but fragment comparative judgment and restart context. Keep process isolation at run/tool boundary; optional targeted investigator subagents only if measured benefit. |
| Independent validation | **Retain, redesign its task** | A distinct verifier can check material claims and contradictions. Review claim ledger/evidence directly; avoid an ungrounded second buying score or needless full validation of trivial candidates. |
| Buying confidence and outreach priority | **Redesign presentation; retain distinction** | Separate “purchase evidence” from “worth engaging”. Prefer qualitative evidence-backed status; do not tune thresholds or collapse the concepts. |
| Opportunity consolidation | **Retain, improve evidence visibility** | Prior alias slots show value. Link only on evidence of same project/procurement/opportunity; preserve researchers, roles and evidence. Never institution-only merge. |
| Researcher identity verification | **Retain** | Attribution and current affiliation errors can corrupt both science and outreach. Maintain publication-time and current affiliation as separate observations. |
| Evidence persistence/provenance | **Retain** | Essential to resumability, citation and audit. Source quote, locator, retrieval date, status, scope and original record remain immutable. |
| Mandatory decision-journal calls | **Simplify** | A journal aids explainability but per-finding calls spend tool budget and can make the model serve the schema. Persist controller actions and rationale automatically; require explicit hypotheses/decision updates at meaningful state transitions, not every source. |
| Mandatory observation calls | **Retain capability; automate capture where possible** | Evidence must persist incrementally. Prefer tool wrappers that persist retrieval result metadata on successful fetch, with model-authored claim links, rather than requiring a second manual logging action after each read. Do not invent claims from retrieval. |
| Context construction | **Redesign** | Keep a compact rolling research state plus just-in-time source/evidence retrieval. Do not truncate the narrative arbitrarily when structured facts or hypothesis changes are material; pass claim ledger and selected reasoning revisions. |
| Dossier finalization | **Retain, simplify contract** | Protected synthesis must preserve complete/partial/failed research state and evidence. Make fields optional when unsupported; validate facts/provenance and prevent synthesis from starting new research. |
| Execution budgets/timeouts/cancellation | **Retain and strengthen** | Hard limits are harness duties. A deadline must terminate/cancel process trees and report unknown in-flight provider usage; preserve partial evidence. |
| Tool reliability and recovery | **Retain** | Use typed results with success/partial/blocked/timeout/malformed status, bounded retry/fallback, idempotency and provenance. A timeout is not a negative finding. |
| Research persistence | **Retain existing stores; defer expansion** | Continue runs from opportunity state and avoid duplicate work. Do not add a vector DB or monitoring platform absent evidence that current durable evidence retrieval fails. |
| Seven logical responsibilities | **Simplify into one controller + tools + verifier** | Responsibilities need not be separate agents/services. Keep specialist delegation optional and evidence-triggered. |

## F. Proposed target architecture

```mermaid
flowchart TB
  P[Manufacturer brief + issued product documents] --> C[One persistent research controller]
  C <--> S[(Opportunity research state and evidence ledger)]
  C --> T[Existing reliable tools]
  T --> T1[Web search / fetch / source read]
  T --> T2[OpenAlex identity and publication retrieval]
  T --> T3[Product profile and capability lookup]
  T --> T4[Existing opportunity/equipment/procurement evidence]
  T1 --> S
  T2 --> S
  T3 --> S
  T4 --> S
  C -. selective delegation when parallel benefit is explicit .-> D[Optional isolated specialist]
  D --> S
  C --> V[Independent claim verifier]
  S --> V
  V --> C
  C --> F[Bounded synthesis: complete / partial / failed]
  S --> F
  F --> G[Deterministic evidence, schema, temporal and qualification gates]
  G --> O[Evidence-backed dossier + revisit conditions]
```

The boxes are responsibilities, not new services. First prototype can run inside an isolated evaluation entry point and reuse the current Hermes/model adapter, Keenable/TinyFish/OpenAlex/direct fetch, product-profile parser, source/observation stores, process watchdog and structured dossier/validator code. Do not add providers, databases or framework dependencies.

### Research state contract (conceptual; no schema migration proposed)

At minimum retain:

- run/product assignment, geography, cutoff, resource budget and execution state;
- candidate and opportunity IDs with entity relationships and explicit evidence connecting consolidated aliases;
- source records with URL, original capture/quote/locator, source date, retrieved time, status/scope and provider;
- claims linked to supporting and contradictory evidence, with fact/inference/hypothesis type and temporal interval;
- current scientific, installed-base, capability-gap and commercial hypotheses, plus revisions and confidence rationale;
- question/action history, result, failure status, cost and reason to stop/revisit;
- investigator/validator/finalizer state independently marked complete, partial, failed or not run;
- dossier disposition and qualification level with deterministic policy gate.

### Responsibilities: model and harness

**Primary model/controller:** product-specific scientific interpretation; entity-level research question formation; hypothesis generation/revision; deciding next source/tool; cross-opportunity prioritization; relevance and gap reasoning; choosing whether to delegate; deciding sufficient evidence/stop; commercial synthesis and action recommendation.

**Harness:** credential-safe tool execution; provider isolation, deadlines, process-tree termination and cancellation; per-call and total resource budgets; progress and evidence persistence; source retrieval/provenance; stable ID and alias integrity; date/status calculations; allowed-source controls; structured output validation; recovery/retry policy; observation of actual versus unknown usage; deterministic qualification constraints and audit.

**Optional specialist:** only when the controller identifies genuinely separable work (e.g. resolve an active procurement's status while a different researcher independently analyzes relevant publication methods). Each delegation returns claim/evidence references and uncertainty, not a standalone commercial verdict. The controller reconciles conflicts.

**Independent verifier:** receive the material claim ledger, original supporting/contradictory evidence, provenance and product source claims. Challenge identity, date, attribution, equipment/access, capability, grant destination, procurement lifecycle and sales recommendation. It may ask for a targeted check but may not silently convert unknown to negative. Run at selected high-risk/high-value checkpoints and before external-facing dossier publication; test this against always-on validation.

### Execution policy

Use one overall deadline/token/call budget shared across planning, retrieval, optional specialists, verification and finalization. Individual tool calls have shorter deadlines. A timed-out subprocess must be terminated and waited on; retain already persisted observations. Record provider usage as unknown when not returned. Recover once only for bounded transient/malformed cases; stop a task that exceeds its allocation and synthesize partial status. No global mandatory order for author papers, equipment, funding or procurement. The agent chooses based on opportunity type, but may not bypass deterministic evidence capture, source restrictions, attribution rules, or stop budgets.

## G. Example adaptive research trajectories

These are reasoning sketches, not fixed templates. They refer to retained public evidence classes, not new live research.

1. **Historical grant, active scientist:** identify end date as historical and not infer current inactivity. Compare recent dated work, current role, new recruitment and equipment/access evidence. If new work entails a documented method or scale change, test for a product-specific unmet capability; otherwise preserve a technical relationship or hold. Revisit on a new project/recruitment signal.
2. **Active procurement (IIT Bhilai/Ropar type):** first establish official tender lifecycle, amendments, deadline, award/cancellation and technical schedule. Determine instrument destination, specifications, buyer/contact role and whether award is complete. Link related researcher/lab records to one purchase opportunity while retaining distinct contacts. An open tender is a current actionable procurement path, but fit/eligibility and product compliance remain unverified until sourced.
3. **Researcher with equivalent equipment (Anand Das type):** verify named identity and that listed equipment belongs to the current lab and remains operational/accessibly configured. Compare the actual research workflow to the equipment's documented configuration. Look for a distinct process need, capacity or expansion evidence. Stop or hold if existing facilities are adequate and no new requirement is evidenced.
4. **New facility (IISc plan type):** distinguish proposal/EOI from approved funded construction and actual equipment procurement. Investigate process scope, equipment packages, destination and decision roles. If no deposition requirement appears, retain as institutional watchlist and set a revisit trigger instead of attributing a specific tool to the cleanroom.
5. **Active technical recruitment/project (C-MET type):** verify dates, sponsoring organization, project scope, hiring status and whether the activity requires owning equipment, uses consultancy/services, or relies on another facility. The specific question is purchase versus service capacity; active sputtering does not answer it.
6. **Researcher has a strong scientific fit but unclear commercial pathway:** inspect only the methods/evidence needed to map capabilities, then ask whether a useful application/technical engagement exists. If an acquisition is unsupported, state “technical engagement, purchase unconfirmed” only where a concrete technical discussion is justified. Avoid an endless grant search.
7. **Potential installed base and external facility:** distinguish a listed facility from actual access, scheduling, configuration and adequacy for the target workflow. A service constraint can support a hypothesis, but it requires account-specific corroboration before claiming a gap.

## H. Experimental evaluation plan

The first experiment should be **offline, paired and trace-replay based**. Do not query research providers or call a live LLM until its budget and stop mechanism are verified and a separate run is authorized.

### Gold set and adjudication

Build a blinded, opportunity-centric set from retained records and dossiers across PREVAC MBE, PREVAC Sputtering and Korvus HEX. Include positive, negative and unresolved cases: historical versus current project; active researcher after old grant; adequate existing system; advanced requirement beyond basic system; new lab; relocation; shared facility; open and completed tender; funding without equipment allocation; manufacturer-specific fit; scientific relevance without outreach rationale; opportunity without named PI. Keep discovery names and benchmark outcomes out of model prompts for any discovery evaluation. Two domain reviewers independently label account/opportunity identity, evidence dates, source quality, fit, gap, buying status, outreach reason, action and uncertainty; adjudicate disagreements and report agreement.

### A/B comparisons

| Experiment | Controlled comparison | Primary question |
|---|---|---|
| A. Reasoning capability | Same model, same curated source packet and product brochure. Existing prompt/context versus concise evidence-led prompt/context, no retrieval. | Can the model correctly reason about chronology, equipment, fit and commercial distinctions when retrieval is held fixed? |
| B. Context/handoff | Same model and evidence, existing stage-fragmented packets versus persistent claim ledger + source excerpts + hypothesis history. | Does context continuity reduce dropped contradictions, repeated work and incorrect conclusions? |
| C. Prioritization | Same frozen candidate pools and same budget. Current score/top-N/slot flow versus controller's explicit comparative rationale and deferred queue. | Does research spend improve opportunity recall, decision value and useful distinct dossiers at equal cost? |
| D. Retrieval/execution | Same assignment, sources and budgets: canonical pipeline versus minimal persistent-agent prototype. | Which control loop retrieves more material evidence, handles failure, and produces better supported opportunities? Attribute results cautiously because architecture and tool-context differences interact. |
| E. Delegation/verification | Primary agent alone; optional specialist only on explicit separable work; verifier always-on versus risk-gated. | Does delegation/review materially reduce missed evidence or false claims enough to justify cost/latency? |

For every comparison, hold constant manufacturer input, geography, observation date/cutoff, evidence rights, model version where possible, source tools, call/token/wall-clock limits and case set. Randomize case order and prompt labels; prevent benchmark names from entering autonomous discovery context. Report model/provider versions and costs actually observed.

### Measures and success gates

Primary measures: domain-reviewer relevance precision/recall; unique opportunity recall; source-backed material-claim rate; correct dates/current status; accurate publication attribution; correct installed-base and capability-gap reasoning; unsupported purchase/funding/procurement claims; contradiction retention; actionability and recommended-contact rationale; opportunity-identity precision/recall; false merges; duplicate deep-investigation slots; defer/revisit correctness; recovery from timeout/malformed/blocked retrieval; complete/partial/failed state accuracy; cost and elapsed time per reviewer-accepted useful opportunity. Tests of model output should be blind-scored; production qualifications must still follow fixed eligibility rules and human L6.

Do not declare architecture success from seed count, dossier count, average score, passing tests, or one live product result. Pre-register the minimum acceptable non-inferiority for factuality and reliability and a practical improvement threshold for accepted unique opportunities per fixed budget. Keep evaluator rubric separate from production code.

## I. Minimal prototype specification

**Purpose:** test whether one persistent evidence-led controller makes better research decisions than the canonical waterfall—not to replace production or build infrastructure.

**Reuse:** current model/Hermes adapter; `ProductCapabilityProfile`; Keenable/TinyFish/OpenAlex/direct fetch tools; source capture and observation persistence; opportunity entity records; timeout/cancellation and resource ledger; existing validator and dossier schemas where they do not force unsupported fields.

**Prototype loop:** load one brochure, assignment and frozen candidate pool; present concise product brief and durable candidate/evidence state; let the primary agent choose a candidate, state the question and rationale, invoke a tool, add source-backed claims and revise; allow comparative reprioritization and deferred revisit; stop on shared budget, no positive value of more research, or completion; run verifier on selected material claims; synthesize complete/partial state and a flexible evidence-backed dossier. Deterministic gates reject invalid provenance/identity/scope and enforce current qualification rules.

**Interfaces (conceptual):** `search(query, intent) -> typed results`; `fetch(source_id|url, question) -> captured source/status`; `author_publications(identity, product_context) -> verified attribution + scoped works`; `get_opportunity_state(id) -> claims/evidence/history`; `record_claim(claim, evidence_ids, type, polarity, temporal scope)`; `record_decision(question, action, rationale, result)`; `delegate(task, evidence scope, budget) -> claims/evidence` (optional); `verify(claim_ids) -> supported/contradicted/unresolved + evidence`; `finalize(state) -> complete/partial/failed dossier`. Prefer automatic source-result persistence behind retrieval tools over two-call read-then-log rituals.

**Acceptance gates before expanding:** deterministic replay survives a killed worker without losing captured evidence; no single tool call exceeds its deadline or leaves a worker consuming resources; unknown usage is never recorded as zero; all final material claims link to retained evidence; dates/attribution and unsupported-purchase tests meet agreed thresholds; opportunity identity keeps same-project contacts but avoids institution-only merges; model can stop early and leave candidates pending; under a matched budget it is non-inferior to canonical reliability and materially better on at least one pre-registered commercial-quality metric without worse unsupported claims. No live buyer quota.

## J. Migration and development roadmap

1. **Review and freeze proposal:** owner reviews commercial methodology, component dispositions and evaluation gates. No architecture replacement before this gate.
2. **Offline audit/eval set:** map every retained candidate through input, score, selected/deferred decision, investigator, verifier and dossier; adjudicate candidate opportunity identities and evidence. Record gaps without re-running research.
3. **Reasoning-only then context comparison:** run A and B on fixed evidence to isolate model and handoff constraints. Stop if improved instructions/context recover quality without changing control loop.
4. **Isolated controller prototype:** only if A/B show material residual constraint. Implement behind experimental entry point on existing stores/tools. Do not migrate or alter production canonical route.
5. **Paired replay and blinded review:** compare against canonical on frozen cases with equal budgets. Include adverse and unresolved cases; conduct limited live smoke only after separate authorization and verified spend guard.
6. **Decision gate:** adopt, revise or stop. Promote only if factual reliability is at least non-inferior, commercial utility improves under equal budget, and failures are recoverable. Preserve canonical flow otherwise.

**Stopping conditions:** stop if no measurable advantage over prompt/context changes, if reliability/provenance worsens, if budget cannot be enforced before execution, or if reviewer agreement is too weak to interpret results. Do not build long-term monitoring, CRM or new storage in this prototype.

## K. Remaining uncertainties

| Uncertainty | Why source inspection cannot answer it | Smallest resolving experiment |
|---|---|---|
| Did the waterfall select poorly? | Two of four screened candidates were investigated; deferred alternatives were not deep-investigated, and rank 1/2 were not necessarily wrong. | Blinded reviewer adjudication of the complete retained pool, followed by paired equal-budget replay. |
| Does the model reason better without hardcoded ranking? | Source reveals the fixed weights, not model performance without them. | Reasoning-only comparison on identical evidence/candidate packets. |
| Do explicit journal calls harm research? | The trace shows calls and budgets but not the counterfactual quality/cost without them. | Prompt/context A/B; preserve automatic evidence persistence in both. |
| Is investigator narrative truncation material? | We do not know which decisions/contradictions fall beyond 900 chars per case. | Reconstruct packets and compare validator claim coverage against full investigator trace. |
| Do multiple agents add value? | Agent counts alone do not measure independent error reduction. | Same cases with one controller, selective subagent and always-separated investigator/validator at equal total budget. |
| Is current evidence storage adequate for continued research? | The corpus has not been stress-tested for relevance, freshness and retrieval completeness at larger scale. | Revisit retained opportunities with just-in-time state retrieval; no new database unless recall failure is measured. |
| What is true commercial utility? | Public-source dossiers cannot establish meetings, RFQs or eventual sales. | Later, separately authorized pilot with permissioned feedback and attributable outcomes. |
| Can budget enforcement cover hosted-model in-flight usage? | Current prior preflight found Hermes CLI reports usage after a run but no verified aggregate call/token stop guard. | Verify server/API-side budget interruption or ensure strict local call-count/token caps before any comparison execution. |
| Do manufacturer brochures support model-level configuration matching? | Product profiles can only encode statements supported by brochure/spec evidence. | Blind technical reviewer comparison of extracted profile claims and chosen configuration rationale. |

## Repository and execution accounting

- Branch/HEAD: `codex/keenable-tinyfish-retrieval`, `66e45d34ea0a85bd15473df9fb8a1353bf442ca8`; synchronized with origin at inspection. `main` was not modified. Existing `?? inputs/` was preserved.
- Changes in this proposal: report and checkpoint index only; no runtime code, tests, configuration or retained evaluation artifact modified. No other implementation agent was operating in this checkout at inspection; no subagents were used.
- External research: one connected public web-search call with four queries; no live candidate/product research, model inference or provider research execution was performed. The Agent Reach CLI was unavailable; no costs were incurred through this research action, and no repository/provider usage ledger was changed.
- Tests: not run because this is a design/report change, and the user prohibits implementation pending architecture review. Existing prior test results are not re-presented as verification of this proposal.
- Commit/push: not performed. The supplied current first-principles directive requests an architecture proposal and explicitly gates implementation on review; it does not require publication of this design report to the remote.

## Recommendation

**Do not architecture-freeze the current pipeline as the final commercial research design.** Freeze it as the control baseline while running offline reasoning and context comparisons. The present evidence supports a narrow experiment replacing *commercial slot selection and context handoffs* before considering any broader harness replacement. Keep safe tools, persisted evidence, cancellation, budgets, identity/provenance safeguards, partial-state finalization and independent claim review. Let measured case outcomes determine whether the persistent agent is worth implementing.

## Decision update — experimental implementation (4 December 2026)

The owner subsequently approved isolated experimental implementation and bounded reasoning validation. The canonical route remains unchanged. The implementation, synthetic paired comparison, actual budget ledger, regression evidence and readiness limits are recorded in [ADAPTIVE-RESEARCH-CONTROLLER-2026-12-04.md](ADAPTIVE-RESEARCH-CONTROLLER-2026-12-04.md). The original architecture proposal and its evidence remain intact; only its implementation gate has been superseded by that explicit approval.
