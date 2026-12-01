"""Offline, page-aware extraction from authorized local PDF and HTML snapshots."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import subprocess
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class StrictDocumentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DocumentLayoutBlock(StrictDocumentModel):
    """A stable, source-located text, table, or visual region from one page."""

    block_id: str
    block_index: int
    block_type: str
    locator: str
    text: str = ""
    parent_block_id: str | None = None
    source_start: int = 0
    source_end: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    column_index: int | None = None
    model_hints: tuple[str, ...] = ()
    associated_models: tuple[str, ...] = ()
    model_context_block_ids: tuple[str, ...] = ()
    table_rows: tuple[tuple[str | None, ...], ...] = ()
    ambiguous_layout: bool = False
    ambiguity_reason: str | None = None


class DocumentPage(StrictDocumentModel):
    page_number: int
    locator: str
    title: str | None = None
    text: str
    page_width: float | None = None
    page_height: float | None = None
    layout_blocks: tuple[DocumentLayoutBlock, ...] = ()
    layout_status: str = "unavailable"


class DocumentExtraction(StrictDocumentModel):
    source_url: str | None = None
    local_path: str
    media_type: str
    sha256: str
    byte_length: int
    status: str
    pages: tuple[DocumentPage, ...] = ()
    page_count: int = 0
    warnings: tuple[str, ...] = ()


class DocumentExtractionError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


PdfPageReader = Callable[[Path], tuple[str, ...]]


def extract_document(
    local_path: str | Path,
    *,
    source_url: str | None = None,
    pdf_page_reader: PdfPageReader | None = None,
    max_bytes: int = 25_000_000,
) -> DocumentExtraction:
    """Extract local source text only; the function does not fetch source URLs."""
    path = Path(local_path)
    try:
        raw = path.read_bytes()
    except OSError:
        raise DocumentExtractionError("document_unreadable") from None
    if not raw:
        raise DocumentExtractionError("empty_document")
    if len(raw) > max_bytes:
        raise DocumentExtractionError("document_too_large")
    digest = hashlib.sha256(raw).hexdigest()
    if raw.startswith(b"%PDF-") or path.suffix.casefold() == ".pdf":
        if not raw.startswith(b"%PDF-"):
            raise DocumentExtractionError("invalid_pdf_header")
        if pdf_page_reader is None:
            pages = _read_pdf_layout(path, digest)
        else:
            pages_text = pdf_page_reader(path)
            pages = tuple(
                _page_with_single_fallback_block(index, _clean_text(text), digest)
                for index, text in enumerate(pages_text, start=1)
            )
        usable = tuple(page for page in pages if page.text)
        return DocumentExtraction(
            source_url=source_url,
            local_path=str(path.resolve()),
            media_type="application/pdf",
            sha256=digest,
            byte_length=len(raw),
            status="extracted" if usable else "no_extractable_text",
            pages=pages,
            page_count=len(pages),
            warnings=() if usable else ("PDF has no extractable text; OCR was not attempted.",),
        )
    if _looks_like_html(raw, path):
        parser = _PageAwareHTMLParser(digest)
        try:
            parser.feed(raw.decode("utf-8-sig", errors="replace"))
            parser.close()
        except Exception:
            raise DocumentExtractionError("invalid_html") from None
        pages = parser.pages()
        return DocumentExtraction(
            source_url=source_url,
            local_path=str(path.resolve()),
            media_type="text/html",
            sha256=digest,
            byte_length=len(raw),
            status="extracted" if any(page.text for page in pages) else "no_extractable_text",
            pages=pages,
            page_count=len(pages),
        )
    raise DocumentExtractionError("unsupported_document_type")


def _looks_like_html(raw: bytes, path: Path) -> bool:
    return (
        path.suffix.casefold() in {".html", ".htm"}
        or b"<html" in raw[:2048].lower()
        or b"<!doctype html" in raw[:2048].lower()
    )


def _read_pdf_pages(path: Path) -> tuple[str, ...]:
    try:
        import fitz  # PyMuPDF is optional and used only when already installed.

        with fitz.open(path) as document:
            return tuple(page.get_text("text") for page in document)
    except ImportError:
        pass
    except Exception:
        raise DocumentExtractionError("pdf_parse_failed") from None
    executable = shutil.which("pdftotext")
    if not executable:
        raise DocumentExtractionError("pdf_backend_unavailable")
    try:
        result = subprocess.run(
            [executable, "-layout", "-enc", "UTF-8", str(path), "-"],
            check=True,
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        raise DocumentExtractionError("pdf_parse_failed") from None
    try:
        text = result.stdout.decode("utf-8", errors="replace")
    except Exception:
        raise DocumentExtractionError("pdf_decode_failed") from None
    return tuple(text.split("\f")[:-1] if text.endswith("\f") else text.split("\f"))


def _clean_text(value: str) -> str:
    value = html.unescape(value).replace("\x00", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line).strip()


class _PageAwareHTMLParser(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "template"}
    _BLOCKS = {"p", "li", "div", "section", "article", "tr", "td", "th", "br", "main"}

    def __init__(self, document_sha256: str) -> None:
        super().__init__(convert_charrefs=True)
        self._document_sha256 = document_sha256
        self._skip_depth = 0
        self._title_parts: list[str] = []
        self._in_title = False
        self._in_head = False
        self._current_heading: str | None = None
        self._current_anchor: str | None = None
        self._current_parts: list[str] = []
        self._sections: list[tuple[str | None, str | None, str]] = []
        self._heading_parts: list[str] = []
        self._in_heading = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = dict(attrs)
        if tag in self._SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "head":
            self._in_head = True
        if tag == "title":
            self._in_title = True
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_section()
            self._in_heading = True
            self._heading_parts = []
            self._current_anchor = attrs_map.get("id") or attrs_map.get("name")
        if tag == "a" and attrs_map.get("id"):
            self._current_anchor = attrs_map["id"]
        if tag in self._BLOCKS and self._current_parts and self._current_parts[-1] != "\n":
            self._current_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "head":
            self._in_head = False
        if tag == "title":
            self._in_title = False
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._current_heading = _clean_text(" ".join(self._heading_parts)) or None
            self._in_heading = False
        if tag in self._BLOCKS and self._current_parts and self._current_parts[-1] != "\n":
            self._current_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
        if self._in_head:
            return
        if self._in_heading:
            self._heading_parts.append(data)
        else:
            self._current_parts.append(data)

    def pages(self) -> tuple[DocumentPage, ...]:
        self._flush_section()
        title = _clean_text(" ".join(self._title_parts)) or None
        rows: list[DocumentPage] = []
        for heading, anchor, content in self._sections:
            text = _clean_text(content)
            if not text and not heading:
                continue
            locator = f"#{anchor}" if anchor else heading or "HTML document"
            rows.append(
                DocumentPage(
                    page_number=len(rows) + 1,
                    locator=locator,
                    title=heading or title,
                    text=text,
                    layout_blocks=_html_layout_blocks(
                        text,
                        document_sha256=self._document_sha256,
                        page_number=len(rows) + 1,
                        locator=locator,
                    ),
                    layout_status="html_sections",
                )
            )
        return tuple(rows)

    def _flush_section(self) -> None:
        content = "".join(self._current_parts)
        if content.strip() or self._current_heading:
            self._sections.append((self._current_heading, self._current_anchor, content))
        self._current_parts = []
        self._current_anchor = None


def _stable_block_id(
    document_sha256: str,
    page_number: int,
    block_index: int,
    block_type: str,
    bbox: tuple[float, float, float, float] | None,
    text: str,
    offset: tuple[int, int] | None = None,
) -> str:
    payload = json.dumps(
        {
            "document_sha256": document_sha256,
            "page": page_number,
            "index": block_index,
            "type": block_type,
            "bbox": [round(value, 1) for value in bbox] if bbox else None,
            "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "offset": offset,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"p{page_number}-b{block_index}-{hashlib.sha256(payload.encode()).hexdigest()[:12]}"


def _page_with_single_fallback_block(
    page_number: int, text: str, document_sha256: str
) -> DocumentPage:
    block_id = _stable_block_id(document_sha256, page_number, 0, "text", None, text)
    block = DocumentLayoutBlock(
        block_id=block_id,
        block_index=0,
        block_type="text",
        locator=f"PDF page {page_number}; layout unavailable; block {block_id}",
        text=text,
        ambiguous_layout=True,
        ambiguity_reason="PDF text backend did not expose positioned blocks or columns.",
    )
    return DocumentPage(
        page_number=page_number,
        locator=f"PDF page {page_number}",
        text=text,
        layout_blocks=(block,),
        layout_status="text_only_fallback",
    )


def _read_pdf_layout(path: Path, document_sha256: str) -> tuple[DocumentPage, ...]:
    try:
        import pymupdf as fitz

        document = fitz.open(path)
    except ImportError:
        raise DocumentExtractionError("pdf_layout_backend_unavailable") from None
    except Exception:
        raise DocumentExtractionError("pdf_parse_failed") from None

    pages: list[DocumentPage] = []
    try:
        for page_number, pdf_page in enumerate(document, start=1):
            native_blocks = pdf_page.get_text("dict").get("blocks", [])
            width = float(pdf_page.rect.width)
            height = float(pdf_page.rect.height)
            text_rows: list[tuple[tuple[float, float, float, float], str]] = []
            visual_rows: list[tuple[tuple[float, float, float, float], str]] = []
            for native in native_blocks:
                bbox = tuple(float(value) for value in native.get("bbox", (0, 0, 0, 0)))
                if native.get("type") == 0:
                    lines = []
                    for line in native.get("lines", []):
                        line_text = "".join(span.get("text", "") for span in line.get("spans", []))
                        if line_text.strip():
                            lines.append(line_text)
                    value = _clean_text("\n".join(lines))
                    if value:
                        text_rows.append((bbox, value))
                elif native.get("type") == 1:
                    visual_rows.append((bbox, ""))

            columns = _cluster_columns(text_rows, width)
            ordered = sorted(
                [(bbox, value, "text", column) for bbox, value, column in columns]
                + [(bbox, value, "visual", None) for bbox, value in visual_rows],
                key=lambda item: (round(item[0][1], 1), round(item[0][0], 1)),
            )
            blocks: list[DocumentLayoutBlock] = []
            for block_index, (bbox, value, kind, column_index) in enumerate(ordered):
                block_type = "visual_region" if kind == "visual" else _classify_block(value)
                ambiguous = kind == "visual"
                reason = "Image-only visual region; OCR was not attempted." if ambiguous else None
                block_id = _stable_block_id(
                    document_sha256, page_number, block_index, block_type, bbox, value
                )
                blocks.append(
                    DocumentLayoutBlock(
                        block_id=block_id,
                        block_index=block_index,
                        block_type=block_type,
                        locator=(
                            f"PDF page {page_number}; block {block_id}; "
                            f"bbox {tuple(round(v, 1) for v in bbox)}; column {column_index}"
                        ),
                        text=value,
                        bbox=bbox,
                        column_index=column_index,
                        ambiguous_layout=ambiguous,
                        ambiguity_reason=reason,
                    )
                )
            blocks.extend(_table_candidate_blocks(pdf_page, page_number, document_sha256, blocks))
            blocks = [
                block.model_copy(update={"block_index": index})
                for index, block in enumerate(blocks)
            ]
            blocks = list(_associate_model_context(blocks))
            page_text = _clean_text(pdf_page.get_text("text"))
            pages.append(
                DocumentPage(
                    page_number=page_number,
                    locator=f"PDF page {page_number}",
                    text=page_text,
                    page_width=width,
                    page_height=height,
                    layout_blocks=tuple(blocks),
                    layout_status="positioned_blocks",
                )
            )
    finally:
        document.close()
    return tuple(pages)


def _cluster_columns(
    rows: list[tuple[tuple[float, float, float, float], str]], page_width: float
) -> list[tuple[tuple[float, float, float, float], str, int | None]]:
    # Cluster columns within vertical bands. Otherwise chart labels or a schematic
    # in one part of a page can bridge two unrelated columns elsewhere on the page.
    assignments: dict[tuple[int, float], int] = {}
    narrow = [row for row in rows if row[0][2] - row[0][0] < page_width * 0.68]
    bands: dict[int, list[tuple[float, float]]] = {}
    for bbox, _ in narrow:
        vertical_band = int(bbox[1] // 120)
        bands.setdefault(vertical_band, []).append((round(bbox[0], 1), bbox[0]))
    gap = max(34.0, page_width * 0.105)
    for vertical_band, starts_in_band in bands.items():
        starts = sorted({start for start, _ in starts_in_band})
        clusters: list[list[float]] = []
        for start in starts:
            if not clusters or start - clusters[-1][0] > gap:
                clusters.append([start])
            else:
                clusters[-1].append(start)
        for index, group in enumerate(clusters):
            for start in group:
                assignments[(vertical_band, start)] = index
    result: list[tuple[tuple[float, float, float, float], str, int | None]] = []
    for bbox, text in rows:
        if bbox[2] - bbox[0] >= page_width * 0.68:
            column_index = -1  # full-width material stays separate from neighboring columns
        else:
            vertical_band = int(bbox[1] // 120)
            column_index = assignments.get((vertical_band, round(bbox[0], 1)))
        result.append((bbox, text, column_index))
    return result


def _classify_block(text: str) -> str:
    start = text.strip()
    if re.match(r"(?i)^(?:fig(?:ure)?|schematic|typical .* schematic|table)\b", start):
        return "caption"
    if re.match(r"(?i)^ATC\s+(?:\d{3,4}|Flagship)\b", start):
        return "model_caption"
    return "text"


def _model_designations(text: str) -> tuple[str, ...]:
    result: list[str] = []
    for match in re.finditer(r"(?i)\bATC\s*[-–]?\s*(Flagship\s+Series|Series|\d{3,4})\b", text):
        designation = " ".join(match.group(1).split())
        name = f"ATC {designation}"
        if name.casefold() not in {item.casefold() for item in result}:
            result.append(name)
    return tuple(result)


def _associate_model_context(
    blocks: list[DocumentLayoutBlock], *, max_gap_points: float = 24.0
) -> tuple[DocumentLayoutBlock, ...]:
    """Carry an explicit model label to adjacent text only within the same PDF column."""
    result = list(blocks)
    rows_by_column: dict[int, list[int]] = {}
    for index, block in enumerate(result):
        if block.bbox is not None and block.column_index is not None:
            rows_by_column.setdefault(block.column_index, []).append(index)
    for indexes in rows_by_column.values():
        indexes.sort(key=lambda index: (result[index].bbox[1], result[index].bbox[0]))  # type: ignore[index]
        previous: DocumentLayoutBlock | None = None
        for index in indexes:
            block = result[index]
            if block.block_type in {"visual_region", "table_candidate"}:
                previous = None
                continue
            own_hints = _model_designations(block.text)
            if own_hints:
                updated = block.model_copy(
                    update={"model_hints": own_hints, "associated_models": own_hints}
                )
                result[index] = updated
                previous = updated
                continue
            if previous is None or previous.bbox is None or block.bbox is None:
                previous = block
                continue
            vertical_gap = block.bbox[1] - previous.bbox[3]
            same_column = block.column_index == previous.column_index
            if same_column and -6.0 <= vertical_gap <= max_gap_points:
                context_models = previous.associated_models or previous.model_hints
                context_ids = tuple(
                    dict.fromkeys(
                        (*previous.model_context_block_ids, previous.block_id)
                        if previous.model_hints
                        else previous.model_context_block_ids
                    )
                )
                updated = block.model_copy(
                    update={
                        "associated_models": context_models,
                        "model_context_block_ids": context_ids,
                    }
                )
                result[index] = updated
                previous = updated
            else:
                previous = block
    return tuple(result)


def _table_candidate_blocks(
    page: object,
    page_number: int,
    document_sha256: str,
    existing: list[DocumentLayoutBlock],
) -> list[DocumentLayoutBlock]:
    """Retain detected table cells without treating geometry detection as certainty."""
    try:
        finder = page.find_tables
        found = finder()
    except Exception:
        return []
    rows: list[DocumentLayoutBlock] = []
    for table_index, table in enumerate(getattr(found, "tables", [])):
        try:
            cells = table.extract()
            bbox = tuple(float(value) for value in table.bbox)
        except Exception:
            continue
        table_rows = tuple(
            tuple(None if cell is None else _clean_text(str(cell)) or None for cell in row)
            for row in cells
        )
        cell_text = "\n".join(" | ".join(cell or "" for cell in row) for row in table_rows)
        # PDF table detectors may mistake plots and schematics for grids. Preserve the
        # result but require human/source-block review before using it as a claim locator.
        ambiguous = True
        block_index = len(existing) + table_index
        block_id = _stable_block_id(
            document_sha256,
            page_number,
            block_index,
            "table_candidate",
            bbox,
            cell_text,
        )
        rows.append(
            DocumentLayoutBlock(
                block_id=block_id,
                block_index=block_index,
                block_type="table_candidate",
                locator=(
                    f"PDF page {page_number}; table candidate {table_index + 1}; "
                    f"block {block_id}; bbox {tuple(round(v, 1) for v in bbox)}"
                ),
                text=cell_text,
                bbox=bbox,
                table_rows=table_rows,
                ambiguous_layout=ambiguous,
                ambiguity_reason=(
                    "Table-grid detection is heuristic and may describe a chart or schematic; "
                    "cell ordering and source meaning require review."
                ),
            )
        )
    return rows


def _html_layout_blocks(
    text: str, *, document_sha256: str, page_number: int, locator: str
) -> tuple[DocumentLayoutBlock, ...]:
    blocks: list[DocumentLayoutBlock] = []
    for index, chunk in enumerate(line.strip() for line in text.splitlines() if line.strip()):
        block_type = _classify_block(chunk)
        block_id = _stable_block_id(document_sha256, page_number, index, block_type, None, chunk)
        blocks.append(
            DocumentLayoutBlock(
                block_id=block_id,
                block_index=index,
                block_type=block_type,
                locator=f"{locator}; block {block_id}",
                text=chunk,
                ambiguous_layout=True,
                ambiguity_reason="HTML section extraction has no geometric layout metadata.",
            )
        )
    return tuple(blocks)
