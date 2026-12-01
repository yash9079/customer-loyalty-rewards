import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List

from app.codes import generate_box_code, hash_code


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_contact(contact: str) -> str:
    return contact.strip().lower()


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
                id TEXT PRIMARY KEY,
                contact TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                points_balance INTEGER NOT NULL DEFAULT 0,
                lifetime_points INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS batches (
                id TEXT PRIMARY KEY,
                batch_name TEXT NOT NULL,
                product_sku TEXT NOT NULL,
                points_per_box INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                is_voided INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS claim_codes (
                id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                code_hash TEXT NOT NULL UNIQUE,
                code_preview TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unused',
                redeemed_by_customer_id TEXT,
                redeemed_at TEXT,
                FOREIGN KEY (batch_id) REFERENCES batches(id) ON DELETE CASCADE,
                FOREIGN KEY (redeemed_by_customer_id) REFERENCES customers(id)
            );

            CREATE INDEX IF NOT EXISTS idx_claim_codes_hash_status
                ON claim_codes (code_hash, status);

            CREATE TABLE IF NOT EXISTS rewards (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                points_cost INTEGER NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS redemptions (
                id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                reward_id TEXT NOT NULL,
                points_spent INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                fulfilled_at TEXT,
                FOREIGN KEY (customer_id) REFERENCES customers(id),
                FOREIGN KEY (reward_id) REFERENCES rewards(id)
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )

        # Seed starter factory rewards if empty
        existing_rewards = conn.execute("SELECT COUNT(*) FROM rewards").fetchone()[0]
        if existing_rewards == 0:
            now = utc_now_iso()
            starter = [
                (str(uuid.uuid4()), "10% Off Next Factory Order", "Discount code emailed for your next box order.", 100, 1, now),
                (str(uuid.uuid4()), "Free Sample Box", "One complimentary sampler box shipped free.", 250, 1, now),
                (str(uuid.uuid4()), "Factory Gift Bundle", "Limited edition merch + 2 product boxes.", 500, 1, now),
            ]
            conn.executemany(
                "INSERT INTO rewards (id, title, description, points_cost, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                starter,
            )

        conn.commit()
    finally:
        conn.close()


@contextmanager
def get_connection(db_path: Path) -> Generator[sqlite3.Connection, None, None]:
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        yield conn
    finally:
        conn.close()


def create_batch_with_codes(
    conn: sqlite3.Connection,
    batch_name: str,
    product_sku: str,
    points_per_box: int,
    quantity: int,
    salt: str,
) -> Dict[str, Any]:
    now = utc_now_iso()
    batch_id = str(uuid.uuid4())
    plaintext_codes: List[str] = []

    conn.execute("BEGIN IMMEDIATE;")
    try:
        conn.execute(
            """
            INSERT INTO batches (id, batch_name, product_sku, points_per_box, quantity, is_voided, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (batch_id, batch_name.strip(), product_sku.strip(), points_per_box, quantity, now),
        )

        for _ in range(quantity):
            code = generate_box_code()
            code_id = str(uuid.uuid4())
            c_hash = hash_code(code, salt)
            preview = f"{code[:8]}-****-****"
            conn.execute(
                """
                INSERT INTO claim_codes (id, batch_id, code_hash, code_preview, status)
                VALUES (?, ?, ?, ?, 'unused')
                """,
                (code_id, batch_id, c_hash, preview),
            )
            plaintext_codes.append(code)

        conn.execute(
            "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
            ("BATCH_CREATED", "owner", f"Created batch '{batch_name}' ({quantity} codes, {points_per_box} pts/box)", now),
        )
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise

    return {
        "batch_id": batch_id,
        "batch_name": batch_name.strip(),
        "product_sku": product_sku.strip(),
        "points_per_box": points_per_box,
        "quantity": quantity,
        "codes": plaintext_codes,
    }


def claim_box_code_atomic(
    conn: sqlite3.Connection,
    contact: str,
    display_name: str,
    raw_code: str,
    salt: str,
) -> Dict[str, Any]:
    """
    Atomically verify and redeem a single-use box code.
    Returns status: 'ok', 'invalid', 'already_redeemed', or 'voided'.
    """
    now = utc_now_iso()
    norm_contact = normalize_contact(contact)
    c_hash = hash_code(raw_code, salt)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        code_row = conn.execute(
            """
            SELECT cc.id, cc.status, cc.batch_id, b.points_per_box, b.product_sku, b.is_voided
            FROM claim_codes cc
            JOIN batches b ON b.id = cc.batch_id
            WHERE cc.code_hash = ?
            """,
            (c_hash,),
        ).fetchone()

        if not code_row:
            conn.execute(
                "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
                ("CLAIM_INVALID", norm_contact, "Submitted unknown box code", now),
            )
            conn.execute("COMMIT;")
            return {"outcome": "invalid"}

        if code_row["is_voided"] or code_row["status"] == "voided":
            conn.execute(
                "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
                ("CLAIM_VOIDED", norm_contact, f"Tried voided code from batch {code_row['batch_id']}", now),
            )
            conn.execute("COMMIT;")
            return {"outcome": "voided"}

        if code_row["status"] != "unused":
            conn.execute(
                "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
                ("CLAIM_DUPLICATE", norm_contact, f"Tried already-redeemed code {code_row['id']}", now),
            )
            conn.execute("COMMIT;")
            return {"outcome": "already_redeemed"}

        # Upsert customer
        cust = conn.execute("SELECT * FROM customers WHERE contact = ?", (norm_contact,)).fetchone()
        if cust:
            customer_id = cust["id"]
        else:
            customer_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO customers (id, contact, display_name, points_balance, lifetime_points, created_at)
                VALUES (?, ?, ?, 0, 0, ?)
                """,
                (customer_id, norm_contact, (display_name or norm_contact).strip(), now),
            )

        # Atomic single-use update: rowcount == 1 guarantees only one concurrent request wins
        cur = conn.execute(
            """
            UPDATE claim_codes
            SET status = 'redeemed', redeemed_by_customer_id = ?, redeemed_at = ?
            WHERE id = ? AND status = 'unused'
            """,
            (customer_id, now, code_row["id"]),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK;")
            return {"outcome": "already_redeemed"}

        pts = code_row["points_per_box"]
        conn.execute(
            """
            UPDATE customers
            SET points_balance = points_balance + ?, lifetime_points = lifetime_points + ?
            WHERE id = ?
            """,
            (pts, pts, customer_id),
        )
        updated = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()

        conn.execute(
            "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
            ("CLAIM_SUCCESS", norm_contact, f"Claimed +{pts} pts for SKU {code_row['product_sku']}", now),
        )
        conn.execute("COMMIT;")
        return {
            "outcome": "ok",
            "points_awarded": pts,
            "product_sku": code_row["product_sku"],
            "points_balance": updated["points_balance"],
            "lifetime_points": updated["lifetime_points"],
            "customer_id": customer_id,
        }
    except Exception:
        conn.execute("ROLLBACK;")
        raise


def redeem_reward_atomic(
    conn: sqlite3.Connection,
    contact: str,
    reward_id: str,
) -> Dict[str, Any]:
    now = utc_now_iso()
    norm_contact = normalize_contact(contact)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        cust = conn.execute("SELECT * FROM customers WHERE contact = ?", (norm_contact,)).fetchone()
        if not cust:
            conn.execute("COMMIT;")
            return {"outcome": "customer_not_found"}

        reward = conn.execute(
            "SELECT * FROM rewards WHERE id = ? AND is_active = 1", (reward_id,)
        ).fetchone()
        if not reward:
            conn.execute("COMMIT;")
            return {"outcome": "reward_not_found"}

        cost = reward["points_cost"]
        cur = conn.execute(
            """
            UPDATE customers
            SET points_balance = points_balance - ?
            WHERE id = ? AND points_balance >= ?
            """,
            (cost, cust["id"], cost),
        )
        if cur.rowcount != 1:
            conn.execute("COMMIT;")
            return {"outcome": "insufficient_points", "points_balance": cust["points_balance"], "required": cost}

        redemption_id = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO redemptions (id, customer_id, reward_id, points_spent, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
            """,
            (redemption_id, cust["id"], reward_id, cost, now),
        )
        conn.execute(
            "INSERT INTO audit_logs (event_type, actor, details, created_at) VALUES (?, ?, ?, ?)",
            ("REWARD_REDEEMED", norm_contact, f"Redeemed '{reward['title']}' for {cost} pts", now),
        )
        new_balance = conn.execute(
            "SELECT points_balance FROM customers WHERE id = ?", (cust["id"],)
        ).fetchone()["points_balance"]
        conn.execute("COMMIT;")
        return {
            "outcome": "ok",
            "redemption_id": redemption_id,
            "reward_title": reward["title"],
            "points_spent": cost,
            "points_balance": new_balance,
        }
    except Exception:
        conn.execute("ROLLBACK;")
        raise
