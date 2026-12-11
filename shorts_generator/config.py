import os
import re
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()

MUAPI_API_KEY = os.getenv("MUAPI_API_KEY", "").strip()


def _muapi_base_url() -> str:
    value = os.getenv("MUAPI_BASE_URL", "https://api.muapi.ai/api/v1").strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        # Accessing .port also validates malformed port numbers.
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError("MUAPI_BASE_URL must be a valid HTTPS URL.") from exc

    if (
        parsed.scheme.lower() != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or port not in (None, 443)
    ):
        raise RuntimeError(
            "MUAPI_BASE_URL must be an HTTPS URL without credentials, query, fragment, "
            "or a non-standard port."
        )

    if host.lower() != "api.muapi.ai":
        raise RuntimeError(
            f"MUAPI_BASE_URL host {host!r} is not allowed. Requests include MUAPI_API_KEY; "
            "the host must be api.muapi.ai."
        )
    return value


MUAPI_BASE_URL = _muapi_base_url()

POLL_INTERVAL_SECONDS = float(os.getenv("MUAPI_POLL_INTERVAL", "5"))
POLL_TIMEOUT_SECONDS = float(os.getenv("MUAPI_POLL_TIMEOUT", "600"))

# Local-mode (--mode local) settings — only consulted when running offline.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openai").strip().lower()
LOCAL_WHISPER_MODEL = os.getenv("LOCAL_WHISPER_MODEL", "base")
LOCAL_WHISPER_DEVICE = os.getenv("LOCAL_WHISPER_DEVICE", "auto")  # auto / cpu / cuda
LOCAL_OUTPUT_DIR = os.path.abspath(
    os.path.expanduser(os.getenv("LOCAL_OUTPUT_DIR", "output").strip() or "output")
)

# Google Sign-In (OAuth 2.0 Web Client ID for Gmail login on dspaceklip)
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
ADMIN_EMAILS = {
    e.strip().lower()
    for e in os.getenv("ADMIN_EMAILS", "admin@dspaceklip.id").split(",")
    if e.strip()
}

# Midtrans QRIS / Snap Automatic Payment settings
MIDTRANS_SERVER_KEY = os.getenv("MIDTRANS_SERVER_KEY", "").strip()
MIDTRANS_CLIENT_KEY = os.getenv("MIDTRANS_CLIENT_KEY", "").strip()
MIDTRANS_IS_PRODUCTION = os.getenv("MIDTRANS_IS_PRODUCTION", "false").strip().lower() == "true"
MIDTRANS_CHECKOUT_MODE = os.getenv("MIDTRANS_CHECKOUT_MODE", "snap").strip().lower()  # snap (default) or qris_core
try:
    QRIS_EXPIRY_MINUTES = max(5, min(60, int(os.getenv("QRIS_EXPIRY_MINUTES", "15") or "15")))
except ValueError:
    QRIS_EXPIRY_MINUTES = 15

# VAD (Voice Activity Detection) settings for faster-whisper
# Default threshold is 0.5; lower = more sensitive, higher = less sensitive
# Default min_speech_duration_ms is 250ms; increase to avoid tiny false positives
# Default min_silence_duration_ms is 2000ms; increase to avoid splitting mid-sentence
# DISABLED by default because VAD is too aggressive on mixed speech/music content
LOCAL_WHISPER_VAD_FILTER = os.getenv("LOCAL_WHISPER_VAD_FILTER", "false").strip().lower() == "true"
_vad_params_env = os.getenv("LOCAL_WHISPER_VAD_PARAMETERS", "")
if _vad_params_env:
    import json
    LOCAL_WHISPER_VAD_PARAMETERS = json.loads(_vad_params_env)
else:
    # Match faster-whisper defaults when VAD is enabled
    LOCAL_WHISPER_VAD_PARAMETERS = {
        "threshold": 0.5,
        "min_speech_duration_ms": 250,
        "max_speech_duration_s": float("inf"),
        "min_silence_duration_ms": 2000,
        "speech_pad_ms": 400,
    }


_PLACEHOLDER_KEY = re.compile(
    r"^(?:your_[a-z0-9_-]*key_here|xxx+|x{4,}|changeme|change[-_ ]?me|"
    r"replace[-_ ]?me|placeholder|<[^>]+>)$",
    re.IGNORECASE,
)


def _require_key(
    value: str,
    name: str,
    setup_hint: str,
    expected_prefix: str | tuple[str, ...] = "",
) -> str:
    if not value:
        raise RuntimeError(f"{name} is not set. {setup_hint}")
    if _PLACEHOLDER_KEY.fullmatch(value.strip()):
        raise RuntimeError(
            f"{name} still contains a placeholder value. Replace it with a real key. {setup_hint}"
        )
    if len(value) < 16:
        raise RuntimeError(f"{name} looks too short to be a valid API key. {setup_hint}")
    if expected_prefix and not value.startswith(expected_prefix):
        prefixes = (
            " or ".join(repr(p) for p in expected_prefix)
            if isinstance(expected_prefix, tuple)
            else repr(expected_prefix)
        )
        raise RuntimeError(
            f"{name} must start with {prefixes}. Check that you supplied the right key. {setup_hint}"
        )
    return value


def require_api_key() -> str:
    return _require_key(
        MUAPI_API_KEY,
        "MUAPI_API_KEY",
        "Add it to your .env file or export it as an environment variable.",
    )


def require_openai_key() -> str:
    return _require_key(
        OPENAI_API_KEY,
        "OPENAI_API_KEY",
        "Local mode needs an OpenAI key for highlight ranking. Add it to your .env or export it, "
        "or switch back to --mode api.",
        expected_prefix="sk-",
    )


def _has_valid_key(value: str, expected_prefix: str | tuple[str, ...] = "") -> bool:
    v = (value or "").strip()
    if not v or _PLACEHOLDER_KEY.fullmatch(v) or len(v) < 16:
        return False
    if expected_prefix and not v.startswith(expected_prefix):
        return False
    return True


DEFAULT_MODE = os.getenv("DEFAULT_MODE", "").strip().lower()


def default_mode() -> str:
    """Return DEFAULT_MODE if set; otherwise prefer 'local' when a local LLM key is ready."""
    if DEFAULT_MODE in ("api", "local"):
        return DEFAULT_MODE
    provider = (LLM_PROVIDER or "openai").strip().lower()
    if provider == "gemini" and _has_valid_key(GEMINI_API_KEY, ("AIza", "AQ.")):
        return "local"
    if provider == "openai" and _has_valid_key(OPENAI_API_KEY, "sk-"):
        return "local"
    if _has_valid_key(MUAPI_API_KEY):
        return "api"
    return "local"


def require_gemini_key() -> str:
    return _require_key(
        GEMINI_API_KEY,
        "GEMINI_API_KEY",
        "Local mode needs a Gemini key when LLM_PROVIDER=gemini. Add it to your .env or export it, "
        "or switch LLM_PROVIDER back to openai.",
        expected_prefix=("AIza", "AQ."),
    )


def midtrans_configured() -> bool:
    """Return True when MIDTRANS_SERVER_KEY contains a real Midtrans Server Key."""
    return _has_valid_key(MIDTRANS_SERVER_KEY)
