"""Job records + files behind one interface.

``InMemoryStore`` backs the tests; ``ModalStore`` keeps job records in a
``modal.Dict`` and files on a ``modal.Volume`` mounted at ``root``.
"""

import json
import threading
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from .models import Job, JobStatus, utcnow

_IDEM_PREFIX = "idem:"
FileKind = str  # "upload" | "result"


class Store(Protocol):
    def create_job(self, job: Job, pdf: bytes) -> None: ...
    def get_job(self, job_id: str) -> Job | None: ...
    def update_job(self, job_id: str, **fields: Any) -> Job: ...
    def transition(self, job_id: str, to: JobStatus, **fields: Any) -> bool: ...
    def find_by_idempotency_key(self, key: str, within: timedelta) -> Job | None: ...
    def read_pdf(self, job_id: str) -> bytes: ...
    def delete_pdf(self, job_id: str) -> None: ...
    def write_result(self, job_id: str, result: dict) -> None: ...
    def read_result(self, job_id: str) -> dict | None: ...
    def delete_job(self, job_id: str) -> None: ...
    def list_jobs(self) -> Iterable[Job]: ...
    def list_files(self) -> list[tuple[FileKind, str, datetime]]: ...
    def delete_file(self, kind: FileKind, job_id: str) -> None: ...


class _RecordStore:
    """Shared logic over two primitives: ``_load`` and ``_save`` of job records."""

    def _load(self, job_id: str) -> Job | None:
        raise NotImplementedError

    def _save(self, job: Job) -> None:
        raise NotImplementedError

    def _idem_get(self, key: str) -> str | None:
        raise NotImplementedError

    def get_job(self, job_id: str) -> Job | None:
        return self._load(job_id)

    def update_job(self, job_id: str, **fields: Any) -> Job:
        job = self._load(job_id)
        if job is None:
            raise KeyError(job_id)
        job = job.with_fields(**fields)
        self._save(job)
        return job

    def transition(self, job_id: str, to: JobStatus, **fields: Any) -> bool:
        """Move a job to ``to`` unless it is already terminal.

        Read-check-write, not atomic. The only racing writers are the worker and
        the stuck-job sweeper, and both go through this guard, so whichever makes
        the job terminal first wins and the other becomes a no-op.
        """
        job = self._load(job_id)
        if job is None or job.is_terminal:
            return False
        self._save(job.with_fields(status=to, **fields))
        return True

    def find_by_idempotency_key(self, key: str, within: timedelta) -> Job | None:
        job_id = self._idem_get(key)
        job = self._load(job_id) if job_id else None
        if job is None or utcnow() - job.created_at > within:
            return None
        return job


class InMemoryStore(_RecordStore):
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.pdfs: dict[str, bytes] = {}
        self.results: dict[str, dict] = {}
        self.idem: dict[str, str] = {}
        self.file_times: dict[tuple[FileKind, str], datetime] = {}

    def _load(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def _save(self, job: Job) -> None:
        self.jobs[job.job_id] = job

    def _idem_get(self, key: str) -> str | None:
        return self.idem.get(key)

    def create_job(self, job: Job, pdf: bytes) -> None:
        self.pdfs[job.job_id] = pdf
        self.file_times[("upload", job.job_id)] = utcnow()
        self._save(job)
        if job.idempotency_key:
            self.idem[job.idempotency_key] = job.job_id

    def read_pdf(self, job_id: str) -> bytes:
        if job_id not in self.pdfs:
            raise FileNotFoundError(job_id)
        return self.pdfs[job_id]

    def delete_pdf(self, job_id: str) -> None:
        self.pdfs.pop(job_id, None)

    def write_result(self, job_id: str, result: dict) -> None:
        self.results[job_id] = json.loads(json.dumps(result))
        self.file_times[("result", job_id)] = utcnow()

    def read_result(self, job_id: str) -> dict | None:
        return self.results.get(job_id)

    def delete_job(self, job_id: str) -> None:
        job = self.jobs.pop(job_id, None)
        if job and job.idempotency_key:
            self.idem.pop(job.idempotency_key, None)
        self.pdfs.pop(job_id, None)
        self.results.pop(job_id, None)

    def list_jobs(self) -> Iterable[Job]:
        return list(self.jobs.values())

    def list_files(self) -> list[tuple[FileKind, str, datetime]]:
        files = [("upload", jid) for jid in self.pdfs] + [("result", jid) for jid in self.results]
        return [(k, jid, self.file_times.get((k, jid), utcnow())) for k, jid in files]

    def delete_file(self, kind: FileKind, job_id: str) -> None:
        (self.pdfs if kind == "upload" else self.results).pop(job_id, None)


class ModalStore(_RecordStore):
    """``jobs`` is a ``modal.Dict`` (any dict-like works); ``volume`` a ``modal.Volume``."""

    def __init__(self, jobs: Any, volume: Any, root: str = "/data") -> None:
        self.jobs = jobs
        self.volume = volume
        self.root = Path(root)
        # Volume.reload() fails while files are open, and the web container serves
        # many requests at once, so every file operation runs under one lock.
        self._fs_lock = threading.RLock()

    def _pdf_path(self, job_id: str) -> Path:
        return self.root / "uploads" / f"{job_id}.pdf"

    def _result_path(self, job_id: str) -> Path:
        return self.root / "results" / f"{job_id}.json"

    def _load(self, job_id: str) -> Job | None:
        raw = self.jobs.get(job_id)
        return Job.model_validate(raw) if raw is not None else None

    def _save(self, job: Job) -> None:
        self.jobs[job.job_id] = job.model_dump(mode="json")

    def _idem_get(self, key: str) -> str | None:
        return self.jobs.get(_IDEM_PREFIX + key)

    def _write(self, path: Path, data: bytes) -> None:
        with self._fs_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self.volume.commit()

    def _read(self, path: Path) -> bytes:
        with self._fs_lock:
            self.volume.reload()
            return path.read_bytes()

    def _remove(self, path: Path) -> None:
        with self._fs_lock:
            self.volume.reload()  # see files other containers committed since our last reload
            if path.exists():
                path.unlink()
                self.volume.commit()

    def create_job(self, job: Job, pdf: bytes) -> None:
        self._write(self._pdf_path(job.job_id), pdf)
        self._save(job)
        if job.idempotency_key:
            self.jobs[_IDEM_PREFIX + job.idempotency_key] = job.job_id

    def read_pdf(self, job_id: str) -> bytes:
        return self._read(self._pdf_path(job_id))

    def delete_pdf(self, job_id: str) -> None:
        self._remove(self._pdf_path(job_id))

    def write_result(self, job_id: str, result: dict) -> None:
        self._write(self._result_path(job_id), json.dumps(result, ensure_ascii=False).encode())

    def read_result(self, job_id: str) -> dict | None:
        try:
            return json.loads(self._read(self._result_path(job_id)))
        except FileNotFoundError:
            return None

    def delete_job(self, job_id: str) -> None:
        job = self._load(job_id)
        if job and job.idempotency_key:
            self.jobs.pop(_IDEM_PREFIX + job.idempotency_key, None)
        self.jobs.pop(job_id, None)
        self._remove(self._pdf_path(job_id))
        self._remove(self._result_path(job_id))

    def list_jobs(self) -> Iterable[Job]:
        return [
            Job.model_validate(value)
            for key, value in self.jobs.items()
            if not str(key).startswith(_IDEM_PREFIX)
        ]

    def _path(self, kind: FileKind, job_id: str) -> Path:
        return self._pdf_path(job_id) if kind == "upload" else self._result_path(job_id)

    def list_files(self) -> list[tuple[FileKind, str, datetime]]:
        """Scan the Volume itself, so files outlive neither a lost nor an expired record."""
        with self._fs_lock:
            return self._scan()

    def _scan(self) -> list[tuple[FileKind, str, datetime]]:
        self.volume.reload()
        found = []
        for kind, folder, suffix in (("upload", "uploads", ".pdf"), ("result", "results", ".json")):
            directory = self.root / folder
            if not directory.is_dir():
                continue
            for entry in directory.iterdir():
                if entry.suffix == suffix:
                    modified = datetime.fromtimestamp(entry.stat().st_mtime, UTC)
                    found.append((kind, entry.stem, modified))
        return found

    def delete_file(self, kind: FileKind, job_id: str) -> None:
        self._remove(self._path(kind, job_id))
