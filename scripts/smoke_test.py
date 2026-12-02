"""End-to-end check of a deployed doc-intel service.

Uploads a PDF, waits for the job, checks the result has a table chunk and that the
webhook was delivered (to the service's own /healthz), then uploads a ZIP dossier and
checks its multi-file result, then posts the ZIP to /v1/parse and checks the parse-1
result. All jobs are deleted afterwards.

Run:  DOC_INTEL_API_KEY=... python scripts/smoke_test.py [--base-url URL] [--pdf PATH]
Without --base-url the URL is looked up from the deployed Modal app (needs a Modal token).
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
DEFAULT_PDF = FIXTURES / "born_digital.pdf"
DEFAULT_ZIP = FIXTURES / "dossier.zip"


class SmokeFailure(RuntimeError):
    pass


def _check(response: httpx.Response, expected: int, what: str) -> dict:
    if response.status_code != expected:
        raise SmokeFailure(f"{what}: HTTP {response.status_code} {response.text[:300]}")
    return response.json() if response.content else {}


def smoke(
    client: httpx.Client,
    base_url: str,
    api_key: str,
    pdf: bytes,
    *,
    zip_bytes: bytes | None = None,
    timeout_s: float = 300,
    webhook_wait_s: float = 120,
    poll_s: float = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    auth = {"Authorization": f"Bearer {api_key}"}
    _check(client.get(f"{base_url}/healthz"), 200, "healthz")
    created = _check(
        client.post(
            f"{base_url}/v1/jobs",
            files={"file": ("smoke-test.pdf", pdf, "application/pdf")},
            data={
                "webhook_url": f"{base_url}/healthz",
                "metadata": json.dumps({"smoke_test": True}),
            },
            headers=auth,
        ),
        202,
        "create job",
    )
    job_id = created["job_id"]
    started = time.monotonic()
    try:
        waited = 0.0
        while True:
            job = _check(client.get(f"{base_url}/v1/jobs/{job_id}", headers=auth), 200, "get job")
            if job["status"] in ("succeeded", "failed"):
                break
            if waited >= timeout_s:
                raise SmokeFailure(f"job {job_id} still {job['status']} after {timeout_s}s")
            sleep(poll_s)
            waited += poll_s
        if job["status"] != "succeeded":
            raise SmokeFailure(f"job {job_id} failed: {job.get('error')}")
        elapsed = round(time.monotonic() - started, 1)
        result = _check(
            client.get(f"{base_url}/v1/jobs/{job_id}/result", headers=auth), 200, "get result"
        )
        tables = [c for c in result["chunks"] if c["type"] == "table"]
        if not tables:
            raise SmokeFailure(f"no table chunk in result: {json.dumps(result)[:500]}")
        waited = 0.0
        while job["webhook"]["status"] == "pending" and waited < webhook_wait_s:
            sleep(poll_s)
            waited += poll_s
            job = _check(client.get(f"{base_url}/v1/jobs/{job_id}", headers=auth), 200, "get job")
        if job["webhook"]["status"] != "delivered":
            raise SmokeFailure(f"webhook not delivered: {job['webhook']}")
        summary = {
            "job_id": job_id,
            "status": job["status"],
            "seconds_to_result": elapsed,
            "total_pages": job["total_pages"],
            "chunks": len(result["chunks"]),
            "table_chunks": len(tables),
            "webhook": job["webhook"]["status"],
        }
    finally:
        client.delete(f"{base_url}/v1/jobs/{job_id}", headers=auth)
    if zip_bytes is not None:
        summary["dossier"] = _smoke_dossier(
            client, base_url, auth, zip_bytes, timeout_s=timeout_s, poll_s=poll_s, sleep=sleep
        )
        summary["parse"] = _smoke_parse(
            client, base_url, auth, zip_bytes, timeout_s=timeout_s, poll_s=poll_s, sleep=sleep
        )
    return summary


def _smoke_parse(client, base_url, auth, zip_bytes, *, timeout_s, poll_s, sleep) -> dict:
    """POST a ZIP to /v1/parse (output=both) and check the parse-1 result."""
    response = client.post(
        f"{base_url}/v1/parse",
        files={"file": ("dossier.zip", zip_bytes, "application/zip")},
        data={"output": "both", "wait": "110"},
        headers=auth,
    )
    polled = False
    job_id = None
    try:
        if response.status_code == 202:
            job_id = response.json()["job_id"]
            polled = True
            waited = 0.0
            while response.status_code == 202:
                if waited >= timeout_s:
                    raise SmokeFailure(f"parse {job_id} still running after {timeout_s}s")
                sleep(poll_s)
                waited += poll_s
                response = client.get(f"{base_url}/v1/parse/{job_id}", headers=auth)
        result = _check(response, 200, "parse")
        job_id = result.get("job_id", job_id)
        chunks = result.get("chunks") or []
        markdown = result.get("markdown") or ""
        if result.get("schema") != "parse-1" or not chunks or "<!-- page " not in markdown:
            raise SmokeFailure(
                f"parse result incomplete: schema={result.get('schema')} chunks={len(chunks)} "
                f"markdown has page markers={'<!-- page ' in markdown}"
            )
        return {"job_id": job_id, "chunks": len(chunks), "polled": polled}
    finally:
        if job_id:
            client.delete(f"{base_url}/v1/jobs/{job_id}", headers=auth)


def _smoke_dossier(client, base_url, auth, zip_bytes, *, timeout_s, poll_s, sleep) -> dict:
    """Upload a ZIP dossier and check the multi-file result (schema 2)."""
    created = _check(
        client.post(
            f"{base_url}/v1/jobs",
            files={"file": ("smoke-dossier.zip", zip_bytes, "application/zip")},
            data={"webhook_url": f"{base_url}/healthz"},
            headers=auth,
        ),
        202,
        "create dossier job",
    )
    job_id = created["job_id"]
    try:
        waited = 0.0
        while True:
            job = _check(client.get(f"{base_url}/v1/jobs/{job_id}", headers=auth), 200, "get job")
            if job["status"] in ("succeeded", "failed"):
                break
            if waited >= timeout_s:
                raise SmokeFailure(f"dossier {job_id} still {job['status']} after {timeout_s}s")
            sleep(poll_s)
            waited += poll_s
        if job["status"] != "succeeded":
            raise SmokeFailure(f"dossier {job_id} failed: {job.get('error')}")
        result = _check(
            client.get(f"{base_url}/v1/jobs/{job_id}/result", headers=auth), 200, "get result"
        )
        parsed = [f for f in result.get("files", []) if f["status"] == "parsed"]
        tables = [c for c in result["chunks"] if c["type"] == "table"]
        if result.get("schema") != "2" or len(parsed) < 5 or not tables:
            raise SmokeFailure(
                f"dossier result incomplete: schema={result.get('schema')} "
                f"parsed={len(parsed)} tables={len(tables)}"
            )
        return {"status": job["status"], "parsed_files": len(parsed), "table_chunks": len(tables)}
    finally:
        client.delete(f"{base_url}/v1/jobs/{job_id}", headers=auth)


def _modal_web_url() -> str:
    import modal

    url = modal.Function.from_name("doc-intel", "web").get_web_url()
    if not url:
        raise SmokeFailure("could not find the deployed doc-intel web URL")
    return url.rstrip("/")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url")
    ap.add_argument("--pdf", type=Path, default=DEFAULT_PDF)
    ap.add_argument("--zip", type=Path, default=DEFAULT_ZIP)
    args = ap.parse_args()
    key = os.environ.get("DOC_INTEL_API_KEY", "")
    if not key:
        print("DOC_INTEL_API_KEY is not set", file=sys.stderr)
        return 2
    base = (args.base_url or _modal_web_url()).rstrip("/")
    print(f"smoke test against {base}")
    with httpx.Client(timeout=130) as client:
        try:
            summary = smoke(
                client, base, key, args.pdf.read_bytes(), zip_bytes=args.zip.read_bytes()
            )
        except SmokeFailure as exc:
            print(f"SMOKE TEST FAILED: {exc}", file=sys.stderr)
            return 1
    print("SMOKE TEST PASSED " + json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
