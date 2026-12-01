"""Evidence-backed product intelligence and conservative scientific matching."""

from app.product_intelligence.assignment import (
    AssignmentCitation,
    AssignmentClaim,
    AssignmentDocument,
    ProductResearchAssignment,
    ResearchTerm,
    ReviewedProductClaim,
    TerminologyAlias,
    build_product_research_assignment,
    build_product_research_assignment_from_documents,
)
from app.product_intelligence.methods import (
    MethodAssessment,
    assess_method_relevance,
    classify_method,
    method_observation_from_cp4,
)
from app.product_intelligence.parameters import align_parameters, normalize_value
from app.product_intelligence.profiles import (
    load_cp4_profiles,
    profile_capability,
    profile_from_cp4_record,
    profile_method_terms,
)
from app.product_intelligence.terminology import TerminologyRegistry, default_registry

__all__ = [
    "MethodAssessment",
    "AssignmentCitation",
    "AssignmentClaim",
    "AssignmentDocument",
    "ProductResearchAssignment",
    "ResearchTerm",
    "ReviewedProductClaim",
    "TerminologyRegistry",
    "TerminologyAlias",
    "align_parameters",
    "assess_method_relevance",
    "build_product_research_assignment",
    "build_product_research_assignment_from_documents",
    "classify_method",
    "default_registry",
    "load_cp4_profiles",
    "method_observation_from_cp4",
    "normalize_value",
    "profile_capability",
    "profile_from_cp4_record",
    "profile_method_terms",
]
