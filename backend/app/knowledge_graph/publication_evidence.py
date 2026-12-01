"""Conservative binding for publication authorship evidence in retained quotes."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_SECTION_WORDS = re.compile(
    r"\b(?:references?|bibliography|works\s+cited|literature\s+cited|related\s+articles?|"
    r"cited\s+by|recommended(?:\s+reading|\s+articles)?|abstract|introduction|methods?|"
    r"results?|discussion|supplementary|citations?)\b",
    re.IGNORECASE,
)
_AUTHOR_LABEL = re.compile(r"(?:^|[\r\n]|[.;]\s+)(?:authors?|byline)\s*[:\-]?\s+", re.I)
_AUTHOR_NAME = re.compile(
    r"(?:[^\W\d_][\w’'.-]*|[^\W\d_]\.)(?:\s+(?:[^\W\d_][\w’'.-]*|[^\W\d_]\.)){1,4}",
    re.UNICODE,
)
_ALLOWED_HEADER_FIELDS = {
    "affiliation",
    "affiliations",
    "article number",
    "corresponding author",
    "doi",
    "eissn",
    "issn",
    "online",
    "orcid",
    "pages",
    "pmc",
    "pmid",
    "published",
    "publication date",
    "received",
    "accepted",
    "volume",
    "issue",
}
_BIBLIOGRAPHY_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:[-*+]\s*)?"
    r"(?:(?:\d+(?:\.\d+)*|[IVXLCDM]+|[A-Z])[.)]?\s+)?"
    r"(?:list\s+of\s+)?(?:references?(?:\s+list)?(?:\s*\([^)]*\))?|"
    r"bibliograph(?:y|ies)|"
    r"works?\s+(?:cited|referenced|consulted)|"
    r"(?:cited|selected)\s+(?:references?|literature|works)|"
    r"literature(?:\s+cited)?|sources|citations?|cited\s+by|"
    r"further\s+reading|related\s+work)"
    r"\s*(?::\s*.*|[-–—]\s*continued)?\s*$",
    re.IGNORECASE,
)
_NAVIGATION_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:[-*+]\s*)?"
    r"(?:related\s+articles?|similar\s+articles?|related\s+content|"
    r"recommended\s+reading|suggested\s+reading|related\s+publications?)"
    r"\s*(?::\s*.*)?\s*$",
    re.IGNORECASE,
)


def publication_header_binds_byline(
    quote: str,
    candidate_name: str,
    title: str,
    doi: str | None,
    *,
    source_url: str | None = None,
    source_text: str,
) -> bool:
    """Bind one compact article-header quote to its title, author list, and work locator.

    A DOI may appear in the quote before or after the author roster, or the
    direct source URL may identify that DOI. Without a DOI, accept only a
    canonical arXiv source URL as the stable work locator and require the quote
    to end at the roster or a labeled affiliation. A navigation-prefixed
    header is accepted only when the direct source URL identifies the same DOI;
    a DOI-less arXiv quote under navigation is ambiguous.
    """
    if not quote or not candidate_name or not title or not source_text:
        return False
    normalized_source, source_offsets = _normalize_with_offsets(source_text)
    normalized_quote = _normalize_with_offsets(quote)[0]
    normalized_title = _normalize_with_offsets(title)[0]
    quote_title_position = normalized_quote.find(normalized_title)
    if not normalized_quote or not normalized_title or quote_title_position < 0:
        return False
    title_span = _exact_text_span(title, quote)
    roster_span = _author_roster_span(
        quote,
        candidate_name,
        allow_multiline=bool(
            doi
            and source_url
            and (
                (host := (urlsplit(source_url).hostname or "").casefold()) == "mdpi.com"
                or host.endswith(".mdpi.com")
            )
            and doi_url_identifies_work(doi, source_url)
        ),
    )
    if title_span is None or roster_span is None:
        return False
    if not title_span[0] < roster_span[0]:
        return False
    between_title_and_roster = quote[title_span[1] : roster_span[0]]
    if not re.fullmatch(r"[\s\W]*", between_title_and_roster):
        return False

    doi_identifier = (
        re.sub(r"(?i)^https?://(?:dx\.)?doi\.org/", "", unquote(doi.strip())) if doi else None
    )
    doi_span = _exact_text_span(doi_identifier, quote) if doi_identifier else None
    doi_precedes_title = bool(doi_span and doi_span[1] <= title_span[0])
    doi_established_by_source_url = bool(
        doi_identifier and doi_span is None and doi_url_identifies_work(doi, source_url)
    )
    prefix = quote[: title_span[0]]
    if doi_precedes_title:
        doi_prefix = quote[: doi_span[0]]
        doi_title_bridge = quote[doi_span[1] : title_span[0]]
        if (
            _doi_field_prefix_match(doi_prefix) is None
            or not re.fullmatch(r"[\s\W]*", doi_title_bridge)
            or not doi_url_identifies_work(doi, source_url)
        ):
            return False
    elif not doi_established_by_source_url and not (
        re.fullmatch(r"[\s\W]*", prefix)
        or re.fullmatch(r"(?:article\s+)?title\s*:\s*", prefix, re.IGNORECASE)
    ):
        return False
    elif doi_established_by_source_url and not (
        re.fullmatch(r"[\s\W]*", prefix)
        or re.fullmatch(r"(?:article\s+)?title\s*:\s*", prefix, re.IGNORECASE)
    ):
        return False

    quote_positions = _text_occurrences(normalized_source, normalized_quote)
    if not quote_positions:
        return False
    valid_context_positions = []
    for quote_position in quote_positions:
        source_title_position = quote_position + quote_title_position
        if source_title_position + len(normalized_title) > len(normalized_source):
            continue
        if (
            normalized_source[source_title_position : source_title_position + len(normalized_title)]
            != normalized_title
        ):
            continue
        title_start = source_offsets[source_title_position][0]
        mdpi_direct_article = bool(
            doi
            and source_url
            and (
                (host := (urlsplit(source_url).hostname or "").casefold()) == "mdpi.com"
                or host.endswith(".mdpi.com")
            )
            and doi_url_identifies_work(doi, source_url)
        )
        if mdpi_direct_article:
            article_bounds = _mdpi_article_header_bounds(source_text)
            quote_start = source_offsets[quote_position][0]
            quote_end = source_offsets[quote_position + len(normalized_quote) - 1][1]
            if (
                article_bounds is None
                or not article_bounds[0] <= title_start < article_bounds[1]
                or quote_start < article_bounds[0]
                or quote_end > article_bounds[1]
            ):
                continue
        if _has_bibliography_heading(source_text, title_start) and not mdpi_direct_article:
            continue
        if _has_navigation_heading(source_text, title_start):
            if len(quote_positions) != 1 or not doi_url_identifies_work(doi, source_url):
                continue
        valid_context_positions.append(quote_position)
    if not valid_context_positions:
        return False

    if doi:
        if doi_established_by_source_url:
            bridges = (between_title_and_roster,)
        elif doi_span is None:
            return False
        elif doi_precedes_title:
            if doi_span[0] > title_span[0] or title_span[1] - doi_span[1] > 700:
                return False
            bridges = (between_title_and_roster,)
        else:
            if (
                not roster_span[1] <= doi_span[0]
                or doi_span[1] - title_span[0] > 700
                or _doi_field_prefix_match(quote[: doi_span[0]]) is None
                or not re.fullmatch(r"[\s\W]*", quote[doi_span[1] :])
            ):
                return False
            bridge = quote[roster_span[1] : doi_span[0]]
            if not _author_to_doi_bridge_is_header_metadata(bridge):
                return False
            bridges = (between_title_and_roster, _strip_doi_field_suffix(bridge))
    else:
        if not is_stable_arxiv_work_url(source_url) or len(quote) > 700:
            return False
        bridge = quote[roster_span[1] :]
        if not _author_to_doi_bridge_is_header_metadata(bridge):
            return False
        bridges = (between_title_and_roster, bridge)

    for bridge in bridges:
        if _SECTION_WORDS.search(bridge):
            return False
        for field in re.finditer(r"\b([A-Za-z][A-Za-z -]{1,38})\s*:", bridge):
            if " ".join(field.group(1).casefold().split()) not in _ALLOWED_HEADER_FIELDS:
                return False
    return True


def _has_bibliography_heading(source_text: str, title_start: int) -> bool:
    """Reject a title first found below a standalone bibliography section heading.

    Match complete heading lines rather than any earlier occurrence of words
    such as ``references`` or ``related articles``. Publisher navigation often
    precedes a genuine article header and must not invalidate it.
    """
    prefix = source_text[:title_start]
    return any(_BIBLIOGRAPHY_HEADING.fullmatch(line) for line in prefix.splitlines())


def _mdpi_article_header_bounds(source_text: str) -> tuple[int, int] | None:
    """Return the exact article-header interval preceding MDPI's abstract marker."""
    article_markers = list(re.finditer(r"(?im)^\s*Article\s*$", source_text))
    abstract_marker = re.search(r"(?im)^\s*\[#html-abstract-title\]\s*$", source_text)
    if abstract_marker is None:
        return None
    article_marker = next(
        (match for match in reversed(article_markers) if match.end() < abstract_marker.start()),
        None,
    )
    if article_marker is None:
        return None
    return article_marker.end(), abstract_marker.start()


def _has_navigation_heading(source_text: str, title_start: int) -> bool:
    prefix = source_text[:title_start]
    return any(_NAVIGATION_HEADING.fullmatch(line) for line in prefix.splitlines())


def _text_occurrences(source: str, needle: str) -> list[int]:
    positions = []
    start = 0
    while (position := source.find(needle, start)) >= 0:
        positions.append(position)
        start = position + 1
    return positions


def is_stable_arxiv_work_url(source_url: str | None) -> bool:
    """Return whether a direct source URL contains a canonical arXiv work ID."""
    if not source_url:
        return False
    parsed = urlsplit(source_url)
    host = (parsed.hostname or "").casefold().rstrip(".")
    path = unquote(parsed.path).rstrip("/")
    if host not in {"arxiv.org", "export.arxiv.org"}:
        return False
    return bool(
        re.fullmatch(
            r"/(?:pdf|abs)/(?:\d{4}\.\d{4,5}|[A-Za-z0-9.-]+/\d{7})"
            r"(?:v\d+)?(?:\.pdf)?",
            path,
        )
    )


def doi_url_identifies_work(doi: str | None, source_url: str | None) -> bool:
    """Check that a DOI resolver or trusted publisher URL identifies this work."""
    if not doi or not source_url:
        return False
    normalized_doi = unquote(doi).casefold().strip()
    parsed = urlsplit(source_url)
    path = unquote(parsed.path).casefold().rstrip("/")
    host = (parsed.hostname or "").casefold().rstrip(".")
    if not path:
        return False
    full_doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", normalized_doi, flags=re.IGNORECASE)
    if host in {"doi.org", "dx.doi.org"}:
        return path.lstrip("/") == full_doi
    publisher_prefixes = {
        "nature.com": {"10.1038"},
        "springer.com": {"10.1007", "10.1023"},
        "iopscience.iop.org": {"10.1088"},
        "pmc.ncbi.nlm.nih.gov": set(),
        "pubs.rsc.org": {"10.1039"},
        "sciencedirect.com": {"10.1016"},
        "onlinelibrary.wiley.com": {"10.1002"},
        "journals.aps.org": {"10.1103"},
    }
    # MDPI article URLs identify the journal by ISSN and the work by
    # volume/issue/article number. For Materials, its DOI suffix is
    # ``ma{volume}{issue}{article}``; bind only when all four components match.
    if host == "mdpi.com" or host.endswith(".mdpi.com"):
        mdpi_path = re.fullmatch(r"/(\d{4}-\d{4})/(\d{1,3})/(\d{1,3})/(\d{1,6})", path)
        if mdpi_path is None or not full_doi.casefold().startswith("10.3390/"):
            return False
        issn, volume, issue, article = mdpi_path.groups()
        journal_codes_by_issn = {"1996-1944": ("ma",)}
        journal_codes = journal_codes_by_issn.get(issn)
        if not journal_codes:
            return False
        suffix = full_doi.split("/", 1)[-1]
        return any(
            suffix == f"{journal_code}{volume}{issue}{article}" for journal_code in journal_codes
        )
    publisher_domain = next(
        (domain for domain in publisher_prefixes if host == domain or host.endswith(f".{domain}")),
        None,
    )
    if publisher_domain is None:
        return False
    # Some publisher paths contain the complete DOI; that is an exact locator.
    # Others expose only a publisher-specific article suffix, which is not unique
    # across DOI registrants. In that case require the known registrant prefix too.
    suffix = full_doi.split("/", 1)[-1]
    if re.search(rf"(?<![\w]){re.escape(full_doi)}(?![\w-])", path):
        return True
    registrant_prefix = full_doi.split("/", 1)[0]
    return bool(
        registrant_prefix in publisher_prefixes[publisher_domain]
        and re.search(rf"(?:^|/){re.escape(suffix)}(?:\.pdf)?$", path)
    )


def _author_to_doi_bridge_is_header_metadata(bridge: str) -> bool:
    text = _strip_doi_field_suffix(bridge).strip(" .;,:-\t\r\n")
    if not text:
        return True
    if "\n" in text or "\r" in text:
        return False
    return bool(
        re.fullmatch(
            r"affiliations?\s*:\s*[\w\s,().&’'/-]{1,300}",
            text,
            re.IGNORECASE,
        )
    )


def _strip_doi_field_suffix(value: str) -> str:
    return re.sub(
        r"(?i)(?:doi\s*:\s*)?(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)\s*$",
        "",
        value,
    )


def _doi_field_prefix_match(prefix: str) -> re.Match[str] | None:
    return re.search(
        r"(?:(?:^)|(?:\r?\n[ \t]*)|(?:[.;][ \t]+))"
        r"(?:doi\s*:\s*)?(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)$",
        prefix,
        re.IGNORECASE,
    )


def _author_roster_span(
    quote: str, candidate_name: str, *, allow_multiline: bool = False
) -> tuple[int, int] | None:
    candidate_parts = re.findall(r"[^\W\d_]+", candidate_name, flags=re.UNICODE)
    if len(candidate_parts) < 2 or sum(len(part) > 1 for part in candidate_parts) < 2:
        return None
    source = quote.replace("\u00ad", "")
    label = _AUTHOR_LABEL.search(source)
    if label:
        start = label.start()
        body_start = label.end()
        body_end = _author_body_end(source, body_start)
        body = source[body_start:body_end]
        return (start, body_end) if _contains_author(body, candidate_name, labelled=True) else None

    offsets = []
    offset = 0
    for line in source.splitlines(keepends=True):
        end = _author_body_end(source, offset)
        offsets.append((offset, end, line))
        offset += len(line)
    for index, (start, end, _line) in enumerate(offsets):
        if _contains_author(source[start:end], candidate_name, labelled=False):
            return start, end
        if index + 1 < len(offsets):
            next_start, next_end, next_line = offsets[index + 1]
            if re.match(r"^\s*(?:and\b|[·•∙])", next_line, re.IGNORECASE):
                grouped = source[start:next_end]
                if _contains_author(grouped, candidate_name, labelled=False):
                    return start, next_end
    if allow_multiline:
        multiline = _multiline_author_roster_span(quote, candidate_name)
        if multiline is not None:
            return multiline
    return None


def _multiline_author_roster_span(quote: str, candidate_name: str) -> tuple[int, int] | None:
    """Find a consecutive, exact author list in a DOI-bound publisher header."""
    rows: list[tuple[int, int, str]] = []
    offset = 0
    title_seen = False
    for raw_line in quote.splitlines(keepends=True):
        line_end = offset + len(raw_line)
        line = raw_line.strip()
        if not line:
            offset = line_end
            continue
        if not title_seen:
            title_line = re.fullmatch(r"\[(?P<title>[^\[\]#].{3,398})\]", line)
            if title_line is None or len(title_line.group("title").split()) < 5:
                return None
            title_seen = True
            offset = line_end
            continue
        line = re.sub(r"^(?:and\s+)", "", line, flags=re.IGNORECASE)
        line = re.sub(r"\s+and\s*$", "", line, flags=re.IGNORECASE)
        line = line.rstrip(" ,.;")
        line = re.sub(r"\s*[*†‡]+$", "", line)
        line = line.rstrip(" ,.;")
        person = re.sub(r"\s+\d+(?:\s*,\s*\d+)*\s*$", "", line).strip()
        if not _AUTHOR_NAME.fullmatch(person):
            return None
        rows.append((offset, line_end, person))
        offset = line_end
    candidate_key = " ".join(candidate_name.replace("\u00ad", "").casefold().split())
    matching_rows = [
        row
        for row in rows
        if " ".join(row[2].replace("\u00ad", "").casefold().split()) == candidate_key
    ]
    if not title_seen or len(rows) < 2 or len(matching_rows) != 1:
        return None
    return rows[0][0], rows[-1][1]


def _author_body_end(source: str, start: int) -> int:
    end = len(source)
    newline = source.find("\n", start)
    if newline >= 0:
        end = min(end, newline)
    for match in re.finditer(
        r"\s+(?:affiliations?|doi|received|accepted|published|publication date|orcid|"
        r"volume|issue|pages|article number)\s*[:\-]|"
        r"\s+https?://(?:dx\.)?doi\.org/",
        source[start:end],
        re.IGNORECASE,
    ):
        end = min(end, start + match.start())
    return end


def _contains_author(body: str, candidate_name: str, *, labelled: bool) -> bool:
    entries = re.split(r"\s*(?:[·•∙]|,|&)\s*|\s+and\s+", " ".join(body.split()), flags=re.I)
    names = []
    for entry in entries:
        person = re.sub(r"\s*[\d,*†‡]+$", "", entry).strip(" .;:")
        if _AUTHOR_NAME.fullmatch(person):
            names.append(person)
    candidate_key = " ".join(candidate_name.replace("\u00ad", "").lower().split())
    return any(
        " ".join(name.replace("\u00ad", "").lower().split()) == candidate_key for name in names
    ) and (labelled or len(names) >= 2)


def _exact_text_span(needle: str, source: str) -> tuple[int, int] | None:
    normalized_needle = _normalize_with_offsets(needle)[0]
    normalized_source, offsets = _normalize_with_offsets(source)
    position = normalized_source.find(normalized_needle)
    if position < 0 or not normalized_needle:
        return None
    return offsets[position][0], offsets[position + len(normalized_needle) - 1][1]


def _normalize_with_offsets(value: str) -> tuple[str, list[tuple[int, int]]]:
    chars: list[str] = []
    offsets: list[tuple[int, int]] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\u00ad":
            index += 1
            continue
        if char.isspace():
            start = index
            while index < len(value) and (value[index].isspace() or value[index] == "\u00ad"):
                index += 1
            if chars and index < len(value):
                chars.append(" ")
                offsets.append((start, index))
            continue
        if char in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212":
            char = "-"
        lowered = char.lower()
        for normalized_char in lowered:
            chars.append(normalized_char)
            offsets.append((index, index + 1))
        index += 1
    return "".join(chars), offsets
