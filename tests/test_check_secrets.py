import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_secrets.py"
spec = importlib.util.spec_from_file_location("check_secrets", SCRIPT)
check_secrets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_secrets)
diagnose = check_secrets.diagnose


def test_good_values_have_no_problems():
    assert diagnose("MODAL_TOKEN_ID", "ak-" + "a" * 20, "ak-") == []
    assert diagnose("MODAL_TOKEN_SECRET", "as-" + "b" * 20, "as-") == []


def test_surrounding_whitespace_is_cleaned_not_reported():
    assert check_secrets.clean("  ak-abc123\n") == "ak-abc123"
    assert diagnose("MODAL_TOKEN_ID", "ak-abc123def456\n", "ak-") == []


def test_swapped_id_and_secret():
    problems = diagnose("MODAL_TOKEN_ID", "as-" + "x" * 20, "ak-")
    assert any("swapped" in p for p in problems)


def test_pasted_whole_command():
    value = "modal token set --token-id ak-123 --token-secret as-456"
    problems = diagnose("MODAL_TOKEN_ID", value, "ak-")
    assert any("whole command" in p for p in problems)


def test_quotes_and_inner_whitespace_and_prefix():
    problems = diagnose("MODAL_TOKEN_ID", '"ak-12 34"', "ak-")
    assert any("quote" in p for p in problems)
    assert any("space" in p for p in problems)


def test_report_never_contains_more_than_the_prefix():
    secret = "zz-SUPERSECRETVALUE123"
    for p in diagnose("MODAL_TOKEN_ID", secret, "ak-"):
        assert "SUPERSECRET" not in p


def test_empty_value():
    assert any("empty" in p for p in diagnose("MODAL_TOKEN_ID", "   ", "ak-"))


def test_proxy_auth_tokens_are_named():
    problems = diagnose("MODAL_TOKEN_ID", "wk-" + "x" * 22, "ak-")
    assert any("Proxy Auth Token" in p and "API Tokens" in p for p in problems)
