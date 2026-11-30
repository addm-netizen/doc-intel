"""Service settings, read from environment variables with the spec's defaults."""

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    max_file_mb: int = 50
    max_pages: int = 500
    parse_timeout_s: int = 300
    stuck_after_min: int = 20
    retention_days: int = 7
    min_chunk_tokens: int = 50
    max_chunk_tokens: int = 800
    worker_cpu: int = 8
    worker_memory_mb: int = 8192
    min_containers: int = 0
    max_containers: int = 10
    webhook_host_allowlist: frozenset[str] = frozenset()
    public_base_url: str = ""
    tokenizer: str = "estimate"
    api_keys: frozenset[str] = frozenset()
    webhook_secret: str = ""
    max_zip_files: int = 200
    max_unzipped_mb: int = 500
    zip_max_depth: int = 3
    zip_max_ratio: int = 200
    max_dossier_pages: int = 3000
    dossier_timeout_s: int = 900
    dossier_parallel_files: int = 4


_INTS = (
    "max_file_mb",
    "max_pages",
    "parse_timeout_s",
    "stuck_after_min",
    "retention_days",
    "min_chunk_tokens",
    "max_chunk_tokens",
    "worker_cpu",
    "worker_memory_mb",
    "min_containers",
    "max_containers",
    "max_zip_files",
    "max_unzipped_mb",
    "zip_max_depth",
    "zip_max_ratio",
    "max_dossier_pages",
    "dossier_timeout_s",
    "dossier_parallel_files",
)
_SETS = ("webhook_host_allowlist", "api_keys")
_STRS = ("public_base_url", "tokenizer", "webhook_secret")


def _split(value: str) -> frozenset[str]:
    return frozenset(part.strip() for part in value.split(",") if part.strip())


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    kwargs: dict = {}
    for name in _INTS:
        raw = env.get(name.upper())
        if raw is None or raw == "":
            continue
        try:
            kwargs[name] = int(raw)
        except ValueError:
            raise ValueError(f"{name.upper()} must be an integer, got {raw!r}") from None
    # Empty values mean "use the default": CI passes unset variables as "".
    for name in _SETS:
        if raw := env.get(name.upper()):
            kwargs[name] = _split(raw)
    for name in _STRS:
        if raw := env.get(name.upper()):
            kwargs[name] = raw.rstrip("/") if name == "public_base_url" else raw
    return Settings(**kwargs)
