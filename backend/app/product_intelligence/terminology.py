"""Small, versioned terminology registry; only exact synonyms share identity."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

RELATIONS = {
    "exact",
    "synonym",
    "abbreviation",
    "spelling",
    "narrower",
    "broader",
    "related",
    "complementary",
    "distinct",
}
EQUIVALENT = {"exact", "synonym", "abbreviation", "spelling"}


def normalize_term(term: str) -> str:
    value = term.casefold().replace("μ", "µ").replace("–", "-")
    value = re.sub(r"[^\wµ]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


@dataclass(frozen=True)
class TermRelation:
    canonical: str
    term: str
    relationship: str
    ontology_id: str | None = None
    validation: str | None = None
    notes: str | None = None
    context_required: str | None = None


@dataclass
class TerminologyRegistry:
    version: str = "scientra-terms-1"
    relations: list[TermRelation] = field(default_factory=list)

    def add(self, relation: TermRelation) -> None:
        if relation.relationship not in RELATIONS:
            raise ValueError(f"unsupported terminology relation: {relation.relationship}")
        self.relations.append(relation)

    @classmethod
    def from_csv(
        cls, path: str | Path, *, version: str = "scientra-terms-1"
    ) -> TerminologyRegistry:
        registry = cls(version=version)
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                registry.add(
                    TermRelation(
                        canonical=row["canonical"],
                        term=row["term"],
                        relationship=row["relationship"],
                        ontology_id=row.get("ontology_id") or None,
                        validation=row.get("validation") or None,
                        notes=row.get("notes") or None,
                        context_required=row.get("context_required") or None,
                    )
                )
        return registry

    def canonicalize(self, term: str, *, context: str | None = None) -> str | None:
        needle = normalize_term(term)
        candidates: list[tuple[int, TermRelation]] = []
        for relation in self.relations:
            alias = normalize_term(relation.term)
            canonical = normalize_term(relation.canonical)
            padded = f" {needle} "
            alias_exact = alias == needle or needle.startswith(f"{alias} ")
            canonical_phrase = canonical == needle or f" {canonical} " in padded
            if not alias_exact and not canonical_phrase:
                continue
            if relation.relationship == "abbreviation" and relation.context_required:
                evidence_context = normalize_term(f"{context or ''} {term}")
                if normalize_term(relation.context_required) not in evidence_context:
                    continue
            if relation.relationship in EQUIVALENT:
                matched_length = len(alias) if alias_exact else len(canonical)
                candidates.append((matched_length, relation))
        if candidates:
            return max(candidates, key=lambda candidate: candidate[0])[1].canonical
        # A canonical term may occur as the canonical endpoint of an exact relation.
        for relation in self.relations:
            if normalize_term(relation.canonical) == needle:
                return relation.canonical
        return None

    def relation_between(self, left: str, right: str) -> str | None:
        a, b = normalize_term(left), normalize_term(right)
        for relation in self.relations:
            c, t = normalize_term(relation.canonical), normalize_term(relation.term)
            if (a, b) in {(c, t), (t, c)}:
                if relation.relationship in EQUIVALENT:
                    return "equivalent"
                return relation.relationship
        return "equivalent" if a == b else None

    def relevance_relation(self, research_term: str, product_term: str) -> str | None:
        """Return a safe relevance relation; related/complementary never mean compatible."""
        relation = self.relation_between(research_term, product_term)
        if relation:
            return relation
        research = self.canonicalize(research_term, context=research_term) or research_term
        product = self.canonicalize(product_term, context=product_term) or product_term
        if normalize_term(research) == normalize_term(product):
            return "equivalent"
        parents: dict[str, set[str]] = {}
        for edge in self.relations:
            if edge.relationship == "narrower":
                parents.setdefault(normalize_term(edge.term), set()).add(
                    normalize_term(edge.canonical)
                )

        def ancestors(node: str) -> set[str]:
            found: set[str] = set()
            stack = [normalize_term(node)]
            while stack:
                current = stack.pop()
                for parent in parents.get(current, set()):
                    if parent not in found:
                        found.add(parent)
                        stack.append(parent)
            return found

        research_name, product_name = normalize_term(research), normalize_term(product)
        if research_name in ancestors(product_name):
            return "narrower"
        if product_name in ancestors(research_name):
            return "broader"
        if ancestors(research_name) & ancestors(product_name):
            return "related_scope"
        for edge in self.relations:
            left, right = normalize_term(edge.canonical), normalize_term(edge.term)
            if {research_name, product_name} == {left, right} and edge.relationship in {
                "related",
                "complementary",
                "distinct",
            }:
                return edge.relationship
        return None


def default_registry() -> TerminologyRegistry:
    """A minimal registry based on reviewed CP4 mappings; not a live ontology."""
    rows = [
        (
            "physical vapour deposition",
            "physical vapor deposition",
            "spelling",
            None,
            None,
            "Broader method family",
        ),
        (
            "physical vapour deposition",
            "PVD",
            "abbreviation",
            None,
            "deposition",
            "Require deposition context",
        ),
        (
            "physical vapour deposition",
            "sputter deposition",
            "narrower",
            "CHMO:0001364",
            None,
            "Sputtering is one PVD family; sub-technique still matters",
        ),
        (
            "sputter deposition",
            "sputtering",
            "exact",
            "CHMO:0001364",
            None,
            "No RF or magnetron inference",
        ),
        (
            "magnetron sputter deposition",
            "magnetron sputtering",
            "exact",
            "CHMO:0001368",
            None,
            "No RF or DC inference",
        ),
        (
            "sputter deposition",
            "magnetron sputter deposition",
            "narrower",
            "CHMO:0001368",
            None,
            "Magnetron is a narrower sputtering geometry",
        ),
        (
            "magnetron sputter deposition",
            "RF magnetron sputtering",
            "narrower",
            None,
            None,
            "Requires magnetron geometry and RF source",
        ),
        (
            "magnetron sputter deposition",
            "DC magnetron sputtering",
            "narrower",
            None,
            None,
            "Requires magnetron geometry and DC source",
        ),
        (
            "radio frequency sputter deposition",
            "RF sputtering",
            "abbreviation",
            "CHMO:0001370",
            "sputtering",
            "No magnetron inference",
        ),
        (
            "sputter deposition",
            "radio frequency sputter deposition",
            "narrower",
            "CHMO:0001370",
            None,
            "RF source mode does not establish magnetron geometry",
        ),
        (
            "physical vapour deposition",
            "pulsed laser deposition",
            "narrower",
            "CHMO:0001363",
            None,
            "Separate PVD variant",
        ),
        (
            "physical vapour deposition",
            "thermal evaporation",
            "narrower",
            "CHMO:0001360",
            None,
            "Separate source",
        ),
        (
            "X-ray diffraction",
            "XRD",
            "abbreviation",
            "CHMO:0000156",
            "x ray",
            "No geometry inferred",
        ),
        (
            "X-ray diffraction",
            "powder X-ray diffraction",
            "narrower",
            "CHMO:0000158",
            None,
            "Powder diffraction is a specific XRD configuration",
        ),
        (
            "powder X-ray diffraction",
            "X-ray powder diffraction",
            "spelling",
            "CHMO:0000158",
            None,
            "Reviewed manufacturer terminology variant",
        ),
        (
            "X-ray diffraction",
            "grazing-angle X-ray diffraction",
            "narrower",
            "CHMO:0000919",
            None,
            "Grazing-incidence geometry narrows generic XRD",
        ),
        (
            "grazing-angle X-ray diffraction",
            "grazing-incidence X-ray diffraction",
            "exact",
            "CHMO:0000919",
            None,
            "Reviewed spelling alias",
        ),
        (
            "powder X-ray diffraction",
            "PXRD",
            "abbreviation",
            "CHMO:0000158",
            "diffraction",
            "Distinct from generic XRD",
        ),
        (
            "grazing-angle X-ray diffraction",
            "GIXRD",
            "abbreviation",
            "CHMO:0000919",
            "diffraction",
            "Geometry narrower than XRD",
        ),
        (
            "grazing-angle X-ray diffraction",
            "GI-XRD",
            "spelling",
            "CHMO:0000919",
            None,
            "Local alias",
        ),
        (
            "X-ray reflectometry",
            "X-ray reflectivity",
            "exact",
            "CHMO:0000219",
            None,
            "Distinct from diffraction",
        ),
        (
            "atomic force microscopy",
            "AFM",
            "abbreviation",
            "CHMO:0000113",
            "microscopy",
            "No operating mode assumed",
        ),
        (
            "atomic force microscopy",
            "tapping-mode atomic force microscopy",
            "narrower",
            None,
            None,
            "Tapping mode is a specific AFM mode",
        ),
        (
            "tapping-mode atomic force microscopy",
            "tapping AFM",
            "exact",
            None,
            None,
            "Reviewed alias",
        ),
        (
            "contact mode atomic force microscopy",
            "contact AFM",
            "exact",
            "CHMO:0002669",
            None,
            "Separate contact mode",
        ),
        (
            "non-contact mode atomic force microscopy",
            "non-contact AFM",
            "exact",
            "CHMO:0001898",
            None,
            "Separate non-contact mode",
        ),
        (
            "atomic force microscopy",
            "conductive AFM",
            "narrower",
            None,
            None,
            "Requires current measurement evidence",
        ),
        (
            "Raman spectroscopy",
            "Raman spectrometry",
            "exact",
            "CHMO:0000656",
            None,
            "No excitation wavelength inferred",
        ),
        (
            "Raman microscopy",
            "micro-Raman spectroscopy",
            "exact",
            "CHMO:0000056",
            None,
            "No confocal geometry inferred",
        ),
        (
            "confocal Raman microscopy",
            "confocal Raman microspectroscopy",
            "exact",
            "CHMO:0000664",
            None,
            "Separate optical geometry",
        ),
        (
            "controlled-atmosphere glovebox",
            "inert-atmosphere glove box",
            "spelling",
            None,
            None,
            "Gas type and purity require evidence",
        ),
        (
            "glovebox air-sensitive handling",
            "dry-room handling",
            "related",
            None,
            None,
            "No atmosphere-equivalence assumption",
        ),
        (
            "X-ray diffraction",
            "X-ray reflectometry",
            "distinct",
            None,
            None,
            "Complementary, distinct measurements",
        ),
    ]
    registry = TerminologyRegistry()
    for canonical, term, relation, ontology, context, notes in rows:
        registry.add(
            TermRelation(
                canonical, term, relation, ontology, "reviewed local mapping", notes, context
            )
        )
    return registry
