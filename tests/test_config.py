import pytest

from doc_intel.config import load_settings


def test_defaults():
    s = load_settings({})
    assert s.max_file_mb == 50
    assert s.max_pages == 500
    assert s.max_chunk_tokens == 800
    assert s.min_chunk_tokens == 50
    assert s.parse_timeout_s == 300
    assert s.stuck_after_min == 20
    assert s.retention_days == 7
    assert s.worker_cpu == 8
    assert s.tokenizer == "estimate"
    assert s.webhook_host_allowlist == frozenset()
    assert s.api_keys == frozenset()


def test_overrides_and_lists():
    s = load_settings(
        {"API_KEYS": "a, b", "MAX_PAGES": "10", "WEBHOOK_HOST_ALLOWLIST": "x.com,,y.com"}
    )
    assert s.api_keys == frozenset({"a", "b"})
    assert s.max_pages == 10
    assert s.webhook_host_allowlist == frozenset({"x.com", "y.com"})


def test_bad_int_raises():
    with pytest.raises(ValueError, match="MAX_PAGES"):
        load_settings({"MAX_PAGES": "ten"})


def test_empty_values_mean_default():
    """CI passes unset GitHub variables as empty strings; they must not override defaults."""
    env = {name: "" for name in ("TOKENIZER", "PUBLIC_BASE_URL", "MAX_PAGES", "API_KEYS")}
    s = load_settings(env)
    assert s.tokenizer == "estimate"
    assert s.public_base_url == ""
    assert s.max_pages == 500
    assert s.api_keys == frozenset()


def test_dossier_defaults():
    s = load_settings({})
    assert s.max_zip_files == 200
    assert s.max_unzipped_mb == 500
    assert s.zip_max_depth == 3
    assert s.zip_max_ratio == 200
    assert s.max_dossier_pages == 3000
    assert s.dossier_timeout_s == 900
    assert s.dossier_parallel_files == 4
