"""dspaceklip Web Application Server (Landing Page + Auth + Studio + Admin Panel).

Launch with:
    venv/bin/python web_app.py
Then open http://127.0.0.1:8000 in your browser.
"""
import io
import json
import os
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# macOS Homebrew Python 3.10 may fail to load pyexpat against /usr/lib/libexpat.1.dylib.
if __name__ == "__main__" and sys.platform == "darwin" and not os.environ.get("_SHORTS_EXPAT_REEXEC"):
    try:
        import pyexpat  # noqa: F401
    except ImportError:
        for _expat_dir in ("/opt/homebrew/opt/expat/lib", "/usr/local/opt/expat/lib"):
            if os.path.isdir(_expat_dir):
                _env = dict(os.environ)
                _prev = _env.get("DYLD_LIBRARY_PATH", "")
                _env["DYLD_LIBRARY_PATH"] = f"{_expat_dir}:{_prev}" if _prev else _expat_dir
                _env["_SHORTS_EXPAT_REEXEC"] = "1"
                os.execvpe(sys.executable, [sys.executable, *sys.argv], _env)

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from shorts_generator import generate_shorts
from shorts_generator.config import (
    ADMIN_EMAILS,
    GEMINI_MODEL,
    GOOGLE_CLIENT_ID,
    LLM_PROVIDER,
    LOCAL_OUTPUT_DIR,
    MIDTRANS_IS_PRODUCTION,
    QRIS_EXPIRY_MINUTES,
    midtrans_configured,
)
from shorts_generator.db import (
    CREDIT_COST_720P,
    CREDIT_COST_1080P,
    CREDIT_PACKAGES,
    INVOICE_TAX_RATE,
    SESSION_TTL_SECONDS,
    admin_adjust_credits,
    admin_list_qris_orders,
    admin_list_topups,
    admin_list_users,
    admin_review_topup,
    authenticate_user,
    charge_for_clip_job,
    clip_credit_cost,
    create_qris_order,
    create_session,
    create_topup_request,
    create_user,
    delete_session,
    get_package_by_id,
    get_qris_order,
    get_user_by_id,
    get_user_by_session,
    increment_user_clips,
    init_db,
    list_packages_with_tax,
    list_user_qris_orders,
    list_user_topups,
    list_user_transactions,
    normalize_email,
    refund_clip_job,
    settle_qris_order,
    update_qris_order_status,
    upsert_google_user,
)
from shorts_generator.highlights import fallback_hashtags, generate_hashtags_ai, normalize_hashtags
from shorts_generator.local.clipper import crop_clip_local
from shorts_generator.local.downloader import _existing_download, _extract_youtube_video_id, download_youtube_local
from shorts_generator.local.llm import call_local_llm
from shorts_generator.local.transcriber import _transcript_cache_path, transcribe_local
from shorts_generator.payments import (
    build_qr_data_url,
    create_qris_charge,
    fetch_midtrans_status,
    get_midtrans_client_key,
    get_qris_mode,
    map_midtrans_status,
    midtrans_snap_js_url,
    verify_midtrans_signature,
)
from shorts_generator.url_validation import validate_youtube_url

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
OUTPUT_DIR = Path(LOCAL_OUTPUT_DIR).resolve()
JOBS_DIR = OUTPUT_DIR / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
SESSION_COOKIE = "dspaceklip_session"
MAX_CLIP_EDITS = 3
EDIT_WINDOW_SECONDS = 3 * 3600  # 3 hours permanent lock after creation

init_db()

app = FastAPI(title="dspaceklip", version="3.0.0")


@app.middleware("http")
async def _no_stale_static_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") or path in ("/", "/login", "/studio"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

_jobs_lock = threading.Lock()
_edit_lock = threading.Lock()
_jobs: Dict[str, Dict[str, Any]] = {}


# ---------- Auth Helpers ----------
def _current_user(request: Request) -> Optional[Dict[str, Any]]:
    token = request.cookies.get(SESSION_COOKIE)
    return get_user_by_session(token)


def _require_user(request: Request) -> Dict[str, Any]:
    user = _current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Silakan masuk terlebih dahulu.")
    return user


def _require_admin(request: Request) -> Dict[str, Any]:
    user = _require_user(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengakses menu ini.")
    return user


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
    )


# ---------- Media / Path Helpers ----------
def _format_duration(seconds: Optional[float]) -> str:
    if not seconds or seconds <= 0:
        return "--:--"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _rel_media_url(path_str: Optional[str]) -> Optional[str]:
    if not path_str:
        return None
    try:
        p = Path(path_str).resolve()
        rel = p.relative_to(OUTPUT_DIR)
        return "/media/" + rel.as_posix()
    except ValueError:
        return None


def _safe_output_path(path_str: Optional[str]) -> Optional[Path]:
    if not path_str:
        return None
    try:
        p = Path(path_str).resolve()
        p.relative_to(OUTPUT_DIR)
        return p
    except ValueError:
        return None


def _media_url_to_path(media_url: Optional[str]) -> Optional[Path]:
    if not media_url or not isinstance(media_url, str) or not media_url.startswith("/media/"):
        return None
    rel = media_url[len("/media/"):].split("?", 1)[0]
    return _safe_output_path(str(OUTPUT_DIR / rel))


def _file_size_bytes(path_str: Optional[str]) -> int:
    p = _safe_output_path(path_str)
    if p and p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    return 0


def _unlink_clip_files(clip_path: Optional[str], srt_path: Optional[str] = None) -> int:
    freed = 0
    candidates = []
    if clip_path:
        candidates.append(clip_path)
        candidates.append(str(Path(clip_path).with_suffix(".srt")))
    if srt_path:
        candidates.append(srt_path)

    seen = set()
    for raw in candidates:
        p = _safe_output_path(raw)
        if not p or p in seen or not p.is_file():
            continue
        seen.add(p)
        try:
            freed += p.stat().st_size
            p.unlink()
        except OSError:
            pass
    return freed


def _unlink_video_cache(video_id: str) -> int:
    if not video_id or "/" in video_id or "\\" in video_id or ".." in video_id:
        return 0
    freed = 0
    for ext in (".mp4", ".mkv", ".webm", ".srt", ".words.json"):
        p = _safe_output_path(str(OUTPUT_DIR / f"source_{video_id}{ext}"))
        if p and p.is_file():
            try:
                freed += p.stat().st_size
                p.unlink()
            except OSError:
                pass
    return freed


def _parse_created_ts(meta: Dict[str, Any], clip: Optional[Dict[str, Any]] = None) -> float:
    for raw in (
        (clip or {}).get("created_ts"),
        meta.get("created_ts"),
    ):
        if raw:
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
    iso = (clip or {}).get("created_at") or meta.get("created_at") or ""
    if iso:
        try:
            return datetime.fromisoformat(str(iso)).timestamp()
        except ValueError:
            pass
    return time.time()


def _attach_clip_edit_state(clip: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
    """Attach strictly-enforced 3x edit quota and 3-hour permanent lock fields to a clip dict."""
    created_ts = _parse_created_ts(meta, clip)
    expires_at = float(clip.get("edit_expires_at") or (created_ts + EDIT_WINDOW_SECONDS))
    edit_count = int(clip.get("edit_count") or 0)
    edits_remaining = max(0, MAX_CLIP_EDITS - edit_count)
    secs_remaining = max(0, int(round(expires_at - time.time())))
    is_legacy = bool(meta.get("is_legacy"))

    if is_legacy:
        locked = True
        lock_reason = "Klip CLI lama tidak dapat diedit."
    elif edit_count >= MAX_CLIP_EDITS:
        locked = True
        lock_reason = f"Batas maksimal {MAX_CLIP_EDITS}x edit telah habis (terkunci permanen)."
    elif secs_remaining <= 0:
        locked = True
        lock_reason = "Batas waktu edit 3 jam telah berakhir (terkunci permanen)."
    else:
        locked = False
        lock_reason = ""

    clip["edit_count"] = edit_count
    clip["max_edits"] = MAX_CLIP_EDITS
    clip["edits_remaining"] = edits_remaining
    clip["edit_expires_at"] = expires_at
    clip["edit_seconds_remaining"] = secs_remaining
    clip["edit_locked"] = locked
    clip["edit_lock_reason"] = lock_reason
    if "edit_settings" not in clip or not isinstance(clip.get("edit_settings"), dict):
        clip["edit_settings"] = dict(meta.get("settings") or {})
    return clip


def _enrich_shorts(shorts: List[Dict[str, Any]], created_ts: Optional[float] = None, default_settings: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    ts = float(created_ts or time.time())
    expires_at = ts + EDIT_WINDOW_SECONDS
    enriched = []
    for idx, s in enumerate(shorts, start=1):
        clip_path = s.get("clip_url")
        srt_path = s.get("subtitle_path")
        if not srt_path and clip_path:
            cand_srt = Path(clip_path).with_suffix(".srt")
            if cand_srt.is_file():
                srt_path = str(cand_srt)
        title_val = s.get("title") or f"Klip #{idx}"
        hook_val = s.get("hook_sentence") or ""
        reason_val = s.get("virality_reason") or ""
        tags = normalize_hashtags(s.get("hashtags"), max_tags=8)
        if len(tags) < 3:
            tags = fallback_hashtags(title_val, hook_val, reason_val)
        enriched.append(
            {
                "index": idx,
                "title": title_val,
                "start_time": float(s.get("start_time", 0.0)),
                "end_time": float(s.get("end_time", 0.0)),
                "duration": max(0.0, float(s.get("end_time", 0.0)) - float(s.get("start_time", 0.0))),
                "score": int(s.get("score", 0)),
                "hook_sentence": hook_val,
                "virality_reason": reason_val,
                "hashtags": tags,
                "video_url": _rel_media_url(clip_path),
                "subtitle_url": _rel_media_url(srt_path),
                "file_size": _file_size_bytes(clip_path),
                "created_ts": ts,
                "edit_count": 0,
                "max_edits": MAX_CLIP_EDITS,
                "edits_remaining": MAX_CLIP_EDITS,
                "edit_expires_at": expires_at,
                "edit_seconds_remaining": EDIT_WINDOW_SECONDS,
                "edit_locked": False,
                "edit_lock_reason": "",
                "edit_settings": dict(default_settings or {}),
                "error": s.get("error"),
            }
        )
    return enriched


def _refresh_group_sizes(group: Dict[str, Any]) -> Dict[str, Any]:
    total_bytes = 0
    valid_shorts = []
    for s in group.get("shorts", []):
        vpath = _media_url_to_path(s.get("video_url"))
        if vpath and vpath.is_file():
            sz = vpath.stat().st_size
            s["file_size"] = sz
            tags = normalize_hashtags(s.get("hashtags"), max_tags=8)
            if len(tags) < 3:
                tags = fallback_hashtags(
                    s.get("title") or "",
                    s.get("hook_sentence") or "",
                    s.get("virality_reason") or "",
                )
            s["hashtags"] = tags
            _attach_clip_edit_state(s, group)
            total_bytes += sz
            valid_shorts.append(s)
    group["shorts"] = valid_shorts
    group["total_size"] = total_bytes
    return group


def _can_access_group(user: Dict[str, Any], meta: Dict[str, Any]) -> bool:
    if user["role"] == "admin":
        return True
    owner_id = meta.get("owner_id")
    return owner_id is not None and int(owner_id) == int(user["id"])


# ---------- Request Schemas ----------
class LoginRequest(BaseModel):
    email: Optional[str] = ""
    username: Optional[str] = ""
    password: str


class RegisterRequest(BaseModel):
    email: str
    display_name: Optional[str] = ""
    password: str


class GoogleAuthRequest(BaseModel):
    credential: str


class TopUpCreateRequest(BaseModel):
    package_id: str
    note: Optional[str] = ""


class QrisCreateRequest(BaseModel):
    package_id: str
    payment_method: Optional[str] = "qris"


class AdminAdjustCreditsRequest(BaseModel):
    delta_credits: int
    reason: Optional[str] = ""


class PreviewRequest(BaseModel):
    url: str


class EditClipRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=120)
    start_time: Optional[float] = Field(default=None, ge=0.0)
    end_time: Optional[float] = Field(default=None, gt=0.0)
    layout_mode: str = Field(default="auto")
    aspect_ratio: str = Field(default="9:16")
    subtitles: bool = Field(default=True)
    subtitle_style: str = Field(default="casual")
    subtitle_color: Optional[str] = Field(default=None)
    subtitle_size: str = Field(default="medium")
    subtitle_position: str = Field(default="bottom")
    opening_title: bool = Field(default=True)
    title_style: str = Field(default="kutipan_terang")
    title_color: Optional[str] = Field(default=None)
    title_size: str = Field(default="medium")
    title_duration: float = Field(default=3.0, ge=1.0, le=10.0)
    watermark_text: Optional[str] = Field(default="", max_length=40)
    cta_enabled: bool = Field(default=False)
    cta_text: str = Field(default="Follow untuk part selanjutnya!", max_length=60)


class CreateJobRequest(BaseModel):
    url: str
    ai_instruction: Optional[str] = Field(default="", max_length=500)
    layout_mode: str = Field(default="auto")
    aspect_ratio: str = Field(default="9:16")
    subtitles: bool = Field(default=True)
    subtitle_style: str = Field(default="casual")
    subtitle_color: Optional[str] = Field(default=None)
    subtitle_size: str = Field(default="medium")
    subtitle_position: str = Field(default="bottom")
    opening_title: bool = Field(default=True)
    title_style: str = Field(default="kutipan_terang")
    title_color: Optional[str] = Field(default=None)
    title_size: str = Field(default="medium")
    title_duration: float = Field(default=3.0, ge=1.0, le=10.0)
    clip_length: str = Field(default="30-60")
    download_format: str = Field(default="720")
    language: Optional[str] = Field(default=None)
    clip_start_sec: Optional[float] = Field(default=None)
    clip_end_sec: Optional[float] = Field(default=None)
    watermark_text: Optional[str] = Field(default="", max_length=40)
    cta_enabled: bool = Field(default=False)
    cta_text: str = Field(default="Follow untuk part selanjutnya!", max_length=60)
    video_title: Optional[str] = Field(default=None)
    video_channel: Optional[str] = Field(default=None)
    video_thumbnail: Optional[str] = Field(default=None)
    video_duration: Optional[float] = Field(default=None)


class _LogTee(io.TextIOBase):
    """Capture print output into a job's live log buffer while keeping stdout resilient."""

    def __init__(self, orig_stream, job_id: str):
        self._orig = orig_stream
        self._job_id = job_id
        self._buf = ""

    def write(self, s: str) -> int:
        if self._orig is not None:
            try:
                self._orig.write(s)
            except OSError:
                self._orig = None
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.strip()
            if line:
                with _jobs_lock:
                    job = _jobs.get(self._job_id)
                    if job is not None:
                        job["logs"].append(line)
                        if len(job["logs"]) > 80:
                            job["logs"] = job["logs"][-80:]
        return len(s)

    def flush(self) -> None:
        if self._orig is not None:
            try:
                self._orig.flush()
            except OSError:
                self._orig = None


# ---------- Page Routes ----------
@app.get("/", response_class=HTMLResponse)
def serve_landing():
    landing_path = WEB_DIR / "landing.html"
    if not landing_path.is_file():
        raise HTTPException(status_code=404, detail="Landing page not found")
    return HTMLResponse(landing_path.read_text(encoding="utf-8"))


@app.get("/login", response_class=HTMLResponse)
def serve_login(request: Request):
    if _current_user(request):
        buy_pkg = (request.query_params.get("buy") or "").strip()
        target = f"/studio?topup={buy_pkg}" if buy_pkg else "/studio"
        return RedirectResponse(url=target, status_code=302)
    login_path = WEB_DIR / "login.html"
    if not login_path.is_file():
        raise HTTPException(status_code=404, detail="Login page not found")
    return HTMLResponse(login_path.read_text(encoding="utf-8"))


@app.get("/studio", response_class=HTMLResponse)
def serve_studio(request: Request):
    if not _current_user(request):
        return RedirectResponse(url="/login", status_code=302)
    index_path = WEB_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=404, detail="Studio page not found")
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


# ---------- Public Config & Auth APIs ----------
@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "brand": "dspaceklip",
        "mode": "local",
        "llm_provider": LLM_PROVIDER,
        "gemini_model": GEMINI_MODEL,
        "google_auth_enabled": bool(GOOGLE_CLIENT_ID),
        "credit_cost_720p": CREDIT_COST_720P,
        "credit_cost_1080p": CREDIT_COST_1080P,
    }


@app.get("/api/auth/config")
def api_auth_config():
    return {
        "google_enabled": bool(GOOGLE_CLIENT_ID),
        "google_client_id": GOOGLE_CLIENT_ID,
    }


@app.get("/api/packages")
def get_packages():
    return {
        "cost_720p": CREDIT_COST_720P,
        "cost_1080p": CREDIT_COST_1080P,
        "tax_rate": INVOICE_TAX_RATE,
        "clips_per_run": 3,
        "free_trial_runs": 1,
        "free_trial_watermark": "dspaceklip",
        "packages": list_packages_with_tax(),
    }


@app.post("/api/auth/login")
def api_login(req: LoginRequest, response: Response):
    identifier = (req.email or req.username or "").strip()
    user = authenticate_user(identifier, req.password)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Email atau password salah. Jika akun terdaftar via Gmail, gunakan tombol Masuk dengan Google.",
        )
    token = create_session(user["id"])
    _set_session_cookie(response, token)
    return {"user": user}


@app.post("/api/auth/register")
def api_register(req: RegisterRequest, response: Response):
    try:
        user = create_user(req.email, req.display_name or "", req.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    token = create_session(user["id"])
    _set_session_cookie(response, token)
    return {"user": user}


@app.post("/api/auth/google")
def api_google_auth(req: GoogleAuthRequest, response: Response):
    """Verify Google Identity Services (GIS) ID token and sign in / register Gmail user."""
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=503,
            detail="Login Google belum aktif. Isi GOOGLE_CLIENT_ID di file .env lalu restart server.",
        )
    token_str = (req.credential or "").strip()
    if not token_str:
        raise HTTPException(status_code=400, detail="Token kredensial Google tidak ditemukan.")

    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        idinfo = google_id_token.verify_oauth2_token(
            token_str,
            google_requests.Request(),
            GOOGLE_CLIENT_ID,
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"Token Google tidak valid atau kedaluwarsa: {exc}")

    if idinfo.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="Issuer token Google tidak valid.")
    if idinfo.get("email_verified") is not True:
        raise HTTPException(status_code=403, detail="Email Google kamu belum terverifikasi.")

    email = (idinfo.get("email") or "").strip()
    google_sub = str(idinfo.get("sub") or "").strip()
    if not email or not google_sub:
        raise HTTPException(status_code=400, detail="Informasi email dari akun Google tidak lengkap.")

    try:
        clean_em, canon_em = normalize_email(email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    admin_canon = set()
    for adm in ADMIN_EMAILS:
        admin_canon.add(adm)
        try:
            _, ac = normalize_email(adm)
            admin_canon.add(ac)
        except ValueError:
            pass
    is_admin = (clean_em in admin_canon) or (canon_em in admin_canon)

    user = upsert_google_user(
        google_sub=google_sub,
        email=clean_em,
        display_name=str(idinfo.get("name") or "").strip(),
        avatar_url=str(idinfo.get("picture") or "").strip(),
        is_admin=is_admin,
    )
    token = create_session(user["id"])
    _set_session_cookie(response, token)
    return {"user": user}


@app.post("/api/auth/logout")
def api_logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        delete_session(token)
    response.delete_cookie(key=SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def api_me(request: Request):
    user = _current_user(request)
    if not user:
        return {"authenticated": False, "user": None}
    return {
        "authenticated": True,
        "user": user,
        "transactions": list_user_transactions(user["id"], limit=20),
        "topups": list_user_topups(user["id"], limit=10),
        "qris_orders": list_user_qris_orders(user["id"], limit=15),
        "payment": {
            "mode": get_qris_mode(),
            "midtrans_configured": midtrans_configured(),
            "is_production": MIDTRANS_IS_PRODUCTION,
            "expiry_minutes": QRIS_EXPIRY_MINUTES,
            "client_key": get_midtrans_client_key(),
            "snap_js_url": midtrans_snap_js_url(),
        },
        "pricing": {
            "cost_720p": CREDIT_COST_720P,
            "cost_1080p": CREDIT_COST_1080P,
            "tax_rate": INVOICE_TAX_RATE,
            "packages": list_packages_with_tax(),
        },
    }


# ---------- QRIS Automatic Payment APIs (Midtrans Core API + Snap + Local Simulation) ----------
@app.get("/api/payments/config")
def api_payment_config():
    return {
        "mode": get_qris_mode(),
        "midtrans_configured": midtrans_configured(),
        "is_production": MIDTRANS_IS_PRODUCTION,
        "expiry_minutes": QRIS_EXPIRY_MINUTES,
        "client_key": get_midtrans_client_key(),
        "snap_js_url": midtrans_snap_js_url(),
    }


def _enrich_qris_order_payload(order: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(order)
    qr_img = out.get("qr_image_url") or ""
    if not qr_img and out.get("qr_string"):
        qr_img = build_qr_data_url(out["qr_string"])
    out["qr_image"] = qr_img
    if out.get("qr_string") and not qr_img.startswith("data:image/"):
        out["qr_fallback_image"] = build_qr_data_url(out["qr_string"])
    else:
        out["qr_fallback_image"] = ""
    out["remaining_seconds"] = max(0, int(round(float(out.get("expires_at", 0)) - time.time())))
    return out


@app.post("/api/payments/qris/create")
def api_create_qris(req: QrisCreateRequest, request: Request):
    user = _require_user(request)
    try:
        pkg = get_package_by_id(req.package_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        charge = create_qris_charge(pkg, user, payment_method=req.payment_method or "qris")
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    order = create_qris_order(
        order_id=charge["order_id"],
        user_id=user["id"],
        package_id=pkg["id"],
        provider=charge["provider"],
        qr_string=charge["qr_string"],
        qr_image_url=charge["qr_image_url"],
        gateway_transaction_id=charge["gateway_transaction_id"],
        expires_at=charge["expires_at"],
        checkout_type=charge.get("checkout_type", "qris"),
        snap_token=charge.get("snap_token", ""),
        snap_redirect_url=charge.get("snap_redirect_url", ""),
        invoice_number=charge.get("invoice_number", ""),
        subtotal_idr=charge.get("subtotal_idr"),
        tax_idr=charge.get("tax_idr"),
        amount_idr=charge.get("amount_idr"),
        payment_method=charge.get("payment_method", "qris"),
        payment_label=charge.get("payment_label", "QRIS"),
        va_bank=charge.get("va_bank", ""),
        va_number=charge.get("va_number", ""),
        biller_code=charge.get("biller_code", ""),
        deeplink_url=charge.get("deeplink_url", ""),
    )
    return {
        "order": _enrich_qris_order_payload(order),
        "mode": charge["provider"],
    }


@app.get("/api/payments/qris/{order_id}/status")
def api_qris_status(order_id: str, request: Request):
    user = _require_user(request)
    order = get_qris_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Transaksi QRIS tidak ditemukan.")
    if user["role"] != "admin" and int(order["user_id"]) != int(user["id"]):
        raise HTTPException(status_code=403, detail="Akses ditolak.")

    just_paid = False
    if order["status"] == "pending":
        if order["provider"].startswith("midtrans_") and midtrans_configured():
            try:
                remote = fetch_midtrans_status(order_id)
                mapped = remote["mapped_status"]
                if mapped == "paid":
                    remote_amt = int(remote.get("gross_amount") or 0)
                    if remote_amt > 0 and remote_amt != int(order["amount_idr"]):
                        raise HTTPException(status_code=400, detail="Nominal pembayaran tidak sesuai.")
                    settled, newly_credited = settle_qris_order(
                        order_id,
                        gateway_status=remote["gateway_status"],
                        gateway_transaction_id=remote.get("transaction_id", ""),
                    )
                    if settled:
                        order = settled
                        just_paid = newly_credited
                elif mapped in ("expired", "failed", "cancelled"):
                    updated = update_qris_order_status(order_id, mapped, remote["gateway_status"])
                    if updated:
                        order = updated
            except HTTPException:
                raise
            except Exception:
                # Keep current pending state if Midtrans transiently unreachable
                pass

        if order["status"] == "pending" and time.time() > float(order["expires_at"]):
            updated = update_qris_order_status(order_id, "expired", "expire")
            if updated:
                order = updated

    fresh_user = get_user_by_id(user["id"]) or user
    return {
        "order": _enrich_qris_order_payload(order),
        "just_paid": just_paid,
        "user": fresh_user,
    }


@app.post("/api/payments/qris/{order_id}/simulate-pay")
def api_qris_simulate_pay(order_id: str, request: Request):
    """Test-only instant settlement strictly limited to local simulation orders."""
    user = _require_user(request)
    order = get_qris_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Transaksi QRIS tidak ditemukan.")
    if user["role"] != "admin" and int(order["user_id"]) != int(user["id"]):
        raise HTTPException(status_code=403, detail="Akses ditolak.")
    if order["provider"] != "simulation":
        raise HTTPException(
            status_code=403,
            detail="Simulasi hanya berlaku pada Mode Simulasi lokal (bukan transaksi Midtrans asli).",
        )
    if order["status"] == "expired" or (order["status"] == "pending" and time.time() > float(order["expires_at"])):
        update_qris_order_status(order_id, "expired", "expire")
        raise HTTPException(status_code=400, detail="QRIS sudah kedaluwarsa. Silakan buat QRIS baru.")
    if order["status"] in ("cancelled", "failed"):
        raise HTTPException(status_code=400, detail=f"Transaksi berstatus '{order['status']}'.")

    settled, newly_credited = settle_qris_order(
        order_id,
        gateway_status="settlement",
        gateway_transaction_id=order.get("gateway_transaction_id") or "",
    )
    fresh_user = get_user_by_id(user["id"]) or user
    return {
        "order": _enrich_qris_order_payload(settled or order),
        "just_paid": newly_credited,
        "user": fresh_user,
    }


@app.post("/api/payments/qris/{order_id}/cancel")
def api_qris_cancel(order_id: str, request: Request):
    user = _require_user(request)
    order = get_qris_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Transaksi QRIS tidak ditemukan.")
    if user["role"] != "admin" and int(order["user_id"]) != int(user["id"]):
        raise HTTPException(status_code=403, detail="Akses ditolak.")
    if order["status"] == "paid":
        raise HTTPException(status_code=400, detail="Transaksi sudah lunas dan tidak bisa dibatalkan.")
    updated = update_qris_order_status(order_id, "cancelled", "cancel")
    return {"order": _enrich_qris_order_payload(updated or order)}


@app.post("/api/payments/midtrans/webhook")
async def api_midtrans_webhook(request: Request):
    """Midtrans server-to-server notification webhook with SHA-512 signature verification."""
    if not midtrans_configured():
        raise HTTPException(status_code=503, detail="MIDTRANS_SERVER_KEY belum diatur.")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON tidak valid.")

    order_id = str(payload.get("order_id") or "").strip()
    status_code = str(payload.get("status_code") or "").strip()
    gross_amount = str(payload.get("gross_amount") or "").strip()
    signature_key = str(payload.get("signature_key") or "").strip()
    tx_status = str(payload.get("transaction_status") or "").strip()
    fraud_status = str(payload.get("fraud_status") or "").strip()
    tx_id = str(payload.get("transaction_id") or "").strip()

    if not order_id or not verify_midtrans_signature(order_id, status_code, gross_amount, signature_key):
        raise HTTPException(status_code=403, detail="Signature Midtrans tidak valid.")

    order = get_qris_order(order_id)
    if not order:
        return {"ok": True, "ignored": True}

    try:
        paid_amt = int(round(float(gross_amount)))
    except ValueError:
        paid_amt = 0

    mapped = map_midtrans_status(tx_status, fraud_status)
    if mapped == "paid":
        if paid_amt != int(order["amount_idr"]):
            raise HTTPException(status_code=400, detail="Nominal pembayaran tidak cocok dengan pesanan.")
        _, newly_credited = settle_qris_order(order_id, gateway_status=tx_status, gateway_transaction_id=tx_id)
        return {"ok": True, "status": "paid", "newly_credited": newly_credited}

    if mapped in ("expired", "failed", "cancelled"):
        update_qris_order_status(order_id, mapped, tx_status)

    return {"ok": True, "status": mapped}


# ---------- Legacy Manual Credit Top-Up ----------
@app.post("/api/topup")
def api_create_topup(req: TopUpCreateRequest, request: Request):
    user = _require_user(request)
    try:
        order = create_topup_request(user["id"], req.package_id, req.note or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"topup": order}


# ---------- Admin Panel APIs ----------
@app.get("/api/admin/overview")
def api_admin_overview(request: Request):
    _require_admin(request)
    return {
        "users": admin_list_users(),
        "topups": admin_list_topups(limit=50),
        "qris_orders": admin_list_qris_orders(limit=50),
        "payment_mode": get_qris_mode(),
        "packages": CREDIT_PACKAGES,
    }


@app.post("/api/admin/users")
def api_admin_create_user(req: RegisterRequest, request: Request):
    _require_admin(request)
    try:
        user = create_user(req.email, req.display_name or "", req.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"user": user}


@app.post("/api/admin/users/{user_id}/credits")
def api_admin_adjust_credits(user_id: int, req: AdminAdjustCreditsRequest, request: Request):
    _require_admin(request)
    try:
        updated = admin_adjust_credits(user_id, req.delta_credits, req.reason or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"user": updated}


@app.post("/api/admin/topups/{topup_id}/approve")
def api_admin_approve_topup(topup_id: int, request: Request):
    admin = _require_admin(request)
    try:
        updated = admin_review_topup(topup_id, approve=True, admin_id=admin["id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"topup": updated}


@app.post("/api/admin/topups/{topup_id}/reject")
def api_admin_reject_topup(topup_id: int, request: Request):
    admin = _require_admin(request)
    try:
        updated = admin_review_topup(topup_id, approve=False, admin_id=admin["id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"topup": updated}


# ---------- Studio Video Preview & Job Execution ----------
@app.post("/api/preview")
def preview_video(req: PreviewRequest, request: Request):
    _require_user(request)
    try:
        safe_url = validate_youtube_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    video_id = _extract_youtube_video_id(safe_url) or ""
    thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id else ""
    title = ""
    channel = ""
    duration: Optional[float] = None

    cached_video = _existing_download(str(OUTPUT_DIR), video_id) if video_id else None
    cached_srt = False
    if cached_video:
        srt_path = _transcript_cache_path(cached_video)
        cached_srt = srt_path.is_file() and srt_path.stat().st_size > 20

    try:
        import yt_dlp  # type: ignore

        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "socket_timeout": 12,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(safe_url, download=False)
            title = info.get("title") or ""
            channel = info.get("uploader") or info.get("channel") or ""
            duration = float(info["duration"]) if info.get("duration") else None
            thumbnail = info.get("thumbnail") or thumbnail
    except Exception:
        try:
            import requests

            resp = requests.get(
                "https://www.youtube.com/oembed",
                params={"url": safe_url, "format": "json"},
                timeout=8,
            )
            if resp.ok:
                oe = resp.json()
                title = oe.get("title") or title
                channel = oe.get("author_name") or channel
                thumbnail = oe.get("thumbnail_url") or thumbnail
        except Exception:
            pass

    if not title and video_id:
        title = f"Video YouTube ({video_id})"

    return {
        "url": safe_url,
        "video_id": video_id,
        "title": title,
        "channel": channel or "YouTube",
        "duration": duration,
        "duration_text": _format_duration(duration),
        "thumbnail": thumbnail,
        "is_cached_video": bool(cached_video),
        "is_cached_transcript": bool(cached_srt),
    }


def _run_job_worker(
    job_id: str,
    req: CreateJobRequest,
    safe_url: str,
    owner: Dict[str, Any],
    billing_mode: str,
    credits_charged: int,
    force_watermark: bool,
) -> None:
    job_out_dir = JOBS_DIR / job_id
    job_out_dir.mkdir(parents=True, exist_ok=True)

    def _on_progress(stage: str, pct: int, msg: str) -> None:
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job:
                job["stage"] = stage
                job["progress"] = pct
                job["message"] = msg
                job["updated_at"] = time.time()

    with _jobs_lock:
        _jobs[job_id]["status"] = "running"
        _jobs[job_id]["stage"] = "starting"
        _jobs[job_id]["progress"] = 3
        _jobs[job_id]["message"] = "Memulai pipeline dspaceklip..."

    orig_stdout = sys.stdout
    orig_stderr = sys.stderr
    tee_out = _LogTee(orig_stdout, job_id)
    tee_err = _LogTee(orig_stderr, job_id)
    try:
        sys.stdout = tee_out  # type: ignore[assignment]
        sys.stderr = tee_err  # type: ignore[assignment]
        lang = req.language.strip() if req.language and req.language.strip() not in ("", "auto") else None

        # Enforce dspaceklip watermark & 720p on free 1x trial!
        effective_watermark = "dspaceklip" if force_watermark else ((req.watermark_text or "").strip() or None)
        effective_format = "720" if force_watermark else ("1080" if req.download_format == "1080" else "720")

        result = generate_shorts(
            youtube_url=safe_url,
            num_clips=3,
            aspect_ratio=req.aspect_ratio,
            download_format=effective_format,
            language=lang,
            mode="local",
            subtitles=req.subtitles,
            opening_title=req.opening_title,
            title_duration=req.title_duration,
            ai_instruction=(req.ai_instruction or "").strip() or None,
            clip_length=req.clip_length,
            clip_start_sec=req.clip_start_sec,
            clip_end_sec=req.clip_end_sec,
            layout_mode=req.layout_mode,
            subtitle_style=req.subtitle_style,
            subtitle_color=req.subtitle_color,
            subtitle_size=req.subtitle_size,
            subtitle_position=req.subtitle_position,
            title_style=req.title_style,
            title_color=req.title_color,
            title_size=req.title_size,
            watermark_text=effective_watermark,
            cta_enabled=req.cta_enabled,
            cta_text=req.cta_text,
            out_dir=str(job_out_dir),
            progress_cb=_on_progress,
        )
        created_ts = time.time()
        settings_snapshot = {
            "layout_mode": req.layout_mode,
            "aspect_ratio": req.aspect_ratio,
            "subtitles": req.subtitles,
            "subtitle_style": req.subtitle_style,
            "subtitle_color": req.subtitle_color or "",
            "subtitle_size": req.subtitle_size,
            "subtitle_position": req.subtitle_position,
            "opening_title": req.opening_title,
            "title_style": req.title_style,
            "title_color": req.title_color or "",
            "title_size": req.title_size,
            "title_duration": req.title_duration,
            "clip_length": req.clip_length,
            "download_format": effective_format,
            "watermark_text": effective_watermark or "",
            "cta_enabled": req.cta_enabled,
            "cta_text": req.cta_text,
        }
        enriched = _enrich_shorts(
            result.get("shorts", []),
            created_ts=created_ts,
            default_settings=settings_snapshot,
        )
        increment_user_clips(owner["id"], len([s for s in enriched if s.get("video_url")]))
        video_id = _extract_youtube_video_id(safe_url) or ""
        meta = {
            "id": job_id,
            "owner_id": owner["id"],
            "owner_username": owner["username"],
            "owner_email": owner.get("email", ""),
            "billing_mode": billing_mode,
            "credits_charged": credits_charged,
            "watermarked": force_watermark,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "created_ts": created_ts,
            "url": safe_url,
            "video_id": video_id,
            "video_title": req.video_title or f"Video YouTube ({video_id})",
            "video_channel": req.video_channel or "YouTube",
            "video_thumbnail": req.video_thumbnail or (f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id else ""),
            "video_duration": req.video_duration or result.get("transcript", {}).get("duration"),
            "ai_instruction": (req.ai_instruction or "").strip(),
            "settings": settings_snapshot,
            "total_candidates": len(result.get("highlights", [])),
            "shorts": enriched,
        }
        (job_out_dir / "job_meta.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        with _jobs_lock:
            job = _jobs[job_id]
            job["status"] = "done"
            job["stage"] = "done"
            job["progress"] = 100
            job["message"] = f"Berhasil membuat {len(enriched)} klip momen terbaik!"
            job["result"] = meta
            job["updated_at"] = time.time()
    except Exception as exc:
        # Automatically refund user credits / trial if pipeline fails!
        refund_clip_job(owner["id"], billing_mode, credits_charged, job_id)
        with _jobs_lock:
            job = _jobs[job_id]
            job["status"] = "error"
            job["stage"] = "error"
            job["error"] = str(exc)
            refund_note = " (kredit/jatah gratis telah dikembalikan otomatis)" if billing_mode != "admin" else ""
            job["message"] = f"Gagal: {exc}{refund_note}"
            job["updated_at"] = time.time()
    finally:
        sys.stdout = orig_stdout
        sys.stderr = orig_stderr


@app.post("/api/jobs")
def create_job(req: CreateJobRequest, request: Request):
    user = _require_user(request)
    try:
        safe_url = validate_youtube_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    try:
        billing_mode, credits_charged, force_watermark = charge_for_clip_job(
            user["id"], req.download_format, job_id
        )
    except PermissionError as exc:
        raise HTTPException(status_code=402, detail=str(exc))

    with _jobs_lock:
        _jobs[job_id] = {
            "id": job_id,
            "owner_id": user["id"],
            "billing_mode": billing_mode,
            "credits_charged": credits_charged,
            "force_watermark": force_watermark,
            "status": "queued",
            "stage": "queued",
            "progress": 1,
            "message": "Menyiapkan proses...",
            "logs": [],
            "result": None,
            "error": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }

    worker = threading.Thread(
        target=_run_job_worker,
        args=(job_id, req, safe_url, user, billing_mode, credits_charged, force_watermark),
        daemon=True,
    )
    worker.start()

    fresh_user = get_user_by_id(user["id"]) or user
    return {
        "job_id": job_id,
        "status": "queued",
        "billing_mode": billing_mode,
        "credits_charged": credits_charged,
        "force_watermark": force_watermark,
        "user": fresh_user,
    }


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, request: Request):
    user = _require_user(request)
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job tidak ditemukan")
        if user["role"] != "admin" and job.get("owner_id") != user["id"]:
            raise HTTPException(status_code=403, detail="Akses ditolak")
        payload = dict(job)
    payload["user"] = get_user_by_id(user["id"]) or user
    return payload


# ---------- Clips Gallery, Hashtags & Deletion ----------
@app.get("/api/clips")
def list_clips(request: Request):
    user = _require_user(request)
    groups: List[Dict[str, Any]] = []

    if JOBS_DIR.is_dir():
        for meta_file in sorted(JOBS_DIR.glob("*/job_meta.json"), reverse=True):
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                if not _can_access_group(user, data):
                    continue
                _refresh_group_sizes(data)
                if data.get("shorts"):
                    groups.append(data)
            except Exception:
                continue

    # Legacy CLI results are visible to admin (so admin can view/manage existing renders).
    if user["role"] == "admin":
        for res_file in sorted(OUTPUT_DIR.glob("result_*.json"), reverse=True):
            try:
                raw = json.loads(res_file.read_text(encoding="utf-8"))
                shorts = _enrich_shorts(raw.get("shorts", []))
                shorts = [
                    s
                    for s in shorts
                    if s.get("video_url")
                    and _media_url_to_path(s["video_url"])
                    and _media_url_to_path(s["video_url"]).is_file()
                ]
                if not shorts:
                    continue
                vid_id = res_file.stem.replace("result_", "")
                group = {
                    "id": res_file.stem,
                    "owner_username": "admin",
                    "created_at": datetime.fromtimestamp(res_file.stat().st_mtime).isoformat(timespec="seconds"),
                    "url": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "",
                    "video_id": vid_id,
                    "video_title": f"Hasil Render CLI ({vid_id})",
                    "video_channel": "Local Studio",
                    "video_thumbnail": f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg" if vid_id else "",
                    "video_duration": raw.get("transcript", {}).get("duration"),
                    "ai_instruction": "",
                    "settings": {"layout_mode": "auto", "subtitles": True, "opening_title": True, "title_duration": 3.0},
                    "total_candidates": len(raw.get("highlights", [])),
                    "shorts": shorts,
                    "is_legacy": True,
                }
                _refresh_group_sizes(group)
                groups.append(group)
            except Exception:
                continue

    total_bytes = sum(g.get("total_size", 0) for g in groups)
    return {"groups": groups, "total_size": total_bytes}


def _validate_group_id(group_id: str) -> None:
    if not group_id or "/" in group_id or "\\" in group_id or ".." in group_id:
        raise HTTPException(status_code=400, detail="ID grup tidak valid")


@app.post("/api/clips/{group_id}/item/{clip_index}/edit")
def edit_single_clip(group_id: str, clip_index: int, req: EditClipRequest, request: Request):
    """Re-render a single clip with updated styling/trim.

    Enforces strictly:
      - Max 3 edits per video clip (`MAX_CLIP_EDITS = 3`)
      - 3-hour edit window from creation (`EDIT_WINDOW_SECONDS = 10800`)
      - Permanently locked once either limit is reached.
    """
    user = _require_user(request)
    _validate_group_id(group_id)

    job_dir = JOBS_DIR / group_id
    meta_file = job_dir / "job_meta.json"
    if not meta_file.is_file():
        raise HTTPException(status_code=404, detail="Proyek klip tidak ditemukan atau tidak mendukung edit.")

    with _edit_lock:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not _can_access_group(user, meta):
            raise HTTPException(status_code=403, detail="Akses ditolak.")

        target = next((s for s in meta.get("shorts", []) if int(s.get("index", -1)) == clip_index), None)
        if not target:
            raise HTTPException(status_code=404, detail="Klip tidak ditemukan.")

        _attach_clip_edit_state(target, meta)
        if target["edit_locked"]:
            raise HTTPException(status_code=403, detail=target["edit_lock_reason"])

        new_start = float(target["start_time"] if req.start_time is None else req.start_time)
        new_end = float(target["end_time"] if req.end_time is None else req.end_time)
        if new_end <= new_start + 2.0:
            raise HTTPException(status_code=400, detail="Durasi klip minimal 3 detik (selesai harus lebih besar dari mulai).")
        if new_end - new_start > 180.0:
            raise HTTPException(status_code=400, detail="Durasi maksimal edit klip adalah 180 detik.")

        new_title = (req.title if req.title is not None else target.get("title") or "").strip() or target.get("title") or f"Klip #{clip_index}"

        # Enforce dspaceklip watermark on free-trial clips even after editing!
        is_free_wm = bool(meta.get("watermarked"))
        effective_watermark = "dspaceklip" if is_free_wm else ((req.watermark_text or "").strip() or None)

        # Locate cached source video (or re-download if cache was cleared)
        video_id = meta.get("video_id") or ""
        source_path = _existing_download(str(OUTPUT_DIR), video_id) if video_id else None
        if not source_path:
            src_url = meta.get("url") or ""
            if not src_url:
                raise HTTPException(status_code=400, detail="Video sumber tidak tersedia di cache dan URL sumber kosong.")
            dl_fmt = (meta.get("settings") or {}).get("download_format", "720")
            try:
                source_path = download_youtube_local(src_url, fmt=dl_fmt, out_dir=str(OUTPUT_DIR))
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Gagal mengunduh ulang video sumber untuk edit: {exc}")

        # Load cached transcript segments for subtitles (instant if .srt/.words.json cached)
        transcript_segments = None
        if req.subtitles:
            try:
                tx_data = transcribe_local(source_path)
                transcript_segments = tx_data.get("segments", [])
            except Exception:
                transcript_segments = None

        dest_path = _media_url_to_path(target.get("video_url"))
        if not dest_path:
            dest_path = job_dir / f"clip_{clip_index:02d}.mp4"
        tmp_path = dest_path.with_name(f"{dest_path.stem}_edit_tmp.mp4")

        try:
            crop_clip_local(
                source_path=source_path,
                start_time=new_start,
                end_time=new_end,
                aspect_ratio=req.aspect_ratio or (meta.get("settings") or {}).get("aspect_ratio", "9:16"),
                out_path=str(tmp_path),
                transcript_segments=transcript_segments,
                burn_subtitles=req.subtitles,
                opening_title=new_title if req.opening_title else None,
                title_duration=req.title_duration,
                layout_mode=req.layout_mode,
                subtitle_style=req.subtitle_style,
                subtitle_color=(req.subtitle_color or "").strip() or None,
                subtitle_size=req.subtitle_size,
                subtitle_position=req.subtitle_position,
                title_style=req.title_style,
                title_color=(req.title_color or "").strip() or None,
                title_size=req.title_size,
                watermark_text=effective_watermark,
                cta_enabled=req.cta_enabled,
                cta_text=req.cta_text,
            )
            os.replace(str(tmp_path), str(dest_path))
            tmp_srt = tmp_path.with_suffix(".srt")
            if tmp_srt.is_file():
                os.replace(str(tmp_srt), str(dest_path.with_suffix(".srt")))
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail=f"Gagal merender ulang klip: {exc}")

        # Update metadata + increment edit_count (permanently counts toward 3x max!)
        cache_bust = int(time.time())
        base_video_url = _rel_media_url(str(dest_path)) or (target.get("video_url") or "").split("?", 1)[0]
        target["title"] = new_title
        target["start_time"] = new_start
        target["end_time"] = new_end
        target["duration"] = max(0.0, new_end - new_start)
        target["video_url"] = f"{base_video_url}?v={cache_bust}"
        target["file_size"] = _file_size_bytes(str(dest_path))
        target["edit_count"] = int(target.get("edit_count") or 0) + 1
        target["last_edited_at"] = datetime.now().isoformat(timespec="seconds")
        target["edit_settings"] = {
            "layout_mode": req.layout_mode,
            "aspect_ratio": req.aspect_ratio,
            "subtitles": req.subtitles,
            "subtitle_style": req.subtitle_style,
            "subtitle_color": (req.subtitle_color or "").strip(),
            "subtitle_size": req.subtitle_size,
            "subtitle_position": req.subtitle_position,
            "opening_title": req.opening_title,
            "title_style": req.title_style,
            "title_color": (req.title_color or "").strip(),
            "title_size": req.title_size,
            "title_duration": req.title_duration,
            "watermark_text": effective_watermark or "",
            "cta_enabled": req.cta_enabled,
            "cta_text": req.cta_text,
        }
        _attach_clip_edit_state(target, meta)
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"clip": target}


@app.post("/api/clips/{group_id}/item/{clip_index}/hashtags")
def regenerate_clip_hashtags(group_id: str, clip_index: int, request: Request):
    user = _require_user(request)
    _validate_group_id(group_id)

    meta_file = JOBS_DIR / group_id / "job_meta.json"
    if meta_file.is_file():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not _can_access_group(user, meta):
            raise HTTPException(status_code=403, detail="Akses ditolak")
        target = next((s for s in meta.get("shorts", []) if int(s.get("index", -1)) == clip_index), None)
        if not target:
            raise HTTPException(status_code=404, detail="Klip tidak ditemukan")
        tags = generate_hashtags_ai(
            target.get("title") or "",
            target.get("hook_sentence") or "",
            target.get("virality_reason") or "",
            llm_fn=call_local_llm,
        )
        target["hashtags"] = tags
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"hashtags": tags}

    if user["role"] == "admin":
        res_file = _safe_output_path(str(OUTPUT_DIR / f"{group_id}.json"))
        if res_file and res_file.is_file() and group_id.startswith("result_"):
            raw = json.loads(res_file.read_text(encoding="utf-8"))
            shorts = raw.get("shorts", [])
            pos = clip_index - 1
            if pos < 0 or pos >= len(shorts):
                raise HTTPException(status_code=404, detail="Klip tidak ditemukan")
            target = shorts[pos]
            tags = generate_hashtags_ai(
                target.get("title") or "",
                target.get("hook_sentence") or "",
                target.get("virality_reason") or "",
                llm_fn=call_local_llm,
            )
            target["hashtags"] = tags
            res_file.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"hashtags": tags}

    raise HTTPException(status_code=404, detail="Grup klip tidak ditemukan")


@app.delete("/api/clips/{group_id}/item/{clip_index}")
def delete_single_clip(group_id: str, clip_index: int, request: Request):
    user = _require_user(request)
    _validate_group_id(group_id)

    job_dir = JOBS_DIR / group_id
    meta_file = job_dir / "job_meta.json"
    if meta_file.is_file():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not _can_access_group(user, meta):
            raise HTTPException(status_code=403, detail="Akses ditolak")
        shorts = meta.get("shorts", [])
        target = next((s for s in shorts if int(s.get("index", -1)) == clip_index), None)
        if not target:
            raise HTTPException(status_code=404, detail="Klip tidak ditemukan")

        vpath = _media_url_to_path(target.get("video_url"))
        spath = _media_url_to_path(target.get("subtitle_url"))
        freed = _unlink_clip_files(str(vpath) if vpath else None, str(spath) if spath else None)

        remaining = [s for s in shorts if int(s.get("index", -1)) != clip_index]
        if not remaining:
            shutil.rmtree(job_dir, ignore_errors=True)
            return {"deleted": clip_index, "group_deleted": True, "freed_bytes": freed}

        meta["shorts"] = remaining
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"deleted": clip_index, "group_deleted": False, "remaining": len(remaining), "freed_bytes": freed}

    if user["role"] == "admin":
        res_file = _safe_output_path(str(OUTPUT_DIR / f"{group_id}.json"))
        if res_file and res_file.is_file() and group_id.startswith("result_"):
            raw = json.loads(res_file.read_text(encoding="utf-8"))
            shorts = raw.get("shorts", [])
            pos = clip_index - 1
            if pos < 0 or pos >= len(shorts):
                raise HTTPException(status_code=404, detail="Klip tidak ditemukan")

            target = shorts[pos]
            freed = _unlink_clip_files(target.get("clip_url"), target.get("subtitle_path"))
            remaining = [s for idx, s in enumerate(shorts) if idx != pos]
            if not remaining:
                res_file.unlink(missing_ok=True)
                return {"deleted": clip_index, "group_deleted": True, "freed_bytes": freed}

            raw["shorts"] = remaining
            res_file.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"deleted": clip_index, "group_deleted": False, "remaining": len(remaining), "freed_bytes": freed}

    raise HTTPException(status_code=404, detail="Grup klip tidak ditemukan")


@app.delete("/api/clips/{group_id}")
def delete_clip_group(group_id: str, request: Request, delete_cache: int = Query(default=0)):
    user = _require_user(request)
    _validate_group_id(group_id)
    freed = 0
    video_id = ""

    target = JOBS_DIR / group_id
    if target.is_dir():
        meta_file = target / "job_meta.json"
        if meta_file.is_file():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if not _can_access_group(user, meta):
                raise HTTPException(status_code=403, detail="Akses ditolak")
            video_id = meta.get("video_id") or ""
        elif user["role"] != "admin":
            raise HTTPException(status_code=403, detail="Akses ditolak")
        for f in target.rglob("*"):
            if f.is_file():
                try:
                    freed += f.stat().st_size
                except OSError:
                    pass
        shutil.rmtree(target)
        if delete_cache and video_id and user["role"] == "admin":
            freed += _unlink_video_cache(video_id)
        return {"deleted": group_id, "freed_bytes": freed}

    if user["role"] == "admin":
        res_file = _safe_output_path(str(OUTPUT_DIR / f"{group_id}.json"))
        if res_file and res_file.is_file() and group_id.startswith("result_"):
            video_id = group_id.replace("result_", "", 1)
            try:
                raw = json.loads(res_file.read_text(encoding="utf-8"))
                for s in raw.get("shorts", []):
                    freed += _unlink_clip_files(s.get("clip_url"), s.get("subtitle_path"))
            except Exception:
                pass
            try:
                freed += res_file.stat().st_size
                res_file.unlink()
            except OSError:
                pass
            if delete_cache and video_id:
                freed += _unlink_video_cache(video_id)
            return {"deleted": group_id, "freed_bytes": freed}

    raise HTTPException(status_code=404, detail="Grup klip tidak ditemukan")


@app.delete("/api/clips")
def delete_all_clips(request: Request, delete_cache: int = Query(default=0)):
    user = _require_user(request)
    freed = 0
    deleted_groups = 0
    video_ids = set()

    if JOBS_DIR.is_dir():
        for job_dir in list(JOBS_DIR.iterdir()):
            if not job_dir.is_dir():
                continue
            meta_file = job_dir / "job_meta.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not _can_access_group(user, meta):
                    continue
                if meta.get("video_id"):
                    video_ids.add(meta["video_id"])
            elif user["role"] != "admin":
                continue

            for f in job_dir.rglob("*"):
                if f.is_file():
                    try:
                        freed += f.stat().st_size
                    except OSError:
                        pass
            shutil.rmtree(job_dir, ignore_errors=True)
            deleted_groups += 1

    if user["role"] == "admin":
        for res_file in list(OUTPUT_DIR.glob("result_*.json")):
            vid = res_file.stem.replace("result_", "", 1)
            if vid:
                video_ids.add(vid)
            try:
                raw = json.loads(res_file.read_text(encoding="utf-8"))
                for s in raw.get("shorts", []):
                    freed += _unlink_clip_files(s.get("clip_url"), s.get("subtitle_path"))
                freed += res_file.stat().st_size
                res_file.unlink(missing_ok=True)
                deleted_groups += 1
            except Exception:
                pass

        if delete_cache:
            for vid in video_ids:
                freed += _unlink_video_cache(vid)

    return {"deleted_groups": deleted_groups, "freed_bytes": freed}


@app.get("/media/{rel_path:path}")
def serve_media(rel_path: str, request: Request, download: int = Query(default=0)):
    _require_user(request)
    target = (OUTPUT_DIR / rel_path).resolve()
    try:
        target.relative_to(OUTPUT_DIR)
    except ValueError:
        raise HTTPException(status_code=403, detail="Akses ditolak")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File tidak ditemukan")

    media_type = "video/mp4" if target.suffix.lower() == ".mp4" else "text/plain; charset=utf-8"
    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
    return FileResponse(path=str(target), media_type=media_type, headers=headers)


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    print(f"\n  dspaceklip berjalan di: http://{host}:{port}\n", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="info")
