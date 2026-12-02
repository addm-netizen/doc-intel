"""File-kind detection and safe, recursive ZIP expansion for tender dossiers."""

import io
import re
import zipfile
from collections.abc import Callable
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
    def __init__(self, limits: Limits, detect: Callable[[bytes, str], str] = detect_kind) -> None:
        self.limits = limits
        self.detect = detect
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
                self.member(path, name, member, depth)

    def member(self, path: str, name: str, data: bytes, depth: int) -> None:
        """File one extracted member (ZIP member or email attachment), recursing into containers."""
        kind = self.detect(data, name)
        if kind in ("zip", "eml", "msg"):
            if depth + 1 > self.limits.max_depth:
                what = "ZIP" if kind == "zip" else "email"
                self.add(path, kind, None, "skipped", "too_large", f"{what} nested too deep")
            elif kind == "zip":
                self.zip(data, path + "/", depth + 1)
            else:
                self.email(data, path, kind, depth + 1)
        elif kind == "unsupported":
            self.add(path, kind, None, "skipped", "unsupported_type", "unsupported type")
        else:
            self.add(path, kind, data)

    def email(self, data: bytes, path: str, kind: str, depth: int) -> None:
        from .emails import read_email  # lazy: formats imports archive

        try:
            mail = read_email(data, kind)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 - any parser failure means a corrupt email
            self.add(path, kind, None, "skipped", "corrupt", f"the email could not be read: {exc}")
            return
        self.add(path, kind, data)
        for att_name, att_data in mail.attachments:
            if not att_data:
                continue
            self.total += len(att_data)
            if self.total > self.limits.max_total_bytes:
                raise ArchiveRejected(
                    "too_large",
                    f"the archive expands to more than "
                    f"{self.limits.max_total_bytes // (1024 * 1024)} MB",
                )
            self.member(f"{path}/{att_name}", att_name, att_data, depth)


def expand(
    data: bytes,
    name: str,
    limits: Limits,
    detect: Callable[[bytes, str], str] = detect_kind,
) -> list[Entry]:
    """Return the dossier's files. A non-container upload is a single entry."""
    kind = detect(data, name)
    expander = _Expander(limits, detect)
    if kind == "zip":
        expander.zip(data, "", 0)
    elif kind in ("eml", "msg"):
        expander.email(data, name, kind, 0)
    else:
        status = "skipped" if kind == "unsupported" else "ok"
        code = "unsupported_type" if status == "skipped" else None
        return [Entry(name, name, kind, data if status == "ok" else None, status, code)]
    return expander.entries
