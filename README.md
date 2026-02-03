# Mini Payment Gateway (FastAPI)

This project is a **learning-focused backend implementation of a payment gateway**, built to understand how real-world payment systems (e.g. Stripe / Tap-style APIs) are structured internally.

The focus of this project is **backend architecture**, not UI or real payment processing.

> Educational project only — no real payments are processed.



##  Tech Stack

- Python  
- FastAPI  
- SQLite  
- Swagger / OpenAPI  



## Authentication

Merchant (server-to-server) endpoints require a **secret key** using Bearer authentication:
Authorization: Bearer sk_test_123


Public-facing endpoints use:
- `X-Publishable-Key: pk_test_123`
- `X-Client-Secret: cs_secret_...`

This mimics how real gateways separate **backend trust** from **frontend access**.



## Idempotency

The API supports **strict idempotency** using the `Idempotency-Key` header.

- Same key + same request body → same response  
- Same key + different request body → `409 Conflict`  

This prevents duplicate payment creation on retries.



## Payment Lifecycle

Payments follow a clear state machine:

- `requires_confirmation`
- `processing`
- `succeeded`
- `failed`

### High-level flow

1. Create payment  

POST /payments

2. Confirm payment  

POST /payments/{payment_id}/confirm

→ returns immediately with `processing`

3. Background processing simulates external payment handling

4. Webhook updates the final payment state

5. Retrieve payment  

GET /payments/{payment_id}




## Webhooks

The gateway sends webhook events internally to simulate real payment providers.

- Events: `payment.succeeded`, `payment.failed`
- Webhooks are protected using **HMAC SHA256 signature verification**
- Invalid signatures are rejected

This ensures only trusted events can update payment status.



## Persistence

All data is stored in SQLite (`gateway.db`):

- Payments  
- Idempotency keys  
- Checkout sessions  

Data survives server restarts.



## Checkout Sessions (Public Flow)

To simulate a frontend-safe flow:

- Merchant creates a checkout session using `sk_...`
- Frontend interacts using `pk_...` and a per-session `client_secret`

This mirrors the idea behind Stripe Checkout Sessions.



## Running the Project

```bash
pip install fastapi uvicorn pydantic
uvicorn main:app --reload

Open Swagger:
http://127.0.0.1:8000/docs

## Learning Goals

- Understand real payment gateway architecture  
- Learn safe API design for financial systems  
- Practice backend security patterns  
- Improve confidence explaining backend flows  




Built as a backend learning project using FastAPI.


