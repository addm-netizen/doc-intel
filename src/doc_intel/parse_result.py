"""The `parse-1` result of a parse job (POST /v1/parse)."""

from .dossier import FileResult
from .models import Job


def _page_markdown(file: FileResult) -> str:
    pages = "\n\n".join(f"<!-- page {p['label']} -->\n{p['text']}" for p in file.pages)
    return f"# {file.path}\n\n{pages}\n"


def build_parse_result(job: Job, files: list[FileResult], duration_ms: int) -> dict:
    output = job.output or "both"
    parsed = [f for f in files if f.status == "parsed"]
    chunks, warnings = [], []
    for index, f in enumerate(files):
        for c in f.chunks:
            d = c.to_dict(job.job_id, file_index=index)
            d.pop("bboxes", None)
            chunks.append({**d, "file_name": f.file_name, "path": f.path})
        warnings += [{"file": f.file_name, **w} for w in f.warnings]
        if f.status != "parsed":
            reason = f"{f.error.code}: {f.error.message}" if f.error else f.status
            warnings.append(
                {"file": f.file_name, "page": None, "message": f"{f.file_name} not read ({reason})"}
            )
    result: dict = {
        "schema": "parse-1",
        "job_id": job.job_id,
        "output": output,
        "metadata": job.metadata,
        "document": {
            "filename": job.filename,
            "kind": job.kind,
            "files": len(files),
            "pages": sum(f.total_pages for f in parsed),
        },
        "files": [
            {
                "file_name": f.file_name,
                "path": f.path,
                "kind": f.kind,
                "status": f.status,
                "pages": f.total_pages,
                "error": f.error.model_dump() if f.error else None,
                "warnings": f.warnings,
            }
            for f in files
        ],
    }
    if output in ("chunks", "both"):
        result["chunks"] = chunks
    if output in ("markdown", "both"):
        result["markdown"] = "\n".join(_page_markdown(f) for f in parsed)
    result["stats"] = {
        "files": len(files),
        "parsed": len(parsed),
        "chunks": len(chunks),
        "duration_ms": duration_ms,
    }
    result["warnings"] = warnings
    return result
