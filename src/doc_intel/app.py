"""Modal app: web API, CPU worker, webhook sender, daily housekeeping.

Nothing runs on a short schedule: with no requests, no container starts (only the
daily janitor). Stuck jobs are failed on poll, after uploads, and by the janitor.

Deploy:  modal deploy -m doc_intel.app
Secrets: modal secret create doc-intel-secrets API_KEYS=... WEBHOOK_SECRET=...
Non-secret settings (MAX_PAGES, WORKER_CPU, ...) are read from the deploying
shell's environment and shipped to the containers as an inline secret.
"""

import logging
import os
from collections.abc import Mapping

import modal

from doc_intel.config import Settings, load_settings

APP_NAME = "doc-intel"
DATA_ROOT = "/data"
SECRET_KEYS = {"API_KEYS", "WEBHOOK_SECRET"}
CONFIG_KEYS = {f.upper() for f in Settings.__dataclass_fields__} - SECRET_KEYS


def config_env(env: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k in CONFIG_KEYS}


settings = load_settings()  # deploy-time values decide container sizes

image = (
    modal.Image.debian_slim(python_version="3.12")
    # LibreOffice converts Office files (.doc/.docx/.odt/.ppt/.pptx/.odp/...) to PDF for
    # liteparse; DejaVu covers Latin + Arabic.
    .apt_install(
        "libreoffice-writer-nogui",
        "libreoffice-impress-nogui",
        "libreoffice-calc-nogui",
        "fonts-dejavu-core",
    )
    .uv_pip_install(
        "liteparse==2.21.4",
        "fastapi==0.165.0",
        "python-multipart",
        "httpx",
        "python-ulid",
        "pydantic>=2",
        "openpyxl",
        "xlrd",
        "markdownify",
        "beautifulsoup4",
        "charset-normalizer",
        "extract-msg",
        "Pillow",
    )
    .run_commands(
        "python -c \"from liteparse import models; print(models.pull('ocria-nano', quiet=True))\""
    )
    .add_local_python_source("doc_intel")
)

app = modal.App(APP_NAME)
volume = modal.Volume.from_name("doc-intel-data", create_if_missing=True)
jobs = modal.Dict.from_name("doc-intel-jobs", create_if_missing=True)
secrets = [
    modal.Secret.from_name("doc-intel-secrets"),
    modal.Secret.from_dict(config_env(os.environ)),
]
common = dict(image=image, secrets=secrets, volumes={DATA_ROOT: volume})


def _store():
    from doc_intel.store import ModalStore

    return ModalStore(jobs=jobs, volume=volume, root=DATA_ROOT)


def _logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", force=True)


def _base_url(s: Settings) -> str:
    return s.public_base_url or (web.get_web_url() or "").rstrip("/")


# Idle windows are short on purpose: an idle container stops within seconds, not Modal's 60 s.
@app.function(**common, cpu=1.0, memory=2048, timeout=150, scaledown_window=20)
@modal.concurrent(max_inputs=20)
@modal.asgi_app()
def web():
    from doc_intel.api import create_app

    _logging()
    return create_app(
        store=_store(),
        settings=load_settings(),
        spawn_job=lambda job_id: Worker().run.spawn(job_id),
        notify=lambda job_id: send_webhook.spawn(job_id),
    )


@app.cls(
    **common,
    cpu=float(settings.worker_cpu),
    memory=settings.worker_memory_mb,
    timeout=max(600, settings.dossier_timeout_s + 120),
    retries=1,
    min_containers=settings.min_containers,
    max_containers=settings.max_containers,
    scaledown_window=15,
)
class Worker:
    @modal.enter()
    def setup(self) -> None:
        from doc_intel.worker import build_parser

        _logging()
        self.settings = load_settings()
        self.store = _store()
        self.parser = build_parser(self.settings)
        self.parser.warm_up()

    @modal.method()
    def run(self, job_id: str) -> None:
        from doc_intel.worker import process_job

        process_job(
            job_id,
            store=self.store,
            parser=self.parser,
            settings=self.settings,
            notify=lambda jid: send_webhook.spawn(jid),
        )


# 3 attempts of at most 10 s plus 70 s of waits: 300 s is the ceiling, never an hour.
@app.function(image=image, secrets=secrets, cpu=0.25, memory=256, timeout=300, scaledown_window=2)
def send_webhook(job_id: str) -> None:
    from doc_intel.webhooks import deliver, make_client

    _logging()
    s = load_settings()
    with make_client() as client:
        deliver(job_id, _store(), s.webhook_secret, _base_url(s), client=client)


@app.function(
    **common, cpu=0.25, schedule=modal.Cron("17 3 * * *"), timeout=900, scaledown_window=2
)
def janitor() -> None:
    from doc_intel.maintenance import purge_expired, purge_orphan_files, sweep_stuck
    from doc_intel.models import utcnow

    _logging()
    store, s, now = _store(), load_settings(), utcnow()
    sweep_stuck(store, s, lambda jid: send_webhook.spawn(jid), now)  # backstop for idle days
    purge_expired(store, s, now)
    purge_orphan_files(store, s, now)
