from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.codes import FailedAttemptLimiter
from app.config import settings
from app.db import (
    claim_box_code_atomic,
    create_batch_with_codes,
    get_connection,
    init_db,
    normalize_contact,
    redeem_reward_atomic,
    utc_now_iso,
)

BASE_APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_APP_DIR / "templates"))
rate_limiter = FailedAttemptLimiter(window_seconds=60)

app = FastAPI(title="Customer Loyalty Rewards System", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(BASE_APP_DIR / "static")), name="static")


@app.on_event("startup")
def on_startup() -> None:
    init_db(settings.database_path)


def _require_owner(x_owner_token: Optional[str]) -> None:
    if not x_owner_token or x_owner_token != settings.owner_token:
        raise HTTPException(status_code=403, detail="Invalid or missing owner token.")


class ClaimRequest(BaseModel):
    contact: str = Field(..., min_length=3, max_length=120)
    name: Optional[str] = Field(default=None, max_length=80)
    code: str = Field(..., min_length=6, max_length=40)


class RedeemRequest(BaseModel):
    contact: str = Field(..., min_length=3, max_length=120)
    reward_id: str = Field(..., min_length=1)


class CreateBatchRequest(BaseModel):
    batch_name: str = Field(..., min_length=2, max_length=80)
    product_sku: str = Field(..., min_length=2, max_length=40)
    points_per_box: int = Field(..., ge=1, le=10000)
    quantity: int = Field(..., ge=1, le=5000)


class CreateRewardRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=80)
    description: str = Field(..., min_length=2, max_length=200)
    points_cost: int = Field(..., ge=1, le=100000)


@app.get("/health")
def health_check() -> dict:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def customer_page(request: Request) -> HTMLResponse:
    html = templates.get_template("customer.html").render({"request": request})
    return HTMLResponse(html)


@app.get("/owner", response_class=HTMLResponse)
def owner_page(request: Request) -> HTMLResponse:
    html = templates.get_template("owner.html").render({"request": request})
    return HTMLResponse(html)


@app.post("/api/claim")
def claim_code(payload: ClaimRequest, request: Request) -> JSONResponse:
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{client_ip}:{normalize_contact(payload.contact)}"

    if rate_limiter.is_blocked(rate_key, settings.max_failed_attempts_per_min):
        raise HTTPException(
            status_code=429,
            detail="Too many invalid code attempts. Please wait a minute and try again.",
        )

    with get_connection(settings.database_path) as conn:
        result = claim_box_code_atomic(
            conn=conn,
            contact=payload.contact,
            display_name=payload.name or payload.contact,
            raw_code=payload.code,
            salt=settings.secret_salt,
        )

    outcome = result["outcome"]
    if outcome == "invalid":
        rate_limiter.record_failure(rate_key)
        raise HTTPException(status_code=404, detail="Invalid box code. Check the code inside your box and try again.")
    if outcome == "voided":
        rate_limiter.record_failure(rate_key)
        raise HTTPException(status_code=400, detail="This box code batch has been voided by the factory.")
    if outcome == "already_redeemed":
        raise HTTPException(status_code=409, detail="This box code has already been redeemed.")

    rate_limiter.clear(rate_key)
    return JSONResponse(status_code=200, content=result)


@app.get("/api/customers/balance")
def get_customer_balance(contact: str) -> dict:
    norm = normalize_contact(contact)
    with get_connection(settings.database_path) as conn:
        cust = conn.execute("SELECT * FROM customers WHERE contact = ?", (norm,)).fetchone()
        rewards = [
            dict(r)
            for r in conn.execute(
                "SELECT id, title, description, points_cost FROM rewards WHERE is_active = 1 ORDER BY points_cost ASC"
            ).fetchall()
        ]
        if not cust:
            return {
                "found": False,
                "points_balance": 0,
                "lifetime_points": 0,
                "rewards": rewards,
                "redemptions": [],
            }

        redemptions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT rd.id, rw.title, rd.points_spent, rd.status, rd.created_at
                FROM redemptions rd
                JOIN rewards rw ON rw.id = rd.reward_id
                WHERE rd.customer_id = ?
                ORDER BY rd.created_at DESC
                """,
                (cust["id"],),
            ).fetchall()
        ]
        return {
            "found": True,
            "display_name": cust["display_name"],
            "points_balance": cust["points_balance"],
            "lifetime_points": cust["lifetime_points"],
            "rewards": rewards,
            "redemptions": redemptions,
        }


@app.post("/api/rewards/redeem")
def redeem_reward(payload: RedeemRequest) -> dict:
    with get_connection(settings.database_path) as conn:
        result = redeem_reward_atomic(conn, payload.contact, payload.reward_id)

    outcome = result["outcome"]
    if outcome == "customer_not_found":
        raise HTTPException(status_code=404, detail="Customer account not found. Claim a box code first.")
    if outcome == "reward_not_found":
        raise HTTPException(status_code=404, detail="Reward not found or no longer active.")
    if outcome == "insufficient_points":
        raise HTTPException(
            status_code=400,
            detail=f"Not enough points. You have {result['points_balance']} pts, need {result['required']} pts.",
        )
    return result


@app.get("/api/owner/overview")
def owner_overview(x_owner_token: Optional[str] = Header(default=None)) -> dict:
    _require_owner(x_owner_token)
    with get_connection(settings.database_path) as conn:
        counts = conn.execute(
            """
            SELECT
                COUNT(*) AS total_codes,
                SUM(CASE WHEN status = 'redeemed' THEN 1 ELSE 0 END) AS redeemed_codes,
                SUM(CASE WHEN status = 'unused' THEN 1 ELSE 0 END) AS unused_codes,
                SUM(CASE WHEN status = 'voided' THEN 1 ELSE 0 END) AS voided_codes
            FROM claim_codes
            """
        ).fetchone()
        cust_stats = conn.execute(
            "SELECT COUNT(*) AS customer_count, COALESCE(SUM(lifetime_points), 0) AS total_points_issued FROM customers"
        ).fetchone()
        batches = [
            dict(r)
            for r in conn.execute(
                """
                SELECT b.*,
                    (SELECT COUNT(*) FROM claim_codes c WHERE c.batch_id = b.id AND c.status = 'redeemed') AS redeemed_count
                FROM batches b
                ORDER BY b.created_at DESC
                """
            ).fetchall()
        ]
        rewards = [
            dict(r)
            for r in conn.execute("SELECT * FROM rewards ORDER BY points_cost ASC").fetchall()
        ]
        redemptions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT rd.id, c.contact, c.display_name, rw.title AS reward_title,
                       rd.points_spent, rd.status, rd.created_at
                FROM redemptions rd
                JOIN customers c ON c.id = rd.customer_id
                JOIN rewards rw ON rw.id = rd.reward_id
                ORDER BY rd.created_at DESC
                LIMIT 50
                """
            ).fetchall()
        ]
        logs = [
            dict(r)
            for r in conn.execute(
                "SELECT event_type, actor, details, created_at FROM audit_logs ORDER BY id DESC LIMIT 30"
            ).fetchall()
        ]

    return {
        "stats": {
            "total_codes": counts["total_codes"] or 0,
            "redeemed_codes": counts["redeemed_codes"] or 0,
            "unused_codes": counts["unused_codes"] or 0,
            "voided_codes": counts["voided_codes"] or 0,
            "customer_count": cust_stats["customer_count"] or 0,
            "total_points_issued": cust_stats["total_points_issued"] or 0,
        },
        "batches": batches,
        "rewards": rewards,
        "redemptions": redemptions,
        "audit_logs": logs,
    }


@app.post("/api/owner/batches", status_code=201)
def create_batch(
    payload: CreateBatchRequest,
    x_owner_token: Optional[str] = Header(default=None),
) -> dict:
    _require_owner(x_owner_token)
    with get_connection(settings.database_path) as conn:
        return create_batch_with_codes(
            conn=conn,
            batch_name=payload.batch_name,
            product_sku=payload.product_sku,
            points_per_box=payload.points_per_box,
            quantity=payload.quantity,
            salt=settings.secret_salt,
        )


@app.post("/api/owner/batches/{batch_id}/void")
def void_batch(
    batch_id: str,
    x_owner_token: Optional[str] = Header(default=None),
) -> dict:
    _require_owner(x_owner_token)
    now = utc_now_iso()
    with get_connection(settings.database_path) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            conn.execute("ROLLBACK;")
            raise HTTPException(status_code=404, detail="Batch not found.")

        conn.execute("UPDATE batches SET is_voided = 1 WHERE id = ?", (batch_id,))
        cur = conn.execute(
            "UPDATE claim_codes SET status = 'voided' WHERE batch_id = ? AND status = 'unused'",
            (batch_id,),
        )
        conn.execute(
            "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
            ("BATCH_VOIDED", "owner", f"Voided batch '{batch['batch_name']}' ({cur.rowcount} unused codes)", now),
        )
        conn.execute("COMMIT;")
        return {"batch_id": batch_id, "voided_unused_codes": cur.rowcount}


@app.post("/api/owner/rewards", status_code=201)
def create_reward(
    payload: CreateRewardRequest,
    x_owner_token: Optional[str] = Header(default=None),
) -> dict:
    _require_owner(x_owner_token)
    import uuid

    reward_id = str(uuid.uuid4())
    now = utc_now_iso()
    with get_connection(settings.database_path) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute(
            "INSERT INTO rewards (id, title, description, points_cost, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (reward_id, payload.title.strip(), payload.description.strip(), payload.points_cost, now),
        )
        conn.execute("COMMIT;")
    return {"id": reward_id, "title": payload.title.strip(), "points_cost": payload.points_cost}


@app.post("/api/owner/redemptions/{redemption_id}/fulfill")
def fulfill_redemption(
    redemption_id: str,
    x_owner_token: Optional[str] = Header(default=None),
) -> dict:
    _require_owner(x_owner_token)
    now = utc_now_iso()
    with get_connection(settings.database_path) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        cur = conn.execute(
            "UPDATE redemptions SET status = 'fulfilled', fulfilled_at = ? WHERE id = ? AND status = 'pending'",
            (now, redemption_id),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK;")
            raise HTTPException(status_code=404, detail="Pending redemption not found.")
        conn.execute(
            "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
            ("REWARD_FULFILLED", "owner", f"Fulfilled redemption {redemption_id}", now),
        )
        conn.execute("COMMIT;")
    return {"redemption_id": redemption_id, "status": "fulfilled"}
