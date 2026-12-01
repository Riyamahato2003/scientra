"""Small, explainable query profiles for publication-first and institution-first search."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DiscoveryProfile:
    product_name: str
    techniques: tuple[str, ...]
    applications: tuple[str, ...] = ()
    country: str = "India"


def publication_first_queries(profile: DiscoveryProfile) -> tuple[str, ...]:
    terms = list(profile.techniques[:2])
    if not terms:
        terms = list(profile.applications[:2])
    if not terms:
        terms = [profile.product_name]
    return tuple(dict.fromkeys(f"{term} experimental methods" for term in terms))[:3]


def institution_first_queries(profile: DiscoveryProfile) -> tuple[str, ...]:
    terms = list(profile.techniques[:2])
    if not terms:
        terms = list(profile.applications[:2])
    if not terms:
        terms = [profile.product_name]
    return tuple(dict.fromkeys(f"{term} faculty research {profile.country}" for term in terms))[:3]
