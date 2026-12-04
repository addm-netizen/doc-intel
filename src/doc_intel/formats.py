"""Detection of every accepted file kind, and native readers for the text formats.

Text formats (CSV, TSV, TXT, MD, HTML, JSON, XML) never go through OCR: they are decoded,
turned into Markdown and cut into pages at line ends so they chunk like any other document.
"""

import csv
import io
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Literal
from xml.dom import minidom

from bs4 import BeautifulSoup
from charset_normalizer import from_bytes
from liteparse import LayoutBlock, LayoutCell, ParsedPage
from markdownify import markdownify
from PIL import Image

from .archive import KINDS, detect_kind
from .chunker import render_table

log = logging.getLogger(__name__)

FULL_KINDS: tuple[str, ...] = KINDS + (
    "pptx",
    "ppt",
    "odp",
    "ods",
    "rtf",
    "csv",
    "tsv",
    "txt",
    "md",
    "html",
    "json",
    "xml",
    "eml",
    "msg",
)
TEXT_KINDS = frozenset({"csv", "tsv", "txt", "md", "html", "json", "xml", "eml", "msg"})
PAGE_CHARS = 4000
CSV_ROWS_PER_PAGE = 200
MAX_MARKDOWN_BYTES = 20 * 1024 * 1024

_OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_EXTENSION_KINDS = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
    ".html": "html",
    ".htm": "html",
    ".json": "json",
    ".xml": "xml",
    ".eml": "eml",
}
_LEGACY_CHARSETS = ["cp1252", "cp1250", "cp1251", "iso8859_15", "utf_16", "utf_16_le"]
_FENCE = re.compile(r"^```(\S*)\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def decode_text(data: bytes) -> str:
    """Decode bytes of unknown encoding (UTF-8/16, Windows-1252, Windows-1256, ...)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    return _decode_legacy(data)


def _is_arabic(text: str) -> bool:
    """True when Arabic letters dominate: upper-case French accents also decode to Arabic
    letters under cp1256, so a couple of them among Latin letters must not count."""
    letters = [c for c in text if c.isalpha()]
    arabic = sum("\u0600" <= c <= "\u06ff" for c in letters)
    return arabic >= 3 and arabic / len(letters) >= 0.5


def _decode_legacy(data: bytes) -> str:
    """Single-byte fallback: the detector is unreliable on short texts, so Arabic is tested
    directly and the Windows code pages are the default."""
    if _is_arabic(arabic := data.decode("cp1256", errors="replace")):
        return arabic
    if len(data) >= 64:
        best = from_bytes(data, cp_isolation=_LEGACY_CHARSETS).best()
        if best is not None:
            return str(best)
    return data.decode("cp1252", errors="replace")


def _office_zip_kind(data: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            members = z.namelist()
            # the main part, not just a ppt/ folder: a plain dossier ZIP can hold one
            if "ppt/presentation.xml" in members:
                return "pptx"
            if "mimetype" in members:
                mime = z.read("mimetype").strip()
                if mime.endswith(b".presentation"):
                    return "odp"
                if mime.endswith(b".spreadsheet"):
                    return "ods"
    except (zipfile.BadZipFile, KeyError, RuntimeError):
        return None
    return None


_WIDE_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")


def _has_binary_nul(data: bytes) -> bool:
    return b"\x00" in data[:8192] and not data.startswith(_WIDE_BOMS)


def _looks_like_text(data: bytes) -> bool:
    head = data[:8192]
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        if exc.start >= len(head) - 4:  # a multi-byte char cut by the 8 KB window
            return True
    # Legacy single-byte text: accept only if a charset detector finds one.
    return from_bytes(head).best() is not None


def _is_bmp(data: bytes) -> bool:
    """ "BM" alone also starts plain text: check reserved bytes and the DIB header size."""
    return (
        data.startswith(b"BM")
        and len(data) >= 18
        and data[6:10] == b"\x00\x00\x00\x00"
        and int.from_bytes(data[14:18], "little") in (12, 40, 52, 56, 108, 124)
    )


def detect_any(data: bytes, name: str) -> str:
    """Kind of a file, one of FULL_KINDS, or "unsupported". Refines archive.detect_kind."""
    kind = detect_kind(data, name)
    lower = name.lower()
    if kind == "zip":
        return _office_zip_kind(data) or "zip"
    if kind != "unsupported":
        return kind
    if data.startswith(b"PK\x03\x04"):
        return _office_zip_kind(data) or "unsupported"
    if data.startswith(b"{\\rtf"):
        return "rtf"
    if (
        (data.startswith(b"RIFF") and data[8:12] == b"WEBP")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or _is_bmp(data)
    ):
        return "image"
    if data.startswith(_OLE2):
        if lower.endswith(".ppt"):
            return "ppt"
        if lower.endswith(".msg"):
            return "msg"
        return "unsupported"
    if _has_binary_nul(data):
        return "unsupported"
    for ext, ext_kind in _EXTENSION_KINDS.items():
        if lower.endswith(ext):
            return ext_kind
    return "txt" if _looks_like_text(data) else "unsupported"


def html_to_markdown(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    md = markdownify(str(soup), heading_style="ATX")
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def _blocks(markdown: str) -> list[LayoutBlock]:
    blocks: list[LayoutBlock] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            blocks.append(LayoutBlock(kind="text", text="\n".join(paragraph).strip()))
            paragraph.clear()

    lines = markdown.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            body: list[str] = []
            i += 1
            while i < len(lines) and not _FENCE.match(lines[i]):
                body.append(lines[i])
                i += 1
            blocks.append(
                LayoutBlock(
                    kind="code", lang=fence.group(1) or None, lines=body, text="\n".join(body)
                )
            )
        elif m := _HEADING.match(line):
            flush()
            blocks.append(LayoutBlock(kind="heading", text=m.group(2), level=len(m.group(1))))
        elif not line.strip():
            flush()
        else:
            paragraph.append(line)
        i += 1
    flush()
    return blocks


def _split_pages(markdown: str, page_chars: int) -> list[str]:
    """Cut at line ends; a code fence cut in two is closed and reopened."""
    pages: list[str] = []
    current: list[str] = []
    size = 0
    fence: str | None = None  # opening fence line while inside a code block

    def close_page() -> None:
        nonlocal current, size
        if fence:
            current.append("```")
        pages.append("\n".join(current).strip("\n"))
        current = [fence] if fence else []
        size = len(fence) + 1 if fence else 0

    for line in markdown.split("\n"):
        pieces = [line[i : i + page_chars] for i in range(0, len(line), page_chars)] or [""]
        for piece in pieces:
            if current and size + len(piece) + 1 > page_chars:
                close_page()
            current.append(piece)
            size += len(piece) + 1
            if _FENCE.match(piece):
                fence = None if fence else piece
    if "".join(current).strip():
        pages.append("\n".join(current).strip("\n"))
    return [p for p in pages if p.strip() and not _FENCE.fullmatch(p.strip())]


def _page(number: int, markdown: str, blocks: list[LayoutBlock]) -> ParsedPage:
    return ParsedPage(
        page_num=number,
        width=0,
        height=0,
        text=markdown,
        markdown=markdown,
        page_label=str(number),
        blocks=blocks,
    )


def markdown_pages(markdown: str, page_chars: int = PAGE_CHARS) -> list[ParsedPage]:
    if not markdown.strip():
        return []
    return [_page(n, md, _blocks(md)) for n, md in enumerate(_split_pages(markdown, page_chars), 1)]


def _delimiter(sample: str, default: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return default


def _csv_pages(text: str, default_delimiter: str) -> list[ParsedPage]:
    delimiter = _delimiter(text[:8192], default_delimiter)
    csv.field_size_limit(MAX_MARKDOWN_BYTES)
    rows = [
        [" ".join(cell.split()) for cell in row]
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    ]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    header, body = rows[0], rows[1:]
    pages: list[ParsedPage] = []
    for start in range(0, max(len(body), 1), CSV_ROWS_PER_PAGE):
        chunk = [header, *body[start : start + CSV_ROWS_PER_PAGE]]
        cells = [[LayoutCell(text=v) for v in row] for row in chunk]
        pages.append(
            _page(
                len(pages) + 1,
                render_table(None, cells),
                [LayoutBlock(kind="merged_table", rows=cells)],
            )
        )
    return pages


def _pretty_json(text: str) -> str:
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except ValueError:
        return text


def _pretty_xml(data: bytes, text: str) -> str:
    try:  # parse the original bytes so the declared encoding is honoured
        pretty = minidom.parseString(data).toprettyxml(indent="  ")
    except Exception:  # noqa: BLE001 - any parse failure keeps the original text
        return text
    return "\n".join(line for line in pretty.split("\n") if line.strip())


def text_pages(data: bytes, kind: str) -> list[ParsedPage]:
    """Pages for csv, tsv, txt, md, html, json and xml files."""
    text = decode_text(data)
    if kind in ("csv", "tsv"):
        return _csv_pages(text, "\t" if kind == "tsv" else ",")
    if kind == "html":
        text = html_to_markdown(text)
    elif kind in ("json", "xml"):
        if not text.strip():
            return []
        body = _pretty_json(text) if kind == "json" else _pretty_xml(data, text)
        text = f"```{kind}\n{body.strip()}\n```"
    elif kind not in ("txt", "md"):
        raise ValueError(f"not a text kind: {kind}")
    return markdown_pages(text)


_SOFFICE = "soffice"
# Guard: without it LibreOffice would "convert" non-matching bytes as plain text.
_CONVERT_MAGIC = {
    "pptx": b"PK\x03\x04",
    "odp": b"PK\x03\x04",
    "ods": b"PK\x03\x04",
    "ppt": _OLE2,
    "rtf": b"{\\rtf",
    "docx": b"PK\x03\x04",
    "odt": b"PK\x03\x04",
    "doc": _OLE2,
}


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def _convert_failed(message: str) -> Exception:
    from .dossier import JobFailure  # late import: dossier imports this module

    return JobFailure("convert_failed", message)


# One LibreOffice at a time per process: several at once in one container crashed it
# (WrappedTargetRuntimeException) on files that convert fine alone.
_LO_LOCK = threading.Lock()
_LO_ATTEMPTS = 2  # a crash is retried once with a fresh profile; a timeout is not


def lo_convert(
    data: bytes, src_ext: str, target: Literal["pdf", "xlsx"], timeout_s: int = 120
) -> bytes:
    """Convert an Office file with headless LibreOffice (private profile per call)."""
    magic = _CONVERT_MAGIC.get(src_ext)
    if magic and not data.startswith(magic):
        raise _convert_failed(f"the file is not a valid .{src_ext} file")
    with _LO_LOCK:
        for attempt in range(_LO_ATTEMPTS):
            out = _lo_run(data, src_ext, target, timeout_s)
            if out is not None:
                return out
            if attempt + 1 < _LO_ATTEMPTS:
                log.warning("LibreOffice failed on a .%s file; retrying once", src_ext)
    raise _convert_failed(f"the .{src_ext} file could not be converted to {target}")


def _lo_run(data: bytes, src_ext: str, target: str, timeout_s: int) -> bytes | None:
    """One soffice run in a fresh work dir; None when it exits without an output."""
    tmp = Path(tempfile.mkdtemp(prefix="lo_"))
    try:
        src = tmp / f"in.{src_ext}"
        src.write_bytes(data)
        out_dir = tmp / "out"
        cmd = [
            _SOFFICE,
            f"-env:UserInstallation=file://{tmp}/profile",
            "--headless",
            "--norestore",
            "--convert-to",
            target,
            "--outdir",
            str(out_dir),
            str(src),
        ]
        try:
            # own process group: soffice is a wrapper around oosplash/soffice.bin
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise _convert_failed(f"LibreOffice could not be started: {exc}") from None
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            raise _convert_failed(f"conversion of the .{src_ext} file timed out") from None
        result = out_dir / f"in.{target}"
        if proc.returncode != 0 or not result.is_file() or result.stat().st_size == 0:
            return None
        return result.read_bytes()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


MAX_IMAGE_PIXELS = 50_000_000  # ~150 MB as RGB; bigger decoded images could OOM the worker


def to_png(data: bytes) -> bytes:
    """First frame of any Pillow-readable image, as PNG."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > MAX_IMAGE_PIXELS:  # Pillow only warns below ~179M px
                size = f"{img.width}x{img.height}"
                raise ValueError(f"{size} px is over the {MAX_IMAGE_PIXELS} px limit")
            img.seek(0)
            frame = img if img.mode in ("RGB", "L") else img.convert("RGB")
            out = io.BytesIO()
            frame.save(out, "PNG")
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise _convert_failed(f"the image could not be read: {exc}") from None
    return out.getvalue()
