"""SQLite database for dspaceklip email + Google (Gmail) authentication, credits, and top-up workflow.

Roles:
  - 'user'  : Identified by canonical email (and Google sub when signed in via Gmail).
              Gets strictly ONE free trial per canonical email / Google account
              (forced 'dspaceklip' watermark) + prepaid credits.
  - 'admin' : Manages users, grants/deducts credits per user, approves top-up orders,
              and has unlimited studio access.

Anti-abuse protection for the 1x free trial:
  - Gmail dot-variants and '+alias' suffixes (e.g. a.b+1@gmail.com -> ab@gmail.com)
    are canonicalized to the same canonical_email.
  - Once used, (canonical_email, google_sub) is recorded in `used_free_trials`,
    so deleting or re-registering cannot farm extra free trials.
"""
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import LOCAL_OUTPUT_DIR

DB_PATH = Path(LOCAL_OUTPUT_DIR).resolve() / "dspaceklip.db"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days

CREDIT_COST_720P = 10
CREDIT_COST_1080P = 12
INVOICE_TAX_RATE = 11  # PPN 11%


def calculate_invoice_amounts(subtotal_idr: int) -> Tuple[int, int, int]:
    """Return (subtotal_idr, tax_idr, total_idr) with 11% PPN."""
    subtotal = max(0, int(subtotal_idr))
    tax = int(round(subtotal * INVOICE_TAX_RATE / 100.0))
    return subtotal, tax, subtotal + tax

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

CREDIT_PACKAGES: List[Dict[str, Any]] = [
    {
        "id": "orbit",
        "name": "Paket Orbit",
        "short_name": "Orbit",
        "credits": 100,
        "price_idr": 19000,
        "original_price_idr": 19000,
        "discount_pct": 0,
        "videos": 10,
        "clips": 30,
        "per_clip_idr": 633,
        "badge": "Mulai Hemat",
        "features": [
            "100 kredit (tidak hangus)",
            "Akumulasi 10 video = 30 klip viral",
            "Tanpa watermark dspaceklip",
            "Semua 10 template subtitle & 8 judul",
        ],
    },
    {
        "id": "nova",
        "name": "Paket Nova",
        "short_name": "Nova",
        "credits": 300,
        "price_idr": 49000,
        "original_price_idr": 57000,
        "discount_pct": 14,
        "videos": 30,
        "clips": 90,
        "per_clip_idr": 544,
        "badge": "Paling Populer",
        "popular": True,
        "features": [
            "300 kredit (tidak hangus)",
            "Akumulasi 30 video = 90 klip viral",
            "Tanpa watermark + bebas watermark sendiri",
            "Dukungan 1080p Full HD & Instruksi AI",
        ],
    },
    {
        "id": "nebula",
        "name": "Paket Nebula",
        "short_name": "Nebula",
        "credits": 750,
        "price_idr": 99000,
        "original_price_idr": 142500,
        "discount_pct": 30,
        "videos": 75,
        "clips": 225,
        "per_clip_idr": 440,
        "badge": "Kreator Rutin",
        "features": [
            "750 kredit (tidak hangus)",
            "Akumulasi 75 video = 225 klip viral",
            "Tanpa watermark + semua fitur penuh",
            "Biaya efektif hanya ~Rp440 per klip",
        ],
    },
    {
        "id": "supernova",
        "name": "Paket Supernova",
        "short_name": "Supernova",
        "credits": 1800,
        "price_idr": 199000,
        "original_price_idr": 342000,
        "discount_pct": 42,
        "videos": 180,
        "clips": 540,
        "per_clip_idr": 368,
        "badge": "Termurah per klip",
        "best_value": True,
        "features": [
            "1.800 kredit (tidak hangus)",
            "Akumulasi 180 video = 540 klip viral",
            "Tanpa watermark + prioritas penuh",
            "Cocok tim clipper & agensi konten",
        ],
    },
]

_PACKAGE_MAP = {p["id"]: p for p in CREDIT_PACKAGES}
_LEGACY_PACKAGE_ALIASES = {
    "lite": "orbit",
    "creator": "nova",
    "pro": "nebula",
    "agency": "supernova",
}
_db_lock = threading.RLock()


def normalize_email(raw_email: str) -> Tuple[str, str]:
    """Validate an email and return (clean_email, canonical_email).

    Canonicalization collapses Gmail dot-variants and '+tag' aliases so one Gmail
    mailbox cannot claim multiple 1x free trials.
    """
    cleaned = (raw_email or "").strip().lower()
    if not _EMAIL_RE.fullmatch(cleaned) or len(cleaned) > 120:
        raise ValueError("Masukkan alamat email yang valid (contoh: nama@gmail.com).")
    local, domain = cleaned.split("@", 1)
    if domain in ("gmail.com", "googlemail.com"):
        local_canon = local.split("+", 1)[0].replace(".", "")
        canon = f"{local_canon}@gmail.com"
    else:
        local_canon = local.split("+", 1)[0]
        canon = f"{local_canon}@{domain}"
    return cleaned, canon


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    try:
        salt, expected_hex = stored.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return hmac.compare_digest(dk.hex(), expected_hex)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _row_to_user(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    email = row["email"] if "email" in keys and row["email"] else f"{row['username']}@dspaceklip.id"
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "email": email,
        "display_name": row["display_name"],
        "role": row["role"],
        "auth_provider": row["auth_provider"] if "auth_provider" in keys and row["auth_provider"] else "email",
        "avatar_url": row["avatar_url"] if "avatar_url" in keys and row["avatar_url"] else "",
        "credits": int(row["credits"]),
        "free_trials_remaining": int(row["free_trials_remaining"]),
        "total_clips_generated": int(row["total_clips_generated"]),
        "created_at": row["created_at"],
    }


def _has_used_free_trial(conn: sqlite3.Connection, canon_email: str, google_sub: Optional[str] = None) -> bool:
    if conn.execute(
        "SELECT 1 FROM used_free_trials WHERE canonical_email = ?",
        (canon_email,),
    ).fetchone():
        return True
    if google_sub:
        if conn.execute(
            "SELECT 1 FROM used_free_trials WHERE google_sub = ?",
            (google_sub,),
        ).fetchone():
            return True
    return False


def _unique_username_from_email(conn: sqlite3.Connection, email: str) -> str:
    base = re.sub(r"[^a-z0-9_]", "", email.split("@", 1)[0].lower())[:20] or "user"
    cand = base
    suffix = 1
    while conn.execute("SELECT 1 FROM users WHERE username = ?", (cand,)).fetchone():
        cand = f"{base}{suffix}"
        suffix += 1
    return cand


def init_db() -> None:
    """Create/migrate tables and seed default email-based admin & user accounts."""
    with _db_lock:
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    email TEXT UNIQUE COLLATE NOCASE,
                    canonical_email TEXT UNIQUE COLLATE NOCASE,
                    google_sub TEXT UNIQUE,
                    avatar_url TEXT DEFAULT '',
                    auth_provider TEXT NOT NULL DEFAULT 'email',
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL CHECK(role IN ('user', 'admin')),
                    credits INTEGER NOT NULL DEFAULT 0,
                    free_trials_remaining INTEGER NOT NULL DEFAULT 1,
                    total_clips_generated INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS used_free_trials (
                    canonical_email TEXT PRIMARY KEY COLLATE NOCASE,
                    google_sub TEXT,
                    used_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS credit_transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    delta_credits INTEGER NOT NULL DEFAULT 0,
                    delta_trial INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL,
                    job_id TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS topup_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    package_id TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    credits INTEGER NOT NULL,
                    price_idr INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected')),
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT,
                    reviewed_by INTEGER,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS qris_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL,
                    package_id TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    credits INTEGER NOT NULL,
                    amount_idr INTEGER NOT NULL,
                    provider TEXT NOT NULL CHECK(provider IN ('midtrans_sandbox', 'midtrans_prod', 'simulation')),
                    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'paid', 'expired', 'failed', 'cancelled')),
                    qr_string TEXT DEFAULT '',
                    qr_image_url TEXT DEFAULT '',
                    gateway_transaction_id TEXT DEFAULT '',
                    gateway_status TEXT DEFAULT 'pending',
                    expires_at REAL NOT NULL,
                    paid_at TEXT,
                    credited INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                """
            )

            # Safe migration for existing DB created before email/Google columns existed.
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "email" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN email TEXT")
            if "canonical_email" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN canonical_email TEXT")
            if "google_sub" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN google_sub TEXT")
            if "avatar_url" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN avatar_url TEXT DEFAULT ''")
            if "auth_provider" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN auth_provider TEXT NOT NULL DEFAULT 'email'")

            qcols = {row["name"] for row in conn.execute("PRAGMA table_info(qris_orders)").fetchall()}
            if "checkout_type" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN checkout_type TEXT NOT NULL DEFAULT 'qris'")
            if "snap_token" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN snap_token TEXT DEFAULT ''")
            if "snap_redirect_url" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN snap_redirect_url TEXT DEFAULT ''")
            if "invoice_number" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN invoice_number TEXT DEFAULT ''")
            if "subtotal_idr" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN subtotal_idr INTEGER NOT NULL DEFAULT 0")
            if "tax_idr" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN tax_idr INTEGER NOT NULL DEFAULT 0")
            if "tax_rate" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN tax_rate INTEGER NOT NULL DEFAULT 11")
            if "payment_method" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN payment_method TEXT DEFAULT 'qris'")
            if "payment_label" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN payment_label TEXT DEFAULT 'QRIS'")
            if "va_bank" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN va_bank TEXT DEFAULT ''")
            if "va_number" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN va_number TEXT DEFAULT ''")
            if "biller_code" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN biller_code TEXT DEFAULT ''")
            if "deeplink_url" not in qcols:
                conn.execute("ALTER TABLE qris_orders ADD COLUMN deeplink_url TEXT DEFAULT ''")

            # Backfill any rows missing email / canonical_email.
            missing_rows = conn.execute(
                "SELECT id, username, email FROM users WHERE email IS NULL OR email = '' OR canonical_email IS NULL OR canonical_email = ''"
            ).fetchall()
            for r in missing_rows:
                raw_email = r["email"] if r["email"] else f"{r['username']}@dspaceklip.id"
                try:
                    clean_em, canon_em = normalize_email(raw_email)
                except ValueError:
                    clean_em = f"{r['username']}@dspaceklip.id".lower()
                    canon_em = clean_em
                conn.execute(
                    "UPDATE users SET email = ?, canonical_email = ? WHERE id = ?",
                    (clean_em, canon_em, r["id"]),
                )

            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_canonical_email ON users(canonical_email)")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub ON users(google_sub) WHERE google_sub IS NOT NULL")

            now = _now_iso()
            # Seed default admin account
            if not conn.execute(
                "SELECT id FROM users WHERE canonical_email = ? OR username = ?",
                ("admin@dspaceklip.id", "admin"),
            ).fetchone():
                conn.execute(
                    """
                    INSERT INTO users (username, email, canonical_email, auth_provider, display_name, password_hash, role, credits, free_trials_remaining, created_at)
                    VALUES ('admin', 'admin@dspaceklip.id', 'admin@dspaceklip.id', 'email', 'Admin dspaceklip', ?, 'admin', 9999, 0, ?)
                    """,
                    (hash_password("admin123"), now),
                )
            # Seed default demo user account
            if not conn.execute(
                "SELECT id FROM users WHERE canonical_email = ? OR username = ?",
                ("user@dspaceklip.id", "user"),
            ).fetchone():
                conn.execute(
                    """
                    INSERT INTO users (username, email, canonical_email, auth_provider, display_name, password_hash, role, credits, free_trials_remaining, created_at)
                    VALUES ('user', 'user@dspaceklip.id', 'user@dspaceklip.id', 'email', 'User Demo', ?, 'user', 0, 1, ?)
                    """,
                    (hash_password("user123"), now),
                )
            conn.commit()
        finally:
            conn.close()


def create_user(email: str, display_name: str, password: str) -> Dict[str, Any]:
    """Register a new email-based 'user' account (strictly 1 free trial per canonical email)."""
    clean_email, canon_email = normalize_email(email)
    if len(password or "") < 4:
        raise ValueError("Password minimal 4 karakter.")
    clean_name = (display_name or clean_email.split("@", 1)[0]).strip()[:40] or "User"

    with _db_lock:
        conn = _connect()
        try:
            exists = conn.execute(
                "SELECT id FROM users WHERE canonical_email = ? OR email = ?",
                (canon_email, clean_email),
            ).fetchone()
            if exists:
                raise ValueError(
                    f"Email '{clean_email}' (atau alias Gmail-nya) sudah terdaftar. Silakan langsung masuk."
                )

            already_used_trial = _has_used_free_trial(conn, canon_email)
            initial_trials = 0 if already_used_trial else 1
            username = _unique_username_from_email(conn, clean_email)
            now = _now_iso()
            cur = conn.execute(
                """
                INSERT INTO users (username, email, canonical_email, auth_provider, display_name, password_hash, role, credits, free_trials_remaining, created_at)
                VALUES (?, ?, ?, 'email', ?, ?, 'user', 0, ?, ?)
                """,
                (username, clean_email, canon_email, clean_name, hash_password(password), initial_trials, now),
            )
            uid = cur.lastrowid
            if initial_trials > 0:
                conn.execute(
                    """
                    INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, created_at)
                    VALUES (?, 0, 1, 'Bonus daftar email baru: 1x buat klip gratis (watermark dspaceklip)', ?)
                    """,
                    (uid, now),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            return _row_to_user(row)
        finally:
            conn.close()


def upsert_google_user(
    google_sub: str,
    email: str,
    display_name: str = "",
    avatar_url: str = "",
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Sign in or create a user from a verified Google (Gmail) ID token.

    Enforces strictly 1 free trial per canonical email & Google sub so switching
    between email login and Google login (or Gmail aliases) never grants extra trials.
    """
    clean_email, canon_email = normalize_email(email)
    clean_name = (display_name or clean_email.split("@", 1)[0]).strip()[:40] or "User"
    clean_avatar = (avatar_url or "").strip()[:300]

    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE google_sub = ? OR canonical_email = ? OR email = ?",
                (google_sub, canon_email, clean_email),
            ).fetchone()

            if row:
                new_role = "admin" if (is_admin or row["role"] == "admin") else "user"
                conn.execute(
                    """
                    UPDATE users
                    SET google_sub = COALESCE(google_sub, ?),
                        email = ?,
                        canonical_email = ?,
                        display_name = CASE WHEN display_name = '' THEN ? ELSE display_name END,
                        avatar_url = CASE WHEN ? != '' THEN ? ELSE avatar_url END,
                        auth_provider = 'google',
                        role = ?
                    WHERE id = ?
                    """,
                    (google_sub, clean_email, canon_email, clean_name, clean_avatar, clean_avatar, new_role, row["id"]),
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
                return _row_to_user(updated)

            # Brand-new Gmail user
            already_used_trial = _has_used_free_trial(conn, canon_email, google_sub)
            role = "admin" if is_admin else "user"
            initial_trials = 0 if (role == "admin" or already_used_trial) else 1
            initial_credits = 9999 if role == "admin" else 0
            username = _unique_username_from_email(conn, clean_email)
            now = _now_iso()
            cur = conn.execute(
                """
                INSERT INTO users (username, email, canonical_email, google_sub, avatar_url, auth_provider, display_name, password_hash, role, credits, free_trials_remaining, created_at)
                VALUES (?, ?, ?, ?, ?, 'google', ?, '', ?, ?, ?, ?)
                """,
                (
                    username,
                    clean_email,
                    canon_email,
                    google_sub,
                    clean_avatar,
                    clean_name,
                    role,
                    initial_credits,
                    initial_trials,
                    now,
                ),
            )
            uid = cur.lastrowid
            if initial_trials > 0:
                conn.execute(
                    """
                    INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, created_at)
                    VALUES (?, 0, 1, 'Bonus login Gmail baru: 1x buat klip gratis (watermark dspaceklip)', ?)
                    """,
                    (uid, now),
                )
            conn.commit()
            created = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            return _row_to_user(created)
        finally:
            conn.close()


def authenticate_user(email_or_user: str, password: str) -> Optional[Dict[str, Any]]:
    raw = (email_or_user or "").strip().lower()
    if not raw or not password:
        return None
    canon = None
    if "@" in raw:
        try:
            _, canon = normalize_email(raw)
        except ValueError:
            canon = raw

    with _db_lock:
        conn = _connect()
        try:
            if canon:
                row = conn.execute(
                    "SELECT * FROM users WHERE canonical_email = ? OR email = ?",
                    (canon, raw),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM users WHERE username = ?", (raw,)).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                return None
            return _row_to_user(row)
        finally:
            conn.close()


def create_session(user_id: int) -> str:
    token = secrets.token_hex(32)
    expires_at = time.time() + SESSION_TTL_SECONDS
    with _db_lock:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO sessions (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (token, user_id, expires_at, _now_iso()),
            )
            conn.commit()
        finally:
            conn.close()
    return token


def delete_session(token: str) -> None:
    if not token:
        return
    with _db_lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
        finally:
            conn.close()


def get_user_by_session(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute(
                """
                SELECT u.*, s.expires_at
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if not row:
                return None
            if float(row["expires_at"]) < time.time():
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
                return None
            return _row_to_user(row)
        finally:
            conn.close()


def get_user_by_id(user_id: int) -> Optional[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return _row_to_user(row) if row else None
        finally:
            conn.close()


def clip_credit_cost(download_format: str = "720") -> int:
    return CREDIT_COST_1080P if str(download_format) == "1080" else CREDIT_COST_720P


def charge_for_clip_job(user_id: int, download_format: str, job_id: str) -> Tuple[str, int, bool]:
    """Atomically charge a user for running 'Buat 3 Klip Sekarang'."""
    cost = clip_credit_cost(download_format)
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise PermissionError("Akun tidak ditemukan.")

            role = row["role"]
            credits = int(row["credits"])
            trials = int(row["free_trials_remaining"])
            canon_email = row["canonical_email"] or row["email"] or f"{row['username']}@dspaceklip.id"
            google_sub = row["google_sub"]
            now = _now_iso()

            if role == "admin":
                conn.execute(
                    "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, job_id, created_at) VALUES (?, 0, 0, ?, ?, ?)",
                    (user_id, f"Buat 3 Klip ({download_format}p) — Akses Admin", job_id, now),
                )
                conn.commit()
                return ("admin", 0, False)

            if credits >= cost:
                conn.execute("UPDATE users SET credits = credits - ? WHERE id = ?", (cost, user_id))
                conn.execute(
                    "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, job_id, created_at) VALUES (?, ?, 0, ?, ?, ?)",
                    (user_id, -cost, f"Buat 3 Klip ({download_format}p)", job_id, now),
                )
                conn.commit()
                return ("credits", cost, False)

            if trials > 0 and not _has_used_free_trial(conn, canon_email, google_sub):
                conn.execute(
                    "UPDATE users SET free_trials_remaining = free_trials_remaining - 1 WHERE id = ?",
                    (user_id,),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO used_free_trials (canonical_email, google_sub, used_at)
                    VALUES (?, ?, ?)
                    """,
                    (canon_email, google_sub, now),
                )
                conn.execute(
                    "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, job_id, created_at) VALUES (?, 0, -1, ?, ?, ?)",
                    (user_id, "Uji Coba Gratis 1x (3 Klip + Watermark dspaceklip)", job_id, now),
                )
                conn.commit()
                return ("free_trial", 0, True)

            if trials > 0:
                # Sync stale flag if canonical email already used free trial before
                conn.execute("UPDATE users SET free_trials_remaining = 0 WHERE id = ?", (user_id,))
                conn.commit()

            raise PermissionError(
                f"Kredit tidak cukup (butuh {cost} kredit, saldo kamu {credits} kredit dan jatah gratis 1x untuk email ini sudah terpakai). Silakan Top Up kredit terlebih dahulu."
            )
        finally:
            conn.close()


def refund_clip_job(user_id: int, billing_mode: str, credits_charged: int, job_id: str) -> None:
    """Refund credits or free trial automatically if a render job fails."""
    if billing_mode == "admin":
        return
    with _db_lock:
        conn = _connect()
        try:
            now = _now_iso()
            if billing_mode == "credits" and credits_charged > 0:
                conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (credits_charged, user_id))
                conn.execute(
                    "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, job_id, created_at) VALUES (?, ?, 0, ?, ?, ?)",
                    (user_id, credits_charged, "Refund otomatis (proses gagal)", job_id, now),
                )
            elif billing_mode == "free_trial":
                row = conn.execute("SELECT canonical_email FROM users WHERE id = ?", (user_id,)).fetchone()
                conn.execute("UPDATE users SET free_trials_remaining = free_trials_remaining + 1 WHERE id = ?", (user_id,))
                if row and row["canonical_email"]:
                    conn.execute("DELETE FROM used_free_trials WHERE canonical_email = ?", (row["canonical_email"],))
                conn.execute(
                    "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, job_id, created_at) VALUES (?, 0, 1, ?, ?, ?)",
                    (user_id, "Refund otomatis jatah gratis 1x (proses gagal)", job_id, now),
                )
            conn.commit()
        finally:
            conn.close()


def increment_user_clips(user_id: int, count: int) -> None:
    if count <= 0:
        return
    with _db_lock:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE users SET total_clips_generated = total_clips_generated + ? WHERE id = ?",
                (count, user_id),
            )
            conn.commit()
        finally:
            conn.close()


def list_user_transactions(user_id: int, limit: int = 25) -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT id, delta_credits, delta_trial, reason, job_id, created_at
                FROM credit_transactions
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def create_topup_request(user_id: int, package_id: str, note: str = "") -> Dict[str, Any]:
    pkg = get_package_by_id(package_id)
    with _db_lock:
        conn = _connect()
        try:
            now = _now_iso()
            cur = conn.execute(
                """
                INSERT INTO topup_requests (user_id, package_id, package_name, credits, price_idr, status, note, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (user_id, pkg["id"], pkg["name"], pkg["credits"], pkg["price_idr"], (note or "").strip()[:160], now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM topup_requests WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)
        finally:
            conn.close()


def list_user_topups(user_id: int, limit: int = 15) -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM topup_requests WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


# ---------- Admin Operations ----------
def admin_list_users() -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM users ORDER BY CASE role WHEN 'admin' THEN 0 ELSE 1 END, id ASC").fetchall()
            return [_row_to_user(r) for r in rows]
        finally:
            conn.close()


def admin_adjust_credits(target_user_id: int, delta_credits: int, reason: str = "") -> Dict[str, Any]:
    if delta_credits == 0:
        raise ValueError("Jumlah perubahan kredit tidak boleh 0.")
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
            if not row:
                raise ValueError("User tidak ditemukan.")
            new_balance = max(0, int(row["credits"]) + int(delta_credits))
            actual_delta = new_balance - int(row["credits"])
            conn.execute("UPDATE users SET credits = ? WHERE id = ?", (new_balance, target_user_id))
            label = (reason or "").strip() or (
                f"Pemberian kredit oleh Admin (+{actual_delta})"
                if actual_delta > 0
                else f"Penyesuaian kredit oleh Admin ({actual_delta})"
            )
            conn.execute(
                "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, created_at) VALUES (?, ?, 0, ?, ?)",
                (target_user_id, actual_delta, label, _now_iso()),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM users WHERE id = ?", (target_user_id,)).fetchone()
            return _row_to_user(updated)
        finally:
            conn.close()


def admin_list_topups(limit: int = 50) -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT t.*, u.username, u.email, u.display_name
                FROM topup_requests t
                JOIN users u ON u.id = t.user_id
                ORDER BY CASE t.status WHEN 'pending' THEN 0 ELSE 1 END, t.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def admin_review_topup(topup_id: int, approve: bool, admin_id: int) -> Dict[str, Any]:
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM topup_requests WHERE id = ?", (topup_id,)).fetchone()
            if not row:
                raise ValueError("Permintaan top-up tidak ditemukan.")
            if row["status"] != "pending":
                raise ValueError(f"Permintaan ini sudah berstatus '{row['status']}'.")
            now = _now_iso()
            new_status = "approved" if approve else "rejected"
            conn.execute(
                "UPDATE topup_requests SET status = ?, reviewed_at = ?, reviewed_by = ? WHERE id = ?",
                (new_status, now, admin_id, topup_id),
            )
            if approve:
                credits = int(row["credits"])
                uid = int(row["user_id"])
                conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (credits, uid))
                conn.execute(
                    "INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, created_at) VALUES (?, ?, 0, ?, ?)",
                    (uid, credits, f"Top Up {row['package_name']} disetujui (+{credits} kredit)", now),
                )
            conn.commit()
            updated = conn.execute(
                """
                SELECT t.*, u.username, u.email, u.display_name
                FROM topup_requests t
                JOIN users u ON u.id = t.user_id
                WHERE t.id = ?
                """,
                (topup_id,),
            ).fetchone()
            return dict(updated)
        finally:
            conn.close()


# ---------- QRIS / Invoice Automatic Payment Orders ----------
def get_package_by_id(package_id: str) -> Dict[str, Any]:
    key = (package_id or "").strip().lower()
    key = _LEGACY_PACKAGE_ALIASES.get(key, key)
    pkg = _PACKAGE_MAP.get(key)
    if not pkg:
        raise ValueError("Paket kredit tidak valid.")
    out = dict(pkg)
    subtotal, tax, total = calculate_invoice_amounts(out["price_idr"])
    out["subtotal_idr"] = subtotal
    out["tax_rate"] = INVOICE_TAX_RATE
    out["tax_idr"] = tax
    out["total_idr"] = total
    return out


def list_packages_with_tax() -> List[Dict[str, Any]]:
    return [get_package_by_id(p["id"]) for p in CREDIT_PACKAGES]


def _row_to_qris_order(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["id"] = int(d["id"])
    d["user_id"] = int(d["user_id"])
    d["credits"] = int(d["credits"])
    d["amount_idr"] = int(d["amount_idr"])
    sub = int(d.get("subtotal_idr") or 0)
    tax = int(d.get("tax_idr") or 0)
    if sub <= 0:
        sub = d["amount_idr"]
    d["subtotal_idr"] = sub
    d["tax_idr"] = tax
    d["tax_rate"] = int(d.get("tax_rate") or INVOICE_TAX_RATE)
    d["invoice_number"] = d.get("invoice_number") or f"INV-{d['order_id']}"
    d["payment_method"] = d.get("payment_method") or "qris"
    d["payment_label"] = d.get("payment_label") or "QRIS"
    d["va_bank"] = d.get("va_bank") or ""
    d["va_number"] = d.get("va_number") or ""
    d["biller_code"] = d.get("biller_code") or ""
    d["deeplink_url"] = d.get("deeplink_url") or ""
    d["expires_at"] = float(d["expires_at"])
    d["credited"] = bool(d["credited"])
    d["checkout_type"] = d.get("checkout_type") or "qris"
    d["snap_token"] = d.get("snap_token") or ""
    d["snap_redirect_url"] = d.get("snap_redirect_url") or ""
    return d


def create_qris_order(
    order_id: str,
    user_id: int,
    package_id: str,
    provider: str,
    qr_string: str,
    qr_image_url: str,
    gateway_transaction_id: str,
    expires_at: float,
    checkout_type: str = "qris",
    snap_token: str = "",
    snap_redirect_url: str = "",
    invoice_number: str = "",
    subtotal_idr: Optional[int] = None,
    tax_idr: Optional[int] = None,
    amount_idr: Optional[int] = None,
    payment_method: str = "qris",
    payment_label: str = "QRIS",
    va_bank: str = "",
    va_number: str = "",
    biller_code: str = "",
    deeplink_url: str = "",
) -> Dict[str, Any]:
    pkg = get_package_by_id(package_id)
    sub_val = pkg["subtotal_idr"] if subtotal_idr is None else int(subtotal_idr)
    tax_val = pkg["tax_idr"] if tax_idr is None else int(tax_idr)
    tot_val = (sub_val + tax_val) if amount_idr is None else int(amount_idr)
    inv_no = (invoice_number or f"INV-{order_id}").strip()

    with _db_lock:
        conn = _connect()
        try:
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO qris_orders (
                    order_id, user_id, package_id, package_name, credits, amount_idr,
                    subtotal_idr, tax_idr, tax_rate, invoice_number,
                    payment_method, payment_label, va_bank, va_number, biller_code, deeplink_url,
                    provider, status, qr_string, qr_image_url, gateway_transaction_id,
                    gateway_status, expires_at, credited, checkout_type, snap_token,
                    snap_redirect_url, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, 'pending', ?, 0, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    user_id,
                    pkg["id"],
                    pkg["name"],
                    pkg["credits"],
                    tot_val,
                    sub_val,
                    tax_val,
                    INVOICE_TAX_RATE,
                    inv_no,
                    payment_method or "qris",
                    payment_label or "QRIS",
                    va_bank or "",
                    va_number or "",
                    biller_code or "",
                    deeplink_url or "",
                    provider,
                    qr_string or "",
                    qr_image_url or "",
                    gateway_transaction_id or "",
                    float(expires_at),
                    checkout_type or "qris",
                    snap_token or "",
                    snap_redirect_url or "",
                    now,
                ),
            )
            conn.commit()
            row = conn.execute(
                """
                SELECT q.*, u.username, u.email, u.display_name
                FROM qris_orders q
                JOIN users u ON u.id = q.user_id
                WHERE q.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            return _row_to_qris_order(row)
        finally:
            conn.close()


def get_qris_order(order_id: str) -> Optional[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute(
                """
                SELECT q.*, u.username, u.email, u.display_name
                FROM qris_orders q
                JOIN users u ON u.id = q.user_id
                WHERE q.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            return _row_to_qris_order(row) if row else None
        finally:
            conn.close()


def settle_qris_order(
    order_id: str,
    gateway_status: str = "settlement",
    gateway_transaction_id: str = "",
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Atomically and idempotently mark a QRIS order paid and grant its credits.

    Returns (order_dict, newly_credited). Safe to call concurrently from webhook + polling.
    """
    with _db_lock:
        conn = _connect()
        try:
            now = _now_iso()
            row = conn.execute("SELECT * FROM qris_orders WHERE order_id = ?", (order_id,)).fetchone()
            if not row:
                return None, False

            cur = conn.execute(
                """
                UPDATE qris_orders
                SET status = 'paid',
                    gateway_status = ?,
                    gateway_transaction_id = CASE WHEN ? != '' THEN ? ELSE gateway_transaction_id END,
                    paid_at = COALESCE(paid_at, ?),
                    credited = 1
                WHERE order_id = ? AND credited = 0
                """,
                (gateway_status or "settlement", gateway_transaction_id or "", gateway_transaction_id or "", now, order_id),
            )
            newly_credited = cur.rowcount == 1
            if newly_credited:
                uid = int(row["user_id"])
                credits = int(row["credits"])
                prov_label = "Simulasi QRIS" if row["provider"] == "simulation" else "QRIS Midtrans"
                conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (credits, uid))
                conn.execute(
                    """
                    INSERT INTO credit_transactions (user_id, delta_credits, delta_trial, reason, job_id, created_at)
                    VALUES (?, ?, 0, ?, ?, ?)
                    """,
                    (
                        uid,
                        credits,
                        f"Pembayaran {prov_label} otomatis — {row['package_name']} (+{credits} kredit)",
                        order_id,
                        now,
                    ),
                )
            conn.commit()
            updated = conn.execute(
                """
                SELECT q.*, u.username, u.email, u.display_name
                FROM qris_orders q
                JOIN users u ON u.id = q.user_id
                WHERE q.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            return (_row_to_qris_order(updated) if updated else None), newly_credited
        finally:
            conn.close()


def update_qris_order_status(order_id: str, new_status: str, gateway_status: str = "") -> Optional[Dict[str, Any]]:
    if new_status not in ("pending", "expired", "failed", "cancelled"):
        raise ValueError("Status QRIS tidak valid.")
    with _db_lock:
        conn = _connect()
        try:
            conn.execute(
                """
                UPDATE qris_orders
                SET status = ?,
                    gateway_status = CASE WHEN ? != '' THEN ? ELSE gateway_status END
                WHERE order_id = ? AND credited = 0 AND status != 'paid'
                """,
                (new_status, gateway_status or "", gateway_status or "", order_id),
            )
            conn.commit()
            row = conn.execute(
                """
                SELECT q.*, u.username, u.email, u.display_name
                FROM qris_orders q
                JOIN users u ON u.id = q.user_id
                WHERE q.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            return _row_to_qris_order(row) if row else None
        finally:
            conn.close()


def list_user_qris_orders(user_id: int, limit: int = 15) -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT q.*, u.username, u.email, u.display_name
                FROM qris_orders q
                JOIN users u ON u.id = q.user_id
                WHERE q.user_id = ?
                ORDER BY q.id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
            return [_row_to_qris_order(r) for r in rows]
        finally:
            conn.close()


def admin_list_qris_orders(limit: int = 50) -> List[Dict[str, Any]]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT q.*, u.username, u.email, u.display_name
                FROM qris_orders q
                JOIN users u ON u.id = q.user_id
                ORDER BY q.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [_row_to_qris_order(r) for r in rows]
        finally:
            conn.close()
