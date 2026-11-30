"""File-kind detection and safe, recursive ZIP expansion for tender dossiers."""

import io
import re
import zipfile
from dataclasses import dataclass
from typing import Literal

KINDS = ("pdf", "zip", "xlsx", "xls", "docx", "doc", "odt", "image")
_JUNK = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|Thumbs\.db$|desktop\.ini$|~\$)", re.IGNORECASE)
_RATIO_CHECK_MIN_BYTES = 1024 * 1024  # tiny members compress extremely well; only check big ones


@dataclass
class Entry:
    file_name: str
    path: str
    kind: str
    data: bytes | None
    status: Literal["ok", "skipped"]
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class Limits:
    max_files: int = 200
    max_total_bytes: int = 500 * 1024 * 1024
    max_depth: int = 3
    max_ratio: int = 200


class ArchiveRejected(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _zip_kind(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            members = z.namelist()
            if any(n.startswith("xl/") for n in members):
                return "xlsx"
            if any(n.startswith("word/") for n in members):
                return "docx"
            if "mimetype" in members:
                mime = z.read("mimetype").strip()
                if mime == b"application/vnd.oasis.opendocument.text":
                    return "odt"
                return "unsupported"
    except (zipfile.BadZipFile, KeyError, RuntimeError):
        return "zip"  # let expand() report it as corrupt
    return "zip"


def detect_kind(data: bytes, name: str = "") -> str:
    lower = name.lower()
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        return _zip_kind(data)
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):  # OLE2: legacy Office
        if lower.endswith(".xls"):
            return "xls"
        if lower.endswith(".doc"):
            return "doc"
        return "unsupported"
    if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")):
        return "image"
    return "unsupported"


def _base(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1]


class _Expander:
    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.entries: list[Entry] = []
        self.total = 0
        self.seen: dict[str, int] = {}

    def _unique(self, name: str) -> str:
        count = self.seen.get(name.lower(), 0) + 1
        self.seen[name.lower()] = count
        if count == 1:
            return name
        stem, dot, ext = name.rpartition(".")
        return f"{stem} ({count}).{ext}" if dot and stem else f"{name} ({count})"

    def add(self, path: str, kind: str, data: bytes | None, status="ok", code=None, msg=None):
        if len(self.entries) >= self.limits.max_files:
            raise ArchiveRejected(
                "too_large", f"more than {self.limits.max_files} files in the archive"
            )
        self.entries.append(Entry(self._unique(_base(path)), path, kind, data, status, code, msg))

    def zip(self, data: bytes, prefix: str, depth: int) -> None:
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
            infos = archive.infolist()
        except (zipfile.BadZipFile, ValueError) as exc:
            raise ArchiveRejected("corrupt", f"the ZIP file could not be read: {exc}") from None
        with archive:
            for info in infos:
                name = info.filename
                path = prefix + name
                if info.is_dir() or _JUNK.search(name) or info.file_size == 0:
                    continue
                if info.flag_bits & 0x1:
                    self.add(path, "unknown", None, "skipped", "encrypted", "password-protected")
                    continue
                if (
                    info.file_size > _RATIO_CHECK_MIN_BYTES
                    and info.file_size / max(info.compress_size, 1) > self.limits.max_ratio
                ):
                    raise ArchiveRejected("zip_bomb", f"{name} expands suspiciously far")
                self.total += info.file_size
                if self.total > self.limits.max_total_bytes:
                    raise ArchiveRejected(
                        "too_large",
                        f"the archive expands to more than "
                        f"{self.limits.max_total_bytes // (1024 * 1024)} MB",
                    )
                try:
                    member = archive.read(info)
                except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                    self.add(path, "unknown", None, "skipped", "corrupt", str(exc))
                    continue
                kind = detect_kind(member, name)
                if kind == "zip":
                    if depth + 1 > self.limits.max_depth:
                        self.add(path, "zip", None, "skipped", "too_large", "ZIP nested too deep")
                    else:
                        self.zip(member, path + "/", depth + 1)
                elif kind == "unsupported":
                    self.add(path, kind, None, "skipped", "unsupported_type", "unsupported type")
                else:
                    self.add(path, kind, member)


def expand(data: bytes, name: str, limits: Limits) -> list[Entry]:
    """Return the dossier's files. A non-ZIP upload is a single entry."""
    kind = detect_kind(data, name)
    if kind != "zip":
        status = "skipped" if kind == "unsupported" else "ok"
        code = "unsupported_type" if status == "skipped" else None
        return [Entry(name, name, kind, data if status == "ok" else None, status, code)]
    expander = _Expander(limits)
    expander.zip(data, "", 0)
    return expander.entries
