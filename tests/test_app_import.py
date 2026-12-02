import modal


def test_app_defines_functions():
    from doc_intel import app as m

    assert m.app.name == "doc-intel"
    for name in ("web", "send_webhook", "janitor"):
        assert isinstance(getattr(m, name), modal.Function), name
    assert not hasattr(m, "sweeper")  # no short schedule: idle starts no containers
    assert isinstance(m.Worker, modal.Cls)


def test_config_secret_carries_only_non_secret_settings(monkeypatch):
    from doc_intel import app as m

    env = {"MAX_PAGES": "10", "API_KEYS": "nope", "WEBHOOK_SECRET": "nope", "OTHER": "x"}
    assert m.config_env(env) == {"MAX_PAGES": "10"}
