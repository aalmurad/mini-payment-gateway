#Everything needed from fastAPI
from fastapi import (
    FastAPI,
    Header,
    HTTPException,
    Request,
    Security,
    Depends,
    BackgroundTasks,
)
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from typing import Optional, Dict, Any, Literal
import uuid
import time
import json
import hashlib
import hmac
import urllib.request
import sqlite3
from pathlib import Path
# App
app = FastAPI(title="Mini Payment Gateway")
# Keys (priv vs public)
# Merchant (server to server)
SECRET_KEY = "sk_test_123"

# Public (frontend safe)
PUBLISHABLE_KEY = "pk_test_123"

# Webhook signing secret
WEBHOOK_SECRET = "whsec_test_456"
# Auth (Swagger visible) for merchant routes
bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth")

def require_secret_key(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
):
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "unauthorized", "message": "Missing Authorization header"}},
        )
    if credentials.credentials != SECRET_KEY:
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "forbidden", "message": "Invalid API key"}},
        )
    return credentials


# SQLite persistence step for the async

DB_PATH = Path("gateway.db").resolve()

def db_connect() -> sqlite3.Connection:
    # autocommit mode safe for simple and local use
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db() -> None:
    conn = db_connect()
    cur = conn.cursor()

    # payments table
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS payments (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            amount INTEGER NOT NULL,
            currency TEXT NOT NULL,
            description TEXT,
            customer_id TEXT,
            created INTEGER NOT NULL,
            confirmed_at INTEGER,
            failure_reason TEXT
        )
        """
    )

    # strict idempotency store
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS idempotency (
            idem_key TEXT PRIMARY KEY,
            request_hash TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created INTEGER NOT NULL
        )
        """
    )

    # checkout sessions (public flow)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS checkout_sessions (
            id TEXT PRIMARY KEY,
            payment_id TEXT NOT NULL,
            client_secret TEXT NOT NULL,
            created INTEGER NOT NULL,
            FOREIGN KEY(payment_id) REFERENCES payments(id)
        )
        """
    )

    conn.commit()
    conn.close()

@app.on_event("startup")
def on_startup():
    init_db()
# Models
PaymentStatus = Literal["requires_confirmation", "processing", "succeeded", "failed"]

class PaymentCreate(BaseModel):
    amount: int = Field(..., gt=0)
    currency: str = Field(..., min_length=3, max_length=3)
    description: Optional[str] = None
    customer_id: Optional[str] = None

class PaymentConfirm(BaseModel):
    simulate_failure: bool = False  # learning and a little testing only

class CheckoutSessionCreate(BaseModel):
    # Merchant creates a checkout session for a payment
    amount: int = Field(..., gt=0)
    currency: str = Field(..., min_length=3, max_length=3)
    description: Optional[str] = None
    customer_id: Optional[str] = None

class WebhookEvent(BaseModel):
    type: str
    data: dict
# Helpers
def stable_request_hash(payload_dict: Dict[str, Any]) -> str:
    canonical = json.dumps(payload_dict, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()

def sign_webhook(raw_body: bytes) -> str:
    return hmac.new(WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

def post_webhook(url: str, event: Dict[str, Any]) -> None:
    raw = json.dumps(event).encode("utf-8")
    signature = sign_webhook(raw)

    req = urllib.request.Request(
        url=url,
        data=raw,
        headers={"Content-Type": "application/json", "X-Signature": signature},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            _ = resp.read()
    except Exception as e:
        print("Webhook POST failed:", repr(e))


def db_fetchone(query: str, params: tuple = ()) -> Optional[dict]:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute(query, params)
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None

def db_execute(query: str, params: tuple = ()) -> None:
    conn = db_connect()
    cur = conn.cursor()
    cur.execute(query, params)
    conn.commit()
    conn.close()

def db_fetch_payment(payment_id: str) -> Optional[dict]:
    return db_fetchone("SELECT * FROM payments WHERE id = ?", (payment_id,))

def db_insert_payment(payment: dict) -> None:
    db_execute(
        """
        INSERT INTO payments (id, status, amount, currency, description, customer_id, created, confirmed_at, failure_reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payment["id"],
            payment["status"],
            payment["amount"],
            payment["currency"],
            payment.get("description"),
            payment.get("customer_id"),
            payment["created"],
            payment.get("confirmed_at"),
            payment.get("failure_reason"),
        ),
    )

def db_update_payment_status(payment_id: str, status: str, confirmed_at: Optional[int], failure_reason: Optional[str]) -> None:
    db_execute(
        """
        UPDATE payments
        SET status = ?, confirmed_at = ?, failure_reason = ?
        WHERE id = ?
        """,
        (status, confirmed_at, failure_reason, payment_id),
    )

def db_update_payment_to_processing(payment_id: str) -> None:
    db_execute(
        "UPDATE payments SET status = ? WHERE id = ?",
        ("processing", payment_id),
    )
# Strict idempotency (merchant create payment)
def idem_get(idem_key: str) -> Optional[dict]:
    row = db_fetchone("SELECT * FROM idempotency WHERE idem_key = ?", (idem_key,))
    if not row:
        return None
    return {
        "request_hash": row["request_hash"],
        "response": json.loads(row["response_json"]),
    }

def idem_set(idem_key: str, request_hash: str, response: dict) -> None:
    db_execute(
        """
        INSERT OR REPLACE INTO idempotency (idem_key, request_hash, response_json, created)
        VALUES (?, ?, ?, ?)
        """,
        (idem_key, request_hash, json.dumps(response), int(time.time())),
    )
# Background job is to finalize payment and send webhook
def finalize_payment_and_send_webhook(payment_id: str, simulate_failure: bool, base_url: str) -> None:
    # simulate bank processing time (doesnt block the request)
    time.sleep(4)

    payment = db_fetch_payment(payment_id)
    if not payment:
        return

    if simulate_failure:
        event = {
            "type": "payment.failed",
            "data": {
                "id": payment_id,
                "amount": payment["amount"],
                "currency": payment["currency"],
                "failure_reason": "simulated_failure",
            },
        }
    else:
        event = {
            "type": "payment.succeeded",
            "data": {
                "id": payment_id,
                "amount": payment["amount"],
                "currency": payment["currency"],
            },
        }

    webhook_url = f"{base_url.rstrip('/')}/webhooks"
    post_webhook(webhook_url, event)
# Webhooks (gateway then to your server)
# Signature verified with XSignature
@app.post("/webhooks")
async def handle_webhook(request: Request):
    raw = await request.body()
    sent_sig = request.headers.get("x-signature")

    expected_sig = sign_webhook(raw)
    if not sent_sig or not hmac.compare_digest(sent_sig, expected_sig):
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "bad_signature", "message": "Invalid webhook signature"}},
        )

    try:
        payload = json.loads(raw.decode("utf-8"))
        event = WebhookEvent(**payload)
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "bad_request", "message": "Invalid webhook payload"}},
        )

    print("Webhook received:", event.type)

    payment_id = event.data.get("id")
    if not payment_id:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "bad_request", "message": "Missing payment id in webhook data"}},
        )

    payment = db_fetch_payment(payment_id)
    if not payment:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "not_found", "message": "Payment not found for webhook"}},
        )

    now = int(time.time())

    if event.type == "payment.succeeded":
        db_update_payment_status(payment_id, "succeeded", now, None)
    elif event.type == "payment.failed":
        reason = event.data.get("failure_reason", "unknown")
        db_update_payment_status(payment_id, "failed", now, reason)
    else:
        print("Unknown webhook event type:", event.type)

    return {"received": True}
# Merchant create payment (sk_ key required)
@app.post("/payments")
def create_payment(
    payload: PaymentCreate,
    request: Request,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _: HTTPAuthorizationCredentials = Depends(require_secret_key),
):
    payload_dict = payload.model_dump()
    req_hash = stable_request_hash(payload_dict)

    # STRICT idempotency
    if idempotency_key:
        cached = idem_get(idempotency_key)
        if cached:
            if cached["request_hash"] != req_hash:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": {
                            "code": "idempotency_mismatch",
                            "message": "Idempotency-Key was reused with a different request body",
                        }
                    },
                )
            return cached["response"]

    payment_id = f"pay_{uuid.uuid4().hex[:12]}"
    now = int(time.time())

    payment = {
        "id": payment_id,
        "status": "requires_confirmation",
        "amount": payload.amount,
        "currency": payload.currency.upper(),
        "description": payload.description,
        "customer_id": payload.customer_id,
        "created": now,
        "confirmed_at": None,
        "failure_reason": None,
    }

    db_insert_payment(payment)

    response = {
        "id": payment["id"],
        "status": payment["status"],
        "amount": payment["amount"],
        "currency": payment["currency"],
        "created": payment["created"],
    }

    if idempotency_key:
        idem_set(idempotency_key, req_hash, response)

    return response
# Merchant confirm payment (sk_ key required)
# Starts processing and returns immediately
@app.post("/payments/{payment_id}/confirm")
def confirm_payment(
    payment_id: str,
    body: PaymentConfirm,
    request: Request,
    background_tasks: BackgroundTasks,
    _: HTTPAuthorizationCredentials = Depends(require_secret_key),
):
    payment = db_fetch_payment(payment_id)
    if not payment:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "not_found", "message": "Payment not found"}},
        )

    # idempotent confirm if already final, return it
    if payment["status"] in ("succeeded", "failed"):
        return payment

    # move to processing
    db_update_payment_to_processing(payment_id)

    base_url = str(request.base_url).rstrip("/")
    background_tasks.add_task(finalize_payment_and_send_webhook, payment_id, body.simulate_failure, base_url)

    return {
        "id": payment_id,
        "status": "processing",
        "message": "Payment is processing. Check GET /payments/{id} or wait for webhook.",
    }
# Merchant: Get payment (sk_ key required)
@app.get("/payments/{payment_id}")
def get_payment(
    payment_id: str,
    _: HTTPAuthorizationCredentials = Depends(require_secret_key),
):
    payment = db_fetch_payment(payment_id)
    if not payment:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "not_found", "message": "Payment not found"}},
        )
    return payment

# Public flow (pk_ key + client_secret)
# Mimics Stripe Checkout Session idea:
# merchant creates a session (with sk_)
# frontend uses pk_ and a client_secret to retrieve/confirm

def require_publishable_key(x_publishable_key: Optional[str] = Header(default=None, alias="X-Publishable-Key")):
    if x_publishable_key != PUBLISHABLE_KEY:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "unauthorized", "message": "Missing or invalid publishable key"}},
        )

def require_client_secret(
    session_id: str,
    x_client_secret: Optional[str] = Header(default=None, alias="X-Client-Secret"),
) -> dict:
    row = db_fetchone("SELECT * FROM checkout_sessions WHERE id = ?", (session_id,))
    if not row:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "not_found", "message": "Checkout session not found"}},
        )
    if x_client_secret != row["client_secret"]:
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "forbidden", "message": "Invalid client secret"}},
        )
    return row

# Merchant creates checkout session (sk_ key)
@app.post("/checkout/sessions")
def create_checkout_session(
    payload: CheckoutSessionCreate,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _: HTTPAuthorizationCredentials = Depends(require_secret_key),
):
    # Reused the merchant create_payment logic but did it inline to keep it simple.
    # (In a refactor you'd call a shared function.)
    payload_dict = payload.model_dump()
    req_hash = stable_request_hash(payload_dict)

    if idempotency_key:
        cached = idem_get(idempotency_key)
        if cached:
            if cached["request_hash"] != req_hash:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": {
                            "code": "idempotency_mismatch",
                            "message": "Idempotency-Key was reused with a different request body",
                        }
                    },
                )
            return cached["response"]

    payment_id = f"pay_{uuid.uuid4().hex[:12]}"
    now = int(time.time())

    payment = {
        "id": payment_id,
        "status": "requires_confirmation",
        "amount": payload.amount,
        "currency": payload.currency.upper(),
        "description": payload.description,
        "customer_id": payload.customer_id,
        "created": now,
        "confirmed_at": None,
        "failure_reason": None,
    }
    db_insert_payment(payment)

    session_id = f"cs_{uuid.uuid4().hex[:12]}"
    client_secret = f"cs_secret_{uuid.uuid4().hex}"

    db_execute(
        """
        INSERT INTO checkout_sessions (id, payment_id, client_secret, created)
        VALUES (?, ?, ?, ?)
        """,
        (session_id, payment_id, client_secret, now),
    )

    response = {
        "id": session_id,
        "object": "checkout.session",
        "payment_id": payment_id,
        "publishable_key": PUBLISHABLE_KEY,  # frontend safe
        "client_secret": client_secret,      # should be used by frontend to confirm
        "status": "open",
        "created": now,
    }

    if idempotency_key:
        idem_set(idempotency_key, req_hash, response)

    return response

# Public, retrieve checkout session (pk_ key required)
@app.get("/checkout/sessions/{session_id}")
def get_checkout_session(
    session_id: str,
    _pk: None = Depends(require_publishable_key),
):
    row = db_fetchone("SELECT * FROM checkout_sessions WHERE id = ?", (session_id,))
    if not row:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "not_found", "message": "Checkout session not found"}},
        )

    payment = db_fetch_payment(row["payment_id"])
    return {
        "id": row["id"],
        "object": "checkout.session",
        "payment_id": row["payment_id"],
        "payment_status": payment["status"] if payment else "unknown",
        "created": row["created"],
    }

# For public confirmation via checkout session (pk_ + client_secret)
@app.post("/checkout/sessions/{session_id}/confirm")
def confirm_checkout_session(
    session_id: str,
    body: PaymentConfirm,
    request: Request,
    background_tasks: BackgroundTasks,
    _pk: None = Depends(require_publishable_key),
    session_row: dict = Depends(require_client_secret),
):
    payment_id = session_row["payment_id"]
    payment = db_fetch_payment(payment_id)
    if not payment:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "not_found", "message": "Payment not found"}},
        )

    if payment["status"] in ("succeeded", "failed"):
        return payment

    db_update_payment_to_processing(payment_id)

    base_url = str(request.base_url).rstrip("/")
    background_tasks.add_task(finalize_payment_and_send_webhook, payment_id, body.simulate_failure, base_url)

    return {
        "session_id": session_id,
        "payment_id": payment_id,
        "status": "processing",
        "message": "Processing started. Check GET /payments/{id} (merchant) or GET /checkout/sessions/{id} (public).",
    }
