from doc_intel.tokens import estimate_tokens, get_token_counter


def test_latin_estimate():
    assert estimate_tokens("a" * 400) == 100


def test_arabic_token_estimate():
    assert estimate_tokens("ب" * 400) == 200


def test_mixed():
    assert estimate_tokens("a" * 200 + "ب" * 200) == 150


def test_empty():
    assert estimate_tokens("") == 0


def test_rounds_up():
    assert estimate_tokens("abc") == 1


def test_get_estimate_counter():
    assert get_token_counter("estimate") is estimate_tokens
