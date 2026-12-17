import sqlite3
import pytest
import providers

def test_fallback_on_quota_and_cache():
    conn = sqlite3.connect(":memory:")
    calls = []
    def recognizer(provider, model, key, image, mime):
        calls.append(provider)
        if provider == "gemini":
            raise RuntimeError("429 quota resource_exhausted")
        return "نص مستخرج"
    text, meta = providers.recognize_with_fallback(
        b"img", "image/png",
        primary={"provider": "gemini", "model": "", "api_key": "k1"},
        fallback={"provider": "openrouter", "model": "", "api_key": "k2"},
        conn=conn, recognizer=recognizer)
    assert text == "نص مستخرج" and meta["fallback_used"]
    # Second call hits cache for fallback provider, no new recognizer call
    # for it (primary still attempted first and fails).
    before = calls.count("openrouter")
    text2, meta2 = providers.recognize_with_fallback(
        b"img", "image/png",
        primary={"provider": "openrouter", "model": "", "api_key": "k2"},
        conn=conn, recognizer=recognizer)
    assert meta2["cached"] and calls.count("openrouter") == before
    rows = conn.execute("SELECT * FROM ocr_cache").fetchall()
    assert rows and "k1" not in str(rows) and "k2" not in str(rows)

def test_auth_error_plain_arabic_and_custom_model():
    assert providers.validate_provider("gemini", "my-custom-model-1")[1] == "my-custom-model-1"
    def recognizer(*a):
        raise RuntimeError("401 invalid api key SECRETKEY")
    with pytest.raises(providers.ProviderError) as exc:
        providers.recognize_with_fallback(
            b"x", "image/png",
            primary={"provider": "gemini", "model": "", "api_key": "SECRETKEY"},
            recognizer=recognizer)
    assert exc.value.kind == "auth"
    assert "SECRETKEY" not in str(exc.value)
