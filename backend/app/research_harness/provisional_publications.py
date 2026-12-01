"""Conservative, deterministic extraction for captured publication headers.

This fallback is used only after the research model cannot synthesize leads. It
recognizes narrowly structured DOI-bound article headers with exact author
names, explicit numbered affiliations or one shared affiliation, and a
captured sputtering-method passage. Ambiguous headers are left for later
research rather than guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.knowledge_graph.publication_evidence import (
    doi_url_identifies_work,
    publication_header_binds_byline,
)

_DOI = re.compile(r"\b10\.\d{4,9}/[^\s<>\"']+", re.IGNORECASE)
_DOI_FIELD = re.compile(r"(?:(?:https?://(?:dx\.)?doi\.org/)|(?:doi\s*:\s*))\s*", re.IGNORECASE)
_BYLINE_SEPARATOR = re.compile(r"\s*(?:[·•∙]|\band\b)\s*", re.IGNORECASE)
_FOOTNOTE_MARKER = re.compile(r"(?P<marker>[0-9¹²³⁴⁵⁶⁷⁸⁹⁰]+)[\s,]*[*†‡]*\s*$")
_MULTI_FOOTNOTE_MARKER = re.compile(
    r"(?P<markers>[0-9¹²³⁴⁵⁶⁷⁸⁹⁰]+(?:\s*,\s*[0-9¹²³⁴⁵⁶⁷⁸⁹⁰]+)*)\s*[*†‡]*\s*,?\s*$"
)
_SUPERSCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_AFFILIATION_TERMS = re.compile(
    r"\b(?:department|school|faculty|institute|university|college|laboratory|laboratories|"
    r"centre|center|academy)\b",
    re.IGNORECASE,
)
_PERFORMED_SPUTTER_METHOD = re.compile(
    r"\b(?:grown|deposited|fabricated|realized|realised|prepared|synthesized|synthesised)"
    r"\b[^.!?]{0,180}?\b(?P<method>(?:(?:dc|rf|pulsed\s+dc|high[- ]power\s+impulse)\s+)?"
    r"(?:reactive\s+)?(?:magnetron\s+)?sputter(?:ing|ed)?)\b",
    re.IGNORECASE,
)
_HEADER_NOISE = re.compile(
    r"(?:doi\.org|\b10\.\d{4,9}/|\b(?:received|accepted|published online)\s*:|"
    r"^\[PDF page \d+\]$|"
    r"\b(?:19|20)\d{2}\b.{0,32}\b\d{1,4}\s*[:;,]\s*\d|"
    r"\b(?:volume|issue|pages?)\s*[:#])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProvisionalPublicationObservation:
    """One source-bound author observation, with no current-role assertion."""

    name: str
    institution: str
    affiliation_marker: str
    title: str
    doi: str
    method: str
    source_year: int | None
    identity_quote: str
    affiliation_quote: str
    method_quote: str


def extract_numbered_byline_observations(
    source_text: str,
    source_url: str,
    *,
    max_authors: int = 8,
    max_header_chars: int = 12_000,
) -> list[ProvisionalPublicationObservation]:
    """Extract only exact, DOI-bound byline/affiliation/method observations."""
    if not source_text or not source_url or max_authors < 1:
        return []
    header = source_text[:max_header_chars]
    text_doi_matches = list(_DOI.finditer(header[:5_000]))
    doi = next(
        (
            _clean_doi(match.group())
            for match in [*text_doi_matches, *_DOI.finditer(source_url)]
            if doi_url_identifies_work(_clean_doi(match.group()), source_url)
        ),
        None,
    )
    if doi is None:
        return []
    doi_field_start = next(
        (
            field_start
            for match in text_doi_matches
            if _clean_doi(match.group()).casefold() == doi.casefold()
            if (field_start := _doi_field_start(header, match.start())) is not None
        ),
        None,
    )
    if doi_field_start is None and not doi_url_identifies_work(doi, source_url):
        return []

    method_evidence = _method_evidence(header)
    if method_evidence is None:
        return []
    method_match, method_quote = method_evidence
    if not method_quote or len(method_quote) > 2_000:
        method_quote = header[method_match.start() : method_match.end()]
    method = " ".join(method_match.group("method").split())

    if (url_host := _host(source_url)) == "mdpi.com" or url_host.endswith(".mdpi.com"):
        return _extract_mdpi_observations(
            header,
            source_text,
            source_url,
            doi,
            method,
            method_quote,
            max_authors=max_authors,
        )

    lines = header.splitlines(keepends=True)
    offsets: list[tuple[int, int, str]] = []
    offset = 0
    for line in lines:
        line_end = offset + len(line)
        offsets.append((offset, line_end, line.rstrip("\r\n")))
        offset = line_end

    author_rows: list[tuple[int, int, list[tuple[str, str]]]] = []
    for line_index, (_start, _end, raw_line) in enumerate(offsets[:100]):
        parsed = _parse_author_line(raw_line)
        if parsed:
            author_rows.append((line_index, line_index, parsed))
            continue
        if line_index + 1 < min(len(offsets), 100):
            next_line = offsets[line_index + 1][2].strip()
            if re.match(r"^(?:and\b|[·•∙])", next_line, re.IGNORECASE):
                parsed = _parse_author_line(f"{raw_line.strip()} {next_line}")
                if parsed:
                    author_rows.append((line_index, line_index + 1, parsed))
    if len(author_rows) != 1:
        return []
    author_index, author_end_index, authors = author_rows[0]
    if len(authors) > max_authors:
        return []

    title_start = _title_block_start(offsets, author_index)
    if title_start is None:
        return []
    title = " ".join(
        offsets[index][2].strip()
        for index in range(title_start[0], author_index)
        if offsets[index][2].strip()
    )
    if not 4 <= len(title) <= 400:
        return []
    title_start_offset = offsets[title_start[0]][0]
    author_line_end = offsets[author_end_index][1]
    include_doi_field = bool(
        doi_field_start is not None
        and doi_field_start < title_start_offset
        and title_start_offset - doi_field_start <= 700
    )
    identity_start = doi_field_start if include_doi_field else title_start_offset
    identity_quote = header[identity_start:author_line_end].strip()
    if not identity_quote or len(identity_quote) > 2_000:
        return []

    affiliation_blocks = _numbered_affiliations(offsets, author_index)
    source_year = _publication_year(header[:5_000])
    observations: list[ProvisionalPublicationObservation] = []
    for name, marker in authors:
        affiliation = affiliation_blocks.get(marker)
        if affiliation is None:
            continue
        affiliation_text, affiliation_start, affiliation_end = affiliation
        affiliation_quote = header[affiliation_start:affiliation_end].strip()
        if not affiliation_quote or len(affiliation_quote) > 2_000:
            continue
        if not publication_header_binds_byline(
            identity_quote,
            name,
            title,
            doi,
            source_url=source_url,
            source_text=source_text,
        ):
            continue
        if not _contains_affiliation(affiliation_quote, affiliation_text):
            continue
        observations.append(
            ProvisionalPublicationObservation(
                name=name,
                institution=affiliation_text,
                affiliation_marker=marker,
                title=title,
                doi=doi,
                method=method,
                source_year=source_year,
                identity_quote=identity_quote,
                affiliation_quote=affiliation_quote,
                method_quote=method_quote,
            )
        )
    return observations


def _clean_doi(value: str) -> str:
    cleaned = value.rstrip(".,;:!?)]}").strip()
    return re.sub(r"\.(?:pdf|html?)$", "", cleaned, flags=re.IGNORECASE)


def _host(url: str) -> str:
    from urllib.parse import urlsplit

    return (urlsplit(url).hostname or "").casefold().rstrip(".")


def _extract_mdpi_observations(
    header: str,
    source_text: str,
    source_url: str,
    doi: str,
    method: str,
    method_quote: str,
    *,
    max_authors: int,
) -> list[ProvisionalPublicationObservation]:
    lines = header.splitlines(keepends=True)
    offsets: list[tuple[int, int, str]] = []
    offset = 0
    for raw_line in lines:
        line_end = offset + len(raw_line)
        offsets.append((offset, line_end, raw_line.rstrip("\r\n")))
        offset = line_end

    article_indices = [
        index
        for index, (_start, _end, raw_line) in enumerate(offsets[:250])
        if raw_line.strip().casefold() == "article"
    ]
    abstract_indices = [
        index
        for index, (_start, _end, raw_line) in enumerate(offsets[:250])
        if raw_line.strip() == "[#html-abstract-title]"
    ]
    if not article_indices or not abstract_indices:
        return []
    article_index = article_indices[-1]
    abstract_index = next((index for index in abstract_indices if index > article_index), None)
    if abstract_index is None:
        return []
    title_rows = [
        (index, match.group("title").strip())
        for index, (_start, _end, raw_line) in enumerate(
            offsets[article_index + 1 : abstract_index], article_index + 1
        )
        if (match := re.fullmatch(r"\s*\[(?P<title>[^\[\]#].{3,398})\]\s*", raw_line))
        and len(match.group("title").split()) >= 5
    ]
    if len(title_rows) != 1:
        return []
    title_index, title = title_rows[0]

    authors: list[tuple[int, str, tuple[str, ...]]] = []
    for index in range(title_index + 1, min(len(offsets), title_index + 40)):
        raw_line = offsets[index][2].strip()
        if not raw_line:
            continue
        if _is_mdpi_affiliation_start(raw_line) or _is_mdpi_header_metadata(raw_line):
            break
        parsed = _parse_mdpi_author_line(raw_line)
        if parsed is None:
            if authors:
                break
            continue
        authors.append((index, parsed[0], parsed[1]))
    if not authors or len(authors) > max_authors:
        return []

    author_end_index = authors[-1][0]
    author_end = offsets[author_end_index][1]
    title_start = offsets[title_index][0]
    identity_quote = header[title_start:author_end].strip()
    if not identity_quote or len(identity_quote) > 2_000:
        return []
    numbered = _numbered_affiliations(offsets, author_end_index, stop_before=abstract_index)
    shared = _single_shared_affiliation(offsets, author_end_index)
    source_year = _publication_year(header[:5_000])

    observations: list[ProvisionalPublicationObservation] = []
    for _line_index, name, markers in authors:
        affiliations = [(marker, *numbered[marker]) for marker in markers if marker in numbered]
        if not markers and shared is not None:
            affiliations = [("shared", *shared)]
        # A partially mapped numeric roster is ambiguous; never silently
        # choose one affiliation while ignoring the author's other markers.
        if markers and len(affiliations) != len(markers):
            continue
        for marker, institution, affiliation_start, affiliation_end in affiliations:
            affiliation_quote = header[affiliation_start:affiliation_end].strip()
            if not affiliation_quote or len(affiliation_quote) > 2_000:
                continue
            if not publication_header_binds_byline(
                identity_quote,
                name,
                title,
                doi,
                source_url=source_url,
                source_text=source_text,
            ):
                continue
            if not _contains_affiliation(affiliation_quote, institution):
                continue
            observations.append(
                ProvisionalPublicationObservation(
                    name=name,
                    institution=institution,
                    affiliation_marker=marker,
                    title=title,
                    doi=doi,
                    method=method,
                    source_year=source_year,
                    identity_quote=identity_quote,
                    affiliation_quote=affiliation_quote,
                    method_quote=method_quote,
                )
            )
    return observations


def _parse_mdpi_author_line(line: str) -> tuple[str, tuple[str, ...]] | None:
    normalized = " ".join(line.split())
    normalized = re.sub(r"^and\s+", "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\s+and\s*$", "", normalized, flags=re.IGNORECASE)
    normalized = normalized.rstrip(" ,.;")
    normalized = re.sub(r"\s*[*†‡]+$", "", normalized)
    marker_match = _MULTI_FOOTNOTE_MARKER.search(normalized)
    markers: tuple[str, ...] = ()
    if marker_match:
        markers = tuple(
            dict.fromkeys(
                marker.translate(_SUPERSCRIPT_DIGITS)
                for marker in re.findall(r"[0-9¹²³⁴⁵⁶⁷⁸⁹⁰]+", marker_match.group("markers"))
            )
        )
        normalized = normalized[: marker_match.start()].strip(" ,.;")
    if (
        len(normalized) < 4
        or len(normalized.split()) < 2
        or not re.fullmatch(r"[^\W\d_][\w’'.-]*(?:\s+[^\W\d_][\w’'.-]*){1,5}", normalized)
    ):
        return None
    return normalized, markers


def _is_mdpi_affiliation_start(line: str) -> bool:
    return bool(
        re.fullmatch(r"\d+", line)
        or re.match(
            r"^\d+\s*(?:department|school|faculty|institute|university|college|"
            r"laboratory|laboratories|centre|center|academy)\b",
            line,
            re.IGNORECASE,
        )
        or _AFFILIATION_TERMS.search(line)
    )


def _is_mdpi_header_metadata(line: str) -> bool:
    return bool(
        re.match(
            r"^(?:materials\s*)?(?:19|20)\d{2}\b|^(?:received|accepted|published online)\s*:|"
            r"^\[#|^abstract$|^keywords\s*:",
            line,
            re.IGNORECASE,
        )
    )


def _single_shared_affiliation(
    offsets: list[tuple[int, int, str]], author_end_index: int
) -> tuple[str, int, int] | None:
    candidates: list[tuple[str, int, int]] = []
    for index in range(author_end_index + 1, min(len(offsets), author_end_index + 30)):
        line = offsets[index][2].strip()
        if not line:
            continue
        if _is_mdpi_header_metadata(line):
            break
        if re.fullmatch(r"\d+", line) or _MULTI_FOOTNOTE_MARKER.search(line):
            continue
        if not _AFFILIATION_TERMS.search(line):
            continue
        if re.match(r"^(?:\d+\s*)", line):
            continue
        candidates.append(
            (" ".join(line.split()).rstrip(".,;"), offsets[index][0], offsets[index][1])
        )
    return candidates[0] if len(candidates) == 1 else None


def _doi_field_start(text: str, doi_start: int) -> int | None:
    prefix_start = max(0, doi_start - 80)
    match = list(_DOI_FIELD.finditer(text, prefix_start, doi_start))
    if not match:
        return None
    last = match[-1]
    if text[last.end() : doi_start].strip():
        return None
    return last.start()


def _parse_author_line(line: str) -> list[tuple[str, str]]:
    normalized = " ".join(line.split())
    if not normalized or not re.search(r"[·•∙]|\band\b", normalized, re.IGNORECASE):
        return []
    chunks = _BYLINE_SEPARATOR.split(normalized)
    if len(chunks) < 2 or len(chunks) > 8:
        return []
    authors = []
    for chunk in chunks:
        marker_match = _FOOTNOTE_MARKER.search(chunk)
        if marker_match is None:
            return []
        marker = marker_match.group("marker").translate(_SUPERSCRIPT_DIGITS)
        if not marker.isdigit() or not marker:
            return []
        name = chunk[: marker_match.start()].strip(" ,.;*†‡")
        name = " ".join(name.split())
        if (
            len(name) < 4
            or len(name.split()) < 2
            or not re.fullmatch(r"[^\W\d_][\w’'.-]*(?:\s+[^\W\d_][\w’'.-]*){1,5}", name)
        ):
            return []
        authors.append((name, marker))
    return authors


def _title_block_start(
    offsets: list[tuple[int, int, str]], author_index: int
) -> tuple[int, int] | None:
    selected: list[int] = []
    index = author_index - 1
    while index >= 0 and len(selected) < 4:
        line = offsets[index][2].strip()
        if not line:
            index -= 1
            continue
        if _HEADER_NOISE.search(line) or len(line) < 4 or len(line) > 200:
            break
        if re.match(r"^\d+(?:\.\d+)*\s+[A-Z]", line):
            break
        selected.append(index)
        index -= 1
    if not selected:
        return None
    selected.reverse()
    return selected[0], selected[-1] + 1


def _numbered_affiliations(
    offsets: list[tuple[int, int, str]],
    author_index: int,
    *,
    stop_before: int | None = None,
) -> dict[str, tuple[str, int, int]]:
    affiliations: dict[str, list[tuple[str, int, int]]] = {}
    stop = min(
        len(offsets),
        author_index + 80,
        stop_before if stop_before is not None else len(offsets),
    )
    for index in range(author_index + 1, stop):
        line = offsets[index][2].strip()
        if not line:
            continue
        same_line = re.match(
            r"^(?P<marker>\d+)\s*(?P<text>.+)$",
            line,
            re.IGNORECASE,
        )
        if same_line and _AFFILIATION_TERMS.search(same_line.group("text")):
            marker = same_line.group("marker")
            text, start, end = _affiliation_block(
                offsets,
                index,
                index,
                same_line.group("text"),
                marker,
                stop_before=stop,
            )
            affiliations.setdefault(marker, []).append((text, start, end))
            continue
        if not re.fullmatch(r"\d+", line):
            continue
        marker = line
        next_index = index + 1
        while next_index < stop and not offsets[next_index][2].strip():
            next_index += 1
        if next_index >= stop:
            continue
        next_line = offsets[next_index][2].strip()
        if not _AFFILIATION_TERMS.search(next_line):
            continue
        text, start, end = _affiliation_block(
            offsets, index, next_index, next_line, marker, stop_before=stop
        )
        affiliations.setdefault(marker, []).append((text, start, end))

    return {
        marker: rows[0]
        for marker, rows in affiliations.items()
        if len({" ".join(text.split()) for text, _start, _end in rows}) == 1
    }


def _affiliation_block(
    offsets: list[tuple[int, int, str]],
    marker_index: int,
    first_index: int,
    first: str,
    marker: str,
    *,
    stop_before: int | None = None,
) -> tuple[str, int, int]:
    parts = [" ".join(first.split())]
    end = offsets[first_index][1]
    stop = min(
        len(offsets),
        first_index + 5,
        stop_before if stop_before is not None else len(offsets),
    )
    for index in range(first_index + 1, stop):
        line = offsets[index][2].strip()
        if not line:
            break
        if re.fullmatch(r"show\s+(?:more|less)", line, re.IGNORECASE):
            break
        if re.fullmatch(r"\d+", line) or _HEADER_NOISE.search(line):
            break
        if re.match(r"^\d+\s+", line) and _AFFILIATION_TERMS.search(line):
            break
        if len(" ".join((*parts, line))) > 300:
            break
        parts.append(" ".join(line.split()))
        end = offsets[index][1]
    affiliation = " ".join(" ".join(parts).split()).rstrip(".,;")
    affiliation = re.sub(rf"^{re.escape(marker)}\s*", "", affiliation, count=1)
    return affiliation, offsets[marker_index][0], end


def _contains_affiliation(quote: str, affiliation: str) -> bool:
    normalized_quote = " ".join(quote.split()).casefold()
    return " ".join(affiliation.split()).casefold() in normalized_quote


def _method_evidence(text: str) -> tuple[re.Match[str], str] | None:
    """Return a performed sputtering method within a named abstract/method section."""
    bounded_text = text[:12_000]
    mdpi_abstract = re.search(r"(?im)^\s*\[#html-abstract-title\]\s*$", bounded_text)
    if mdpi_abstract is not None:
        section_start = mdpi_abstract.end()
        following_heading = re.search(
            r"(?im)^\s*\[\d+(?:\.\d+)*\s+(?:introduction|materials\s+and\s+methods?|methods?|"
            r"experimental|results?|discussion|conclusions?|references)\s*\]\s*$",
            bounded_text[section_start:],
        )
        section_end = (
            section_start + following_heading.start() if following_heading else len(bounded_text)
        )
        section = bounded_text[section_start:section_end]
        match = _PERFORMED_SPUTTER_METHOD.search(section)
        if match is not None:
            global_start = section_start + match.start()
            global_end = section_start + match.end()
            return match, _sentence_quote(bounded_text, global_start, global_end)

    section_heading = re.search(
        r"(?im)^\s*(?:abstract|methods?|experimental(?:\s+section)?|materials\s+and\s+methods)\s*$",
        bounded_text,
    )
    if section_heading is None:
        return None
    section_start = section_heading.end()
    following_heading = re.search(
        r"(?im)^\s*(?:\d+(?:\.\d+)*\s+)?(?:introduction|methods?|experimental|results?|"
        r"discussion|conclusions?|references|bibliography)\s*$",
        bounded_text[section_start:],
    )
    section_end = (
        section_start + following_heading.start() if following_heading else len(bounded_text)
    )
    section = bounded_text[section_start:section_end]
    match = _PERFORMED_SPUTTER_METHOD.search(section)
    if match is None:
        return None
    global_start = section_start + match.start()
    global_end = section_start + match.end()
    return match, _sentence_quote(bounded_text, global_start, global_end)


def _sentence_quote(text: str, start: int, end: int) -> str:
    section_matches = list(
        re.finditer(
            r"(?im)^\s*(?:abstract|methods?|experimental(?:\s+section)?|materials\s+and\s+methods)\s*$",
            text[:start],
        )
    )
    lower_bound = section_matches[-1].end() if section_matches else max(0, start - 500)
    left_candidates = [text.rfind(marker, lower_bound, start) for marker in ".!?"]
    left = (
        max(left_candidates)
        if any(position >= lower_bound for position in left_candidates)
        else lower_bound - 1
    )
    right_candidates = [position for marker in ".!?" if (position := text.find(marker, end)) >= 0]
    right = min(right_candidates) + 1 if right_candidates else end
    return text[left + 1 : right].strip()


def _publication_year(text: str) -> int | None:
    """Return a year tied to publication metadata, never the first header year."""
    publication_patterns = (
        r"(?im)^\s*published(?:\s+online)?\s*:\s*(?:[^\n]*\n\s*)?"
        r"(?:\d{1,2}\s+\w+\s+|\w+\s+\d{1,2},?\s+)?(?P<year>(?:19|20)\d{2})\b",
        r"(?im)^\s*publication\s+date\s*:\s*"
        r"(?:\d{1,2}\s+\w+\s+|\w+\s+\d{1,2},?\s+)?"
        r"(?P<year>(?:19|20)\d{2})\b",
        r"(?im)^\s*Materials\s*(?P<year>(?:19|20)\d{2})\b",
        r"(?im)^[^\n]{1,120}\(\s*(?P<year>(?:19|20)\d{2})\s*\)\s+"
        r"\d{1,4}\s*[:;,]",
    )
    for pattern in publication_patterns:
        match = re.search(pattern, text)
        if match:
            return int(match.group("year"))
    return None
