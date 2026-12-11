"""Direct Payment + Invoice (incl. 11% PPN) Gateway integration for dspaceklip.

Supports:
  1. Midtrans Mode (Production or Sandbox when `MIDTRANS_SERVER_KEY` is set):
     - Automatically adds 11% PPN (`subtotal_idr + tax_idr = total_idr`) and sends
       itemized line items (`Paket` + `PPN 11%`) to Midtrans.
     - Directly charges the user's selected method via Midtrans Core API whenever
       activated on the merchant account:
         * QRIS (`qris` / `gopay` / `airpay shopee`) -> direct scannable QRIS + Invoice
         * Bank Transfer VA (`bca_va`, `bri_va`, `bni_va`, `permata_va`, `mandiri_va`) -> direct VA / Bill Key + Invoice
         * E-wallet (`gopay`, `shopeepay`) -> direct QR / deeplink + Invoice
     - If a specific Core API channel returns `402` (not yet activated on Core API)
       or the user selects "Metode lain", seamlessly falls back to Midtrans Snap
       (`enabled_payments` tailored to the chosen method) which launches directly
       without an extra "Snap Checkout" intermediary card, followed by the full Invoice.
     - Both Core API & Snap share `GET /v2/{order_id}/status` polling and SHA-512
       webhook verification so credits always land automatically and idempotently.
  2. Local Simulation Mode (`simulation`):
     - Automatically active when `MIDTRANS_SERVER_KEY` is empty.
     - Generates crisp scannable QRIS PNG or demo Virtual Account numbers with
       the exact 11% PPN invoice total for instant local testing.
"""
import base64
import hashlib
import hmac
import io
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

import requests

from .config import (
    MIDTRANS_CHECKOUT_MODE,
    MIDTRANS_CLIENT_KEY,
    MIDTRANS_IS_PRODUCTION,
    MIDTRANS_SERVER_KEY,
    QRIS_EXPIRY_MINUTES,
    midtrans_configured,
)
from .db import INVOICE_TAX_RATE, calculate_invoice_amounts

PAYMENT_LABELS: Dict[str, str] = {
    "qris": "QRIS",
    "bca_va": "BCA Virtual Account",
    "mandiri_va": "Mandiri Virtual Account",
    "bri_va": "BRI Virtual Account",
    "bni_va": "BNI Virtual Account",
    "permata_va": "Permata Virtual Account",
    "gopay": "GoPay",
    "shopeepay": "ShopeePay",
    "all": "Metode Pembayaran Lain",
}

SNAP_METHOD_MAP: Dict[str, Optional[List[str]]] = {
    "qris": ["other_qris", "gopay", "shopeepay"],
    "bca_va": ["bca_va"],
    "mandiri_va": ["echannel"],
    "bri_va": ["bri_va"],
    "bni_va": ["bni_va"],
    "permata_va": ["permata_va"],
    "gopay": ["gopay"],
    "shopeepay": ["shopeepay"],
    "all": None,
}


def payment_method_label(method: str) -> str:
    return PAYMENT_LABELS.get((method or "qris").strip().lower(), "QRIS")


def get_qris_mode() -> str:
    """Return active payment provider mode: 'midtrans_prod', 'midtrans_sandbox', or 'simulation'."""
    if midtrans_configured():
        return "midtrans_prod" if MIDTRANS_IS_PRODUCTION else "midtrans_sandbox"
    return "simulation"


def midtrans_base_url() -> str:
    return "https://api.midtrans.com" if MIDTRANS_IS_PRODUCTION else "https://api.sandbox.midtrans.com"


def midtrans_snap_base_url() -> str:
    return "https://app.midtrans.com" if MIDTRANS_IS_PRODUCTION else "https://app.sandbox.midtrans.com"


def midtrans_snap_js_url() -> str:
    return f"{midtrans_snap_base_url()}/snap/snap.js"


def get_midtrans_client_key() -> str:
    return MIDTRANS_CLIENT_KEY


def _midtrans_auth_header(server_key: Optional[str] = None) -> Dict[str, str]:
    key = (server_key if server_key is not None else MIDTRANS_SERVER_KEY).strip()
    token = base64.b64encode(f"{key}:".encode("utf-8")).decode("ascii")
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Basic {token}",
    }


def generate_order_id() -> str:
    return f"DK-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"


def generate_invoice_number(order_id: str) -> str:
    return f"INV-{order_id}"


def _tlv(tag: str, value: str) -> str:
    return f"{tag}{len(value):02d}{value}"


def _crc16_ccitt_false(data: str) -> str:
    crc = 0xFFFF
    for b in data.encode("utf-8"):
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def build_demo_qris_string(order_id: str, amount_idr: int) -> str:
    """Build a valid EMVCo TLV + CRC16 QRIS payload string for local simulation."""
    merchant_info = _tlv("00", "ID.CO.DSPACEKLIP.DEMO") + _tlv("01", "936005230000000001") + _tlv("03", "UMI")
    extra_data = _tlv("01", order_id[:25])
    payload = (
        _tlv("00", "01")
        + _tlv("01", "12")
        + _tlv("26", merchant_info)
        + _tlv("52", "5815")
        + _tlv("53", "360")
        + _tlv("54", str(int(amount_idr)))
        + _tlv("58", "ID")
        + _tlv("59", "DSPACEKLIP DEMO")
        + _tlv("60", "JAKARTA")
        + _tlv("62", extra_data)
        + "6304"
    )
    return payload + _crc16_ccitt_false(payload)


def build_qr_data_url(qr_text: str, size_px: int = 320) -> str:
    """Render any QR string into a crisp integer-scaled data:image/png;base64 URL."""
    import cv2  # type: ignore
    from PIL import Image  # type: ignore

    text = (qr_text or "").strip()
    if not text:
        return ""
    encoder = cv2.QRCodeEncoder.create()
    matrix = encoder.encode(text)
    img = Image.fromarray(matrix, mode="L")
    quiet = 4
    padded = Image.new("L", (img.width + quiet * 2, img.height + quiet * 2), 255)
    padded.paste(img, (quiet, quiet))
    module_px = max(4, size_px // padded.width)
    out_dim = padded.width * module_px
    scaled = padded.resize((out_dim, out_dim), Image.Resampling.NEAREST).convert("RGB")
    buf = io.BytesIO()
    scaled.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def map_midtrans_status(transaction_status: str, fraud_status: str = "") -> str:
    """Normalize Midtrans transaction_status into dspaceklip order status."""
    st = (transaction_status or "").strip().lower()
    fraud = (fraud_status or "").strip().lower()
    if st == "settlement":
        return "paid"
    if st == "capture":
        return "paid" if fraud in ("", "accept") else "pending"
    if st == "pending":
        return "pending"
    if st == "expire":
        return "expired"
    if st == "cancel":
        return "cancelled"
    if st in ("deny", "failure"):
        return "failed"
    return "pending"


def _is_channel_not_active(status_code: str, msg: Any) -> bool:
    txt = str(msg or "").lower()
    return str(status_code) == "402" or "channel is not activated" in txt or "not activated" in txt


def _core_api_attempts_for(method: str) -> List[Dict[str, Any]]:
    m = (method or "qris").strip().lower()
    if m == "qris":
        return [
            {"payment_type": "qris", "qris": {"acquirer": "gopay"}},
            {"payment_type": "qris", "qris": {"acquirer": "airpay shopee"}},
            {"payment_type": "gopay", "gopay": {"enable_callback": False}},
        ]
    if m == "bca_va":
        return [{"payment_type": "bank_transfer", "bank_transfer": {"bank": "bca"}}]
    if m == "bri_va":
        return [{"payment_type": "bank_transfer", "bank_transfer": {"bank": "bri"}}]
    if m == "bni_va":
        return [{"payment_type": "bank_transfer", "bank_transfer": {"bank": "bni"}}]
    if m == "permata_va":
        return [{"payment_type": "permata"}]
    if m == "mandiri_va":
        return [{"payment_type": "echannel", "echannel": {"bill_info1": "TopUp Kredit", "bill_info2": "dspaceklip"}}]
    if m == "gopay":
        return [{"payment_type": "gopay", "gopay": {"enable_callback": False}}]
    if m == "shopeepay":
        return [{"payment_type": "shopeepay", "shopeepay": {"callback_url": "https://dspaceklip.id"}}]
    return []


def _parse_core_api_response(
    data: Dict[str, Any],
    order_id: str,
    invoice_number: str,
    subtotal_idr: int,
    tax_idr: int,
    total_idr: int,
    payment_method: str,
    mode: str,
    expires_at: float,
) -> Dict[str, Any]:
    qr_url = ""
    deeplink_url = ""
    for act in data.get("actions") or []:
        name = act.get("name") or ""
        if name in ("generate-qr-code", "generate-qr-code-v2") and act.get("url"):
            qr_url = str(act["url"])
        elif name in ("deeplink-redirect",) and act.get("url"):
            deeplink_url = str(act["url"])

    qr_string = str(data.get("qr_string") or "")
    if not qr_url and qr_string:
        qr_url = build_qr_data_url(qr_string)

    va_bank = ""
    va_number = ""
    biller_code = ""
    if data.get("va_numbers"):
        first_va = data["va_numbers"][0]
        va_bank = str(first_va.get("bank") or "").upper()
        va_number = str(first_va.get("va_number") or "")
    elif data.get("permata_va_number"):
        va_bank = "PERMATA"
        va_number = str(data["permata_va_number"])
    elif data.get("bill_key"):
        va_bank = "MANDIRI"
        biller_code = str(data.get("biller_code") or "70012")
        va_number = str(data["bill_key"])

    checkout_type = "va" if va_number else "qris"
    return {
        "order_id": str(data.get("order_id") or order_id),
        "invoice_number": invoice_number,
        "subtotal_idr": subtotal_idr,
        "tax_idr": tax_idr,
        "amount_idr": total_idr,
        "payment_method": payment_method,
        "payment_label": payment_method_label(payment_method),
        "provider": mode,
        "checkout_type": checkout_type,
        "qr_string": qr_string,
        "qr_image_url": qr_url,
        "va_bank": va_bank,
        "va_number": va_number,
        "biller_code": biller_code,
        "deeplink_url": deeplink_url,
        "snap_token": "",
        "snap_redirect_url": "",
        "gateway_transaction_id": str(data.get("transaction_id") or ""),
        "expires_at": expires_at,
    }


def _try_core_api_method(
    order_id: str,
    invoice_number: str,
    subtotal_idr: int,
    tax_idr: int,
    total_idr: int,
    payment_method: str,
    item_details: List[Dict[str, Any]],
    customer_details: Dict[str, Any],
    expiry_minutes: int,
    mode: str,
    expires_at: float,
) -> Optional[Dict[str, Any]]:
    """Try Midtrans Core API directly for the chosen payment method (QRIS, VA, or E-wallet)."""
    attempts = _core_api_attempts_for(payment_method)
    if not attempts:
        return None
    url = f"{midtrans_base_url()}/v2/charge"
    headers = _midtrans_auth_header()

    for extra in attempts:
        payload = {
            **extra,
            "transaction_details": {"order_id": order_id, "gross_amount": total_idr},
            "item_details": item_details,
            "customer_details": customer_details,
            "custom_expiry": {"expiry_duration": expiry_minutes, "unit": "minute"},
        }
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=15)
            data = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Gagal menghubungi Midtrans API: {exc}") from exc

        status_code = str(data.get("status_code") or resp.status_code)
        if resp.ok and status_code.startswith("2"):
            return _parse_core_api_response(
                data=data,
                order_id=order_id,
                invoice_number=invoice_number,
                subtotal_idr=subtotal_idr,
                tax_idr=tax_idr,
                total_idr=total_idr,
                payment_method=payment_method,
                mode=mode,
                expires_at=expires_at,
            )

        msg = data.get("status_message") or data.get("error_messages") or resp.text[:200]
        if _is_channel_not_active(status_code, msg):
            continue
        raise RuntimeError(f"Midtrans menolak transaksi ({status_code}): {msg}")

    return None


def _try_snap_checkout(
    order_id: str,
    invoice_number: str,
    subtotal_idr: int,
    tax_idr: int,
    total_idr: int,
    item_details: List[Dict[str, Any]],
    customer_details: Dict[str, Any],
    expiry_minutes: int,
    mode: str,
    expires_at: float,
    payment_method: str = "qris",
) -> Dict[str, Any]:
    """Create a Midtrans Snap token filtered directly to the user's selected payment method."""
    url = f"{midtrans_snap_base_url()}/snap/v1/transactions"
    headers = _midtrans_auth_header()

    chosen = (payment_method or "all").strip().lower()
    preferred = SNAP_METHOD_MAP.get(chosen)
    attempts: List[Optional[List[str]]] = [preferred, None] if preferred else [None]

    last_status = 0
    last_err: Any = ""
    for enabled in attempts:
        payload: Dict[str, Any] = {
            "transaction_details": {"order_id": order_id, "gross_amount": total_idr},
            "item_details": item_details,
            "customer_details": customer_details,
            "expiry": {"duration": expiry_minutes, "unit": "minutes"},
        }
        if enabled:
            payload["enabled_payments"] = enabled
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=15)
            data = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Gagal menghubungi Midtrans Snap API: {exc}") from exc

        if resp.ok and data.get("token"):
            return {
                "order_id": order_id,
                "invoice_number": invoice_number,
                "subtotal_idr": subtotal_idr,
                "tax_idr": tax_idr,
                "amount_idr": total_idr,
                "payment_method": chosen,
                "payment_label": payment_method_label(chosen),
                "provider": mode,
                "checkout_type": "snap",
                "qr_string": "",
                "qr_image_url": "",
                "va_bank": "",
                "va_number": "",
                "biller_code": "",
                "deeplink_url": "",
                "snap_token": str(data["token"]),
                "snap_redirect_url": str(data.get("redirect_url") or ""),
                "gateway_transaction_id": "",
                "expires_at": expires_at,
            }
        last_status = resp.status_code
        last_err = data.get("error_messages") or data.get("status_message") or resp.text[:200]
        if enabled is not None and resp.status_code in (400, 402):
            continue
        break

    raise RuntimeError(
        "Midtrans gagal membuat transaksi pembayaran "
        f"(HTTP {last_status}: {last_err}). "
        "Pastikan metode pembayaran sudah aktif di Midtrans Dashboard kamu."
    )


def create_qris_charge(
    pkg: Dict[str, Any],
    user: Dict[str, Any],
    payment_method: str = "qris",
) -> Dict[str, Any]:
    """Create a payment charge (with 11% PPN invoice total) directly for the chosen method."""
    mode = get_qris_mode()
    method = (payment_method or "qris").strip().lower()
    order_id = generate_order_id()
    invoice_number = generate_invoice_number(order_id)
    subtotal_idr, tax_idr, total_idr = calculate_invoice_amounts(int(pkg["price_idr"]))
    expires_at = time.time() + (QRIS_EXPIRY_MINUTES * 60)

    if mode == "simulation":
        if method in ("bca_va", "mandiri_va", "bri_va", "bni_va", "permata_va"):
            bank_map = {
                "bca_va": ("BCA", "807770019283746"),
                "mandiri_va": ("MANDIRI", "890120019283"),
                "bri_va": ("BRI", "128080019283746"),
                "bni_va": ("BNI", "881000192837461"),
                "permata_va": ("PERMATA", "852800192837461"),
            }
            va_bank, va_prefix = bank_map[method]
            suffix = str(int(time.time()))[-4:]
            return {
                "order_id": order_id,
                "invoice_number": invoice_number,
                "subtotal_idr": subtotal_idr,
                "tax_idr": tax_idr,
                "amount_idr": total_idr,
                "payment_method": method,
                "payment_label": payment_method_label(method),
                "provider": "simulation",
                "checkout_type": "va",
                "qr_string": "",
                "qr_image_url": "",
                "va_bank": va_bank,
                "va_number": f"{va_prefix[:-4]}{suffix}",
                "biller_code": "70012" if method == "mandiri_va" else "",
                "deeplink_url": "",
                "snap_token": "",
                "snap_redirect_url": "",
                "gateway_transaction_id": f"SIM-{uuid.uuid4().hex[:12].upper()}",
                "expires_at": expires_at,
            }

        qr_string = build_demo_qris_string(order_id, total_idr)
        qr_data_url = build_qr_data_url(qr_string)
        return {
            "order_id": order_id,
            "invoice_number": invoice_number,
            "subtotal_idr": subtotal_idr,
            "tax_idr": tax_idr,
            "amount_idr": total_idr,
            "payment_method": method,
            "payment_label": payment_method_label(method),
            "provider": "simulation",
            "checkout_type": "qris",
            "qr_string": qr_string,
            "qr_image_url": qr_data_url,
            "va_bank": "",
            "va_number": "",
            "biller_code": "",
            "deeplink_url": "",
            "snap_token": "",
            "snap_redirect_url": "",
            "gateway_transaction_id": f"SIM-{uuid.uuid4().hex[:12].upper()}",
            "expires_at": expires_at,
        }

    # Itemized Midtrans line items: Package + 11% PPN (exact sum == gross_amount)
    item_details = [
        {
            "id": str(pkg["id"]),
            "price": subtotal_idr,
            "quantity": 1,
            "name": f"dspaceklip {pkg['name']} ({pkg['credits']} Kredit)"[:50],
        },
        {
            "id": "ppn-11",
            "price": tax_idr,
            "quantity": 1,
            "name": f"PPN {INVOICE_TAX_RATE}%",
        },
    ]
    customer_details = {
        "first_name": (user.get("display_name") or "User")[:40],
        "email": user.get("email") or f"{user.get('username', 'user')}@dspaceklip.id",
    }

    # Try direct Core API for chosen method first when MIDTRANS_CHECKOUT_MODE == 'qris_core'
    # OR when user chose a specific VA bank (Core API VA gives instant VA number + Invoice!)
    try_core_first = (MIDTRANS_CHECKOUT_MODE == "qris_core") or (
        method in ("bca_va", "mandiri_va", "bri_va", "bni_va", "permata_va")
    )
    if try_core_first and method != "all":
        core_result = _try_core_api_method(
            order_id=order_id,
            invoice_number=invoice_number,
            subtotal_idr=subtotal_idr,
            tax_idr=tax_idr,
            total_idr=total_idr,
            payment_method=method,
            item_details=item_details,
            customer_details=customer_details,
            expiry_minutes=QRIS_EXPIRY_MINUTES,
            mode=mode,
            expires_at=expires_at,
        )
        if core_result is not None:
            return core_result

    # Direct Midtrans Snap pre-filtered to chosen payment method (no extra Snap Checkout screen on UI)
    return _try_snap_checkout(
        order_id=order_id,
        invoice_number=invoice_number,
        subtotal_idr=subtotal_idr,
        tax_idr=tax_idr,
        total_idr=total_idr,
        item_details=item_details,
        customer_details=customer_details,
        expiry_minutes=QRIS_EXPIRY_MINUTES,
        mode=mode,
        expires_at=expires_at,
        payment_method=method,
    )


def fetch_midtrans_status(order_id: str) -> Dict[str, Any]:
    """Query Midtrans Core API for the latest status of an order (works for both Core API & Snap)."""
    url = f"{midtrans_base_url()}/v2/{order_id}/status"
    resp = requests.get(url, headers=_midtrans_auth_header(), timeout=12)
    data = resp.json()
    status_code = str(data.get("status_code") or resp.status_code)
    if status_code == "404":
        return {"gateway_status": "pending", "mapped_status": "pending", "transaction_id": "", "gross_amount": 0}
    if not resp.ok and not status_code.startswith("2"):
        msg = data.get("status_message") or resp.text[:160]
        raise RuntimeError(f"Gagal cek status Midtrans ({status_code}): {msg}")

    tx_status = str(data.get("transaction_status") or "pending")
    fraud_status = str(data.get("fraud_status") or "")
    try:
        gross_amount = int(round(float(data.get("gross_amount") or 0)))
    except (TypeError, ValueError):
        gross_amount = 0

    return {
        "gateway_status": tx_status,
        "mapped_status": map_midtrans_status(tx_status, fraud_status),
        "transaction_id": str(data.get("transaction_id") or ""),
        "gross_amount": gross_amount,
    }


def verify_midtrans_signature(
    order_id: str,
    status_code: str,
    gross_amount: str,
    signature_key: str,
    server_key: Optional[str] = None,
) -> bool:
    """Verify Midtrans webhook SHA-512 signature_key securely."""
    key = (server_key if server_key is not None else MIDTRANS_SERVER_KEY).strip()
    if not key or not signature_key:
        return False
    raw = f"{order_id}{status_code}{gross_amount}{key}".encode("utf-8")
    expected = hashlib.sha512(raw).hexdigest()
    return hmac.compare_digest(expected.lower(), signature_key.strip().lower())
