# Sciora — Product Intelligence Foundation

Status: proposed design for review; no runtime implementation approved by this document.
Baseline: `2a58f23b299d76d77e9c4a3f12c3767fa81b20d4`, consolidated into main.
Development branch: `feat/product-intelligence`.

## Problem and objective

A grounded brochure extraction is necessary but insufficient for commercial lead discovery. The reviewed PREVAC Sputtering diagnostic profile contains 44 page-located claims and 10 model/configuration names, yet addressable experimental problems, alternative methods and performance limitations are empty. The current V2 readiness gate accepts three substantive quotes and one applicable capability category; the coordinator and specialists receive truncated summaries. We need a reusable, manufacturer-specific understanding of what the instrument enables, when it is appropriate, who may benefit, and what evidence would justify commercial research. We do not need a third research harness.

## Architectural boundary

Product onboarding is a separate, resumable task preceding market research. It produces a versioned, reviewed knowledge package. Research campaigns reference that exact version and retrieve relevant records on demand. A new geography changes market strategy, not the underlying manufacturer facts. Product-specific facts, scientific interpretation, commercial hypotheses and observed account evidence are separate layers. The product may be research-ready for one application or configuration and not another; unknown compatibility must not be represented as incompatibility or confirmed compatibility. No fixed commercial weights, keyword-based prioritization, invented product claims, or hardcoded manufacturer names in generic execution logic.

## Knowledge package

1. **Source inventory:** original file hash, document revision, page/section/table locators, provenance and extraction limitations. Preserve diagrams/tables and cross-page configuration scope; use layout-aware extraction already available before adding dependencies. Never treat an unparsed page as empty evidence.
2. **Product and configuration catalog:** families, systems, models, components/accessories (distinct entities), supported techniques, quantities/units and conditions, standard/optional/custom status, compatibility dependencies, exclusions and explicit unknowns. Each fact links to an exact excerpt or figure/table locator and evidence status. Never combine unrelated optional configurations into a fictional system. Distinguish manufacturer assertions from independently verified performance.
3. **Scientific application map:** scientific problem -> experimental objective -> method/workflow -> required capabilities -> applicable product/configuration -> prerequisites, competing/alternative approaches and limitations. Include materials/samples and experimental outputs where relevant. Keep scientific inferences separate from brochure statements and identify supporting technical literature or application documentation. Explicitly state when a simpler or existing method may be adequate.
4. **Customer and commercial opportunity map:** target user/lab/facility/customer types by application; installed-base and upgrade contexts; new lab, scientific progression, external facility dependency, funding/infrastructure and procurement triggers; technical exclusions, stakeholders and questions to qualify the opportunity. Each hypothesis links to application and capability IDs and specifies confirming and disconfirming evidence. It is not a factual claim about a named account.
5. **Research playbook:** product-specific questions, terminology/aliases, target market segments, evidence sources, example search directions, applicability and uncertainty. Guidance for adaptive research, not a fixed query list or candidate waterfall. Geography-specific coverage plans are derived later. Separate speculative demand hypotheses from actual sales leads.

## Reuse and consolidation

Audit `backend/app/product_intelligence/{models,interpretation,assignment,methods,parameters,profiles,terminology}.py` and `backend/app/research_harness/product_profile.py`. Existing ProductResearchAssignment, ResearchDirectionHypothesis, source citations and configuration dependencies should be evaluated as canonical foundations; reuse the corrected page-grounded extraction in `scientra_v2/tools.py` where useful. Establish one canonical knowledge contract and compatibility projections for older callers rather than creating a third unrelated model or deleting legacy code before regression coverage. Do not inherit fixed query-priority logic into V2 commercial decisions. Inventory callers in `workflow_operations.py`, V1 and V2. Preserve the current main application path until the new contract is validated.

## Execution design

- Inventory and extract documents by page/section with bounded direct transport; retain individual outputs and source coverage, retry only failed sections.
- Normalize entities, units and scope; reconcile conflicting statements and record unresolved claims. The harness validates citations and configuration references, not scientific/commercial conclusions by keyword counts.
- Independently interpret applications and workflows, retrieving authoritative technical references where necessary and separately authorized. Map requirements against configurations, including negative cases. A manufacturer claim must never be silently inferred from a general scientific reference.
- Derive customer profiles, opportunity hypotheses and research directions; an independent reviewer challenges application fit, exclusions, scope and missing information. Review findings update the knowledge package rather than just assigning a score.
- Persist versioned artifacts with document hashes, schema/model/prompt versions, review status, corrections, evidence IDs and dependency links. Support manual correction and selective invalidation of derived knowledge on new documents. Begin with existing storage mechanisms; do not add a database or vector framework by default.
- Expose typed targeted retrieval for capabilities, model/configuration, applications, source passages, limitations and opportunity hypotheses. Preserve original document access and relevant evidence, not just a fixed 3,000–4,000 character summary. The coordinator should receive a compact index and retrieve needed detail. No need for every worker to reread the entire brochure.

## Readiness and evidence policy

Distinguish document extraction readiness, application-level research readiness, and configuration-specific recommendation readiness. Review coverage and material unknowns; do not invent facts to populate required fields. A sparse brochure may support narrow research, or may need clarification before proceeding. Accept only supported product facts; label hypotheses and unknowns. Missing data is not proof of absence. A documented incompatibility blocks that specific recommendation, not all research on the account. Human review is available for uncertain material conclusions. No automatic purchase probability.

## Implementation milestones

M0 — Baseline consolidation (done): main contains prior V2 changes; existing routes and historical artifacts retained. Full backend test rerun: 683 passed, 64 skipped, 5 warnings, 4 subtests passed. No live campaign.

M1 — Inventory and canonical contract: compare existing interpretation paths and specify reuse/adapters, record minimal typed contract and a manually reviewed reference package. Map source coverage and known limitations. No wholesale rewrite. Review before expanding implementation.

M2 — Grounded technical catalog: reusable extraction, component/configuration scope, citation verification, conflict handling, versioned persistence and correction. Test with local PREVAC Sputtering and Korvus brochures plus PREVAC MBE if available. Use actual document content, not presumed specifications.

M3 — Scientific application intelligence: model-led mapping of scientific problem, workflow, capability requirements, alternatives and limits. Evaluate against expert-reviewed positive, conditional, incompatible and insufficient-evidence cases. Scientific literature research has a separate bounded authorization; no customer discovery at this stage.

M4 — Commercial playbook: generate distinct customer segments, buying triggers and falsifiable discovery hypotheses derived from each product. Verify that different brochures yield different useful search strategies and that evidence requirements are specific to their configuration. Do not include named leads or benchmark answers in autonomous discovery instructions.

M5 — Research handoff: integrate the reviewed package into V2 through a version reference and targeted lookup. Test with one supplied real account only after separate approval; then compare with original product-profile context on matched evidence and model. Evaluate manufacturer-specific fit, false claims, technical actionability and resource cost. Preserve the canonical production route.

M6 — Autonomous validation and application integration: only after product knowledge and single-account research pass review. Run separately authorized bounded campaigns; evaluate accepted technical engagement opportunities and purchase opportunities separately. Plan API/persistence integration based on demonstrated value.

## Acceptance cases

- Optional module does not become standard; accessory model is not the complete instrument; holder compatibility is not deposition capability; parameters retain conditions and units; evidence can be recovered from a later page or table.
- Contradictory specifications or absent data remain unresolved. Exact quote alone does not prove correct scientific interpretation.
- An application requiring an incompatible technique is not presented as product fit. A documented compatible upgrade is distinguished from an unverified compatibility hypothesis.
- Basic/older equipment and recent scientific activity can create a plausible gap; existing adequate equipment or routine external collaboration need not create one. Funding does not establish an equipment budget.
- Product facts stay constant across geography changes; market hypotheses vary appropriately. New document versions and manual corrections propagate to dependent hypotheses. Identical unchanged inputs reuse reviewed knowledge.
- Evaluation: independent review of material facts and source scope; application mapping accuracy; correct configuration compatibility and negative cases; specific, falsifiable discovery hypotheses; expert usefulness. Do not judge success by number of extracted claims or tests alone.

## Out of scope for this branch's initial milestone

Full autonomous lead campaigns, new providers or agent frameworks, CRM, frontend redesign, automated outreach, new database infrastructure, changing V1 production routing, and unrelated repository-wide refactors. Do not remove prior branches, inputs or research history. New live model/provider calls require explicit budget authorization. Record evidence and limitations at each checkpoint; stop for design review before major runtime changes.
