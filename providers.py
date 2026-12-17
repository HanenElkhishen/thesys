"""Unified AI provider management for OCR: models, errors, cache, fallback.

This module sits on top of :mod:`ocr` (which owns the actual provider HTTP
calls) and adds the cross-provider concerns the multi-source pipeline needs:

* ``PROVIDER_MODELS`` / ``validate_provider`` -- which models each provider
  may be called with. Only models the ``ocr`` layer can really invoke are
  listed, so a validated (provider, model) pair never silently runs a
  different model than the one recorded.
* ``classify_provider_error`` -- a plain-Arabic error taxonomy
  (auth / quota / rate_limit / connection / unsupported / unknown) so the UI
  can explain a failure without exposing raw provider payloads or API keys.
* A content-hash OCR cache (``ocr_cache`` table) keyed by
  sha256(image) + provider + model. It stores only the hash, the result
  text, provider/model and a timestamp -- never an API key, never the image.
* ``recognize_with_fallback`` -- cache-first recognition that falls back to
  a second provider on auth/quota/retryable failures.

Partial-success semantics are preserved: failures raise :class:`ProviderError`,
a subclass of ``ocr.ScanError``, so existing per-image ``except ScanError``
handling keeps working -- one failed image never aborts a whole scan.
"""
import base64
import hashlib
import logging
import re
import sqlite3
from datetime import datetime, timezone

import requests

from ocr import (
    GEMINI_MODEL,
    GEMINI_STRUCTURED_MODEL,
    MODEL_IMAGE_TYPES,
    NO_TEXT,
    OPENROUTER_MODEL,
    PROVIDERS,
    TRANSCRIPTION_PROMPT,
    IncompleteResponse,
    ScanError,
    StopScan,
    TemporaryProviderError,
    gemini_text,
    recognize,
)

logger = logging.getLogger(__name__)

__all__ = [
    "PROVIDERS",
    "PROVIDER_MODELS",
    "ProviderError",
    "validate_provider",
    "classify_provider_error",
    "content_digest",
    "ensure_cache_table",
    "cache_get",
    "cache_put",
    "recognize_with_fallback",
]

# Models each provider may be called with, derived from the ocr constants.
# Google Cloud Vision has no selectable model (ocr uses DOCUMENT_TEXT_DETECTION),
# so its list is empty and its normalized model is "".
PROVIDER_MODELS = {
    "gemini": list(dict.fromkeys((GEMINI_MODEL, GEMINI_STRUCTURED_MODEL))),
    "openrouter": [OPENROUTER_MODEL],
    "google_cloud_vision": [],
}

_KIND_MESSAGES_AR = {
    "auth": "المفتاح مرفوض أو مش صالح. اتأكد من مفتاح API وصلاحياته وحاول تاني.",
    "quota": "وصلت لحد الاستخدام أو الرصيد خلص عند المزوّد. جرّب بعد شوية أو استخدم مزوّد بديل.",
    "rate_limit": "المزوّد عليه ضغط مؤقت ووصلت لحد الطلبات. استنى شوية وحاول تاني.",
    "connection": "الاتصال بالمزوّد اتقطع أو تأخر في الرد. اتأكد من الإنترنت وحاول تاني.",
    "unsupported": "المزوّد أو الموديل أو صيغة الصورة مش مدعومة. اختار إعدادات تانية.",
    "unknown": "حصلت مشكلة غير متوقعة أثناء قراءة الصورة. حاول تاني أو استخدم مزوّد بديل.",
}

# Failure kinds for which trying the fallback provider can plausibly succeed.
_FALLBACK_KINDS = {"auth", "quota"}


class ProviderError(ScanError):
    """Provider failure with a plain-Arabic, user-safe message.

    ``str(error)`` is ``message_ar`` only -- it never contains an API key or
    a raw provider response. ``attempts`` records each tried provider as
    ``{"provider", "model", "kind", "message_ar"}`` (also key-free).
    """

    def __init__(self, message_ar, *, kind="unknown", retryable=False,
                 provider=None, model=None, attempts=None):
        super().__init__(message_ar)
        self.message_ar = message_ar
        self.kind = kind
        self.retryable = bool(retryable)
        self.provider = provider
        self.model = model
        self.attempts = list(attempts or [])


def validate_provider(provider, model=None):
    """Validate a (provider, model) pair; return it normalized.

    ``model=None``/``""`` selects the provider's default model (``""`` for
    Google Cloud Vision, which has no selectable model). Raises
    :class:`ProviderError` (kind ``unsupported``) for anything else, so a
    typo fails fast instead of mid-scan.
    """
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ProviderError(
            "مزوّد الذكاء الاصطناعي ده مش مدعوم. اختار مزوّد من القائمة.",
            kind="unsupported",
        )
    label = PROVIDERS[provider].label
    if model is None or (isinstance(model, str) and not model.strip()):
        return provider, PROVIDERS[provider].model or ""
    if not isinstance(model, str) or len(model.strip()) > 120:
        raise ProviderError(
            f"اسم الموديل غير صالح مع {label}.",
            kind="unsupported", provider=provider,
        )
    # Known models are listed in PROVIDER_MODELS; a custom model name is
    # allowed (providers add models faster than we release).
    return provider, model.strip()


# --------------------------------------------------------------------------
# Error taxonomy
# --------------------------------------------------------------------------

_PATTERNS = (
    # (kind, retryable, regex) -- checked in order; first match wins.
    ("auth", False, re.compile(
        r"\b(401|403)\b|unauthorized|forbidden|api[_ ]?key[_ ]?invalid|invalid[_ ]?api[_ ]?key"
        r"|authentication|permission denied|رفض المفتاح|صلاحيات المفتاح|المفتاح.*(مرفوض|مش صالح|غير صالح)")),
    ("quota", False, re.compile(
        r"\b402\b|quota|resource[_ ]?exhausted|billing|insufficient[_ ]?(quota|credit|balance)"
        r"|رصيد|فوترة|حد الاستخدام")),
    ("rate_limit", True, re.compile(
        r"\b429\b|rate[_ ]?limit|too many requests|ضغط مؤقت")),
    ("unsupported", False, re.compile(
        r"\b404\b|unsupported|not supported|invalid model|model.*not found"
        r"|مش مدعوم|مش متاح")),
    ("connection", True, re.compile(
        r"\b(408|500|502|503|504)\b|timeout|timed out|connection|network|dns"
        r"|service unavailable|temporarily unavailable"
        r"|اتصال|اتقطع|تأخر في الرد|عطلًا مؤقتًا|عطل مؤقت")),
)


def classify_provider_error(exc):
    """Classify a provider failure into the plain-Arabic taxonomy.

    Returns ``{"kind", "message_ar", "retryable"}`` where kind is one of
    ``auth|quota|rate_limit|connection|unsupported|unknown``.

    ``ocr`` exceptions already carry curated Arabic messages, so those are
    reused as ``message_ar``; any other exception gets a generic Arabic
    message for its kind -- raw exception text (which may embed a key or a
    provider payload) is never echoed.
    """
    if isinstance(exc, ProviderError):
        return {"kind": exc.kind, "message_ar": exc.message_ar, "retryable": exc.retryable}

    message = str(exc or "")
    lowered = message.lower()
    kind = retryable = None
    for candidate, candidate_retryable, pattern in _PATTERNS:
        if pattern.search(lowered):
            kind, retryable = candidate, candidate_retryable
            break

    if isinstance(exc, TemporaryProviderError):
        # ocr raises this only for transport failures, upstream 5xx, or a
        # 429 that carries a retry delay -- all worth retrying/falling back.
        retryable = True
        if kind is None:
            kind = "connection"
        elif kind == "quota":
            kind = "rate_limit"  # a 429 with a retry delay is throttling, not exhaustion
    elif isinstance(exc, StopScan) and kind == "rate_limit":
        # A 429 ocr could not schedule a retry for means the quota is spent.
        kind, retryable = "quota", False
    elif isinstance(exc, (requests.Timeout, requests.ConnectionError,
                          TimeoutError, ConnectionError)):
        kind, retryable = "connection", True

    if kind is None:
        kind = "unknown"
        # Truncated/invalid structured output can succeed on another attempt
        # or provider; other unknown failures are not assumed retryable.
        retryable = isinstance(exc, IncompleteResponse)

    if isinstance(exc, ScanError) and message.strip():
        message_ar = message.strip()
    else:
        message_ar = _KIND_MESSAGES_AR[kind]
    return {"kind": kind, "message_ar": message_ar, "retryable": bool(retryable)}


# --------------------------------------------------------------------------
# Content-hash OCR cache (sqlite). Stores hash + result text + provider/model
# + timestamp only -- never an API key, never the image bytes.
# --------------------------------------------------------------------------

def content_digest(image):
    """sha256 hex digest of the raw image bytes (the cache key material)."""
    return hashlib.sha256(image).hexdigest()


def _resolve_conn(conn):
    """Accept a sqlite3 connection or a Store-like object with ``.connection``."""
    if conn is None:
        return None
    if hasattr(conn, "execute"):
        return conn
    connection = getattr(conn, "connection", None)
    if connection is not None and hasattr(connection, "execute"):
        return connection
    raise TypeError("conn must be a sqlite3 connection or expose a .connection")


def ensure_cache_table(conn):
    """Create the ``ocr_cache`` table if it does not exist (idempotent)."""
    connection = _resolve_conn(conn)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS ocr_cache (
            digest      TEXT NOT NULL,
            provider    TEXT NOT NULL,
            model       TEXT NOT NULL DEFAULT '',
            result_text TEXT NOT NULL,
            created_at  TEXT NOT NULL,
            PRIMARY KEY (digest, provider, model)
        )
        """
    )
    connection.commit()


def cache_get(conn, digest, provider, model):
    """Return cached OCR text for (digest, provider, model), or ``None``.

    An empty string is a real cached result (blank/unreadable image) and is
    returned as ``""``, distinct from a miss.
    """
    connection = _resolve_conn(conn)
    ensure_cache_table(connection)
    row = connection.execute(
        "SELECT result_text FROM ocr_cache WHERE digest = ? AND provider = ? AND model = ?",
        (digest, provider, model or ""),
    ).fetchone()
    return None if row is None else row[0]


def cache_put(conn, digest, provider, model, text):
    """Store OCR ``text`` under (digest, provider, model). No key is accepted."""
    connection = _resolve_conn(conn)
    ensure_cache_table(connection)
    connection.execute(
        "INSERT OR REPLACE INTO ocr_cache (digest, provider, model, result_text, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (digest, provider, model or "", text,
         datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    connection.commit()


# --------------------------------------------------------------------------
# Recognition with cache + fallback
# --------------------------------------------------------------------------

def _default_recognizer(session):
    """Build the production recognizer on top of ``ocr.recognize``.

    ``ocr.recognize`` always uses each provider's default model, so a
    non-default Gemini model goes through ``ocr.gemini_text`` with the same
    transcription prompt/body ``ocr.recognize_gemini`` builds. Every other
    validated (provider, model) pair is the provider default by construction
    (see ``PROVIDER_MODELS``).
    """
    def recognize_image(provider, model, api_key, image, mime):
        if provider == "gemini" and model and model != GEMINI_MODEL:
            if mime not in MODEL_IMAGE_TYPES:
                raise ScanError(f"صيغة الصورة مش مدعومة مع {PROVIDERS[provider].label}.")
            text = gemini_text(session, api_key, model, {
                "contents": [{"parts": [
                    {"text": TRANSCRIPTION_PROMPT},
                    {"inlineData": {"mimeType": mime,
                                    "data": base64.b64encode(image).decode("ascii")}},
                ]}],
                "generationConfig": {"maxOutputTokens": 8192},
            })
            return "" if text == NO_TEXT else text
        return recognize(session, provider, api_key, image, mime)

    return recognize_image


def recognize_with_fallback(image, mime, *, primary, fallback=None,
                            session=None, conn=None, recognizer=None):
    """Recognize ``image`` (bytes) with cache lookup and provider fallback.

    ``primary``/``fallback`` are dicts ``{"provider", "model", "api_key"}``
    (``model`` may be omitted for the provider default). The cache (when
    ``conn`` is given: a sqlite3 connection or Store-like object) is checked
    by sha256(image) + provider + model before any provider call, and a
    successful result is stored under the provider/model that produced it.

    On an auth/quota/retryable failure of the primary, the fallback provider
    is tried (its own cache entry first). Returns
    ``(text, {"provider", "model", "cached", "fallback_used"})``.

    If every attempt fails -- or the primary fails in a way a fallback
    cannot fix (unsupported/unknown) -- raises :class:`ProviderError` with a
    plain-Arabic message; as a ``ScanError`` subclass it preserves the
    existing per-image partial-success handling.

    ``recognizer(provider, model, api_key, image, mime) -> text`` is
    injectable for tests; by default ``ocr.recognize`` is used with
    ``session`` (a throwaway ``requests.Session`` is created if omitted).
    Cache read/write failures never lose an OCR result: they are logged and
    treated as a miss / skipped store.
    """
    if not isinstance(primary, dict):
        raise ProviderError(_KIND_MESSAGES_AR["unsupported"], kind="unsupported")
    candidates = [(primary, False)]
    if fallback is not None:
        candidates.append((fallback, True))

    digest = content_digest(image)
    own_session = None
    if recognizer is None and session is None:
        own_session = session = requests.Session()
    run = recognizer or _default_recognizer(session)

    attempts = []
    try:
        for index, (config, is_fallback) in enumerate(candidates):
            try:
                provider, model = validate_provider(
                    config.get("provider") if isinstance(config, dict) else None,
                    config.get("model") if isinstance(config, dict) else None,
                )
            except ProviderError as error:
                # A misconfigured primary fails fast; a misconfigured
                # fallback is just another failed attempt.
                if not attempts:
                    raise
                attempts.append({"provider": None, "model": None,
                                 "kind": error.kind, "message_ar": error.message_ar})
                break

            if conn is not None:
                try:
                    cached_text = cache_get(conn, digest, provider, model)
                except sqlite3.Error:
                    logger.warning("OCR cache read failed provider=%s model=%s", provider, model)
                    cached_text = None
                if cached_text is not None:
                    return cached_text, {"provider": provider, "model": model,
                                         "cached": True, "fallback_used": is_fallback}

            api_key = config.get("api_key")
            try:
                if not isinstance(api_key, str) or not api_key.strip():
                    raise ProviderError(
                        f"مفيش مفتاح API لـ {PROVIDERS[provider].label}. اكتب المفتاح وحاول تاني.",
                        kind="auth", provider=provider, model=model,
                    )
                text = run(provider, model, api_key, image, mime)
                if not isinstance(text, str):
                    raise ScanError(f"{PROVIDERS[provider].label} رجّع استجابة غير متوقعة.")
            except Exception as error:  # classified below; never echoed raw
                info = classify_provider_error(error)
                attempts.append({"provider": provider, "model": model, **info})
                has_fallback = index + 1 < len(candidates)
                if has_fallback and (info["retryable"] or info["kind"] in _FALLBACK_KINDS):
                    logger.warning(
                        "OCR provider failed, trying fallback provider=%s model=%s kind=%s",
                        provider, model, info["kind"])
                    continue
                raise ProviderError(
                    info["message_ar"], kind=info["kind"], retryable=info["retryable"],
                    provider=provider, model=model, attempts=attempts,
                ) from None

            if conn is not None:
                try:
                    cache_put(conn, digest, provider, model, text)
                except sqlite3.Error:
                    logger.warning("OCR cache write failed provider=%s model=%s", provider, model)
            return text, {"provider": provider, "model": model,
                          "cached": False, "fallback_used": is_fallback}
    finally:
        if own_session is not None:
            own_session.close()

    # Every candidate failed (fallback path): report both, plainly, key-free.
    last = attempts[-1]
    if len(attempts) > 1:
        message_ar = (
            f"المزوّد الأساسي مقدرش يقرأ الصورة: {attempts[0]['message_ar']} "
            f"والمزوّد البديل كمان مقدرش: {last['message_ar']}"
        )
    else:
        message_ar = last["message_ar"]
    raise ProviderError(
        message_ar, kind=last["kind"],
        retryable=any(attempt["retryable"] for attempt in attempts),
        provider=last["provider"], model=last["model"], attempts=attempts,
    )
