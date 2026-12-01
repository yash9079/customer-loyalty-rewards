# Architecture

## Stack choice

- **FastAPI + Uvicorn**: Fast to build, clean JSON validation with Pydantic, and easy to test with `TestClient`.
- **SQLite (WAL mode)**: Single-file database with zero external setup. WAL mode + `BEGIN IMMEDIATE` gives atomic single-use code claims and point deductions without needing Postgres or Redis.
- **Jinja2 + plain HTML/JS**: Keeps everything in one Python process with no Node build pipeline.

## Data model

1. **`customers`**: `id`, `contact` (normalized email/phone, unique), `display_name`, `points_balance`, `lifetime_points`, `created_at`
2. **`batches`**: `id`, `batch_name`, `product_sku`, `points_per_box`, `quantity`, `is_voided`, `created_at`
3. **`claim_codes`**: `id`, `batch_id`, `code_hash` (salted SHA-256, unique), `code_preview`, `status` (`unused` | `redeemed` | `voided`), `redeemed_by_customer_id`, `redeemed_at`
4. **`rewards`**: `id`, `title`, `description`, `points_cost`, `is_active`, `created_at`
5. **`redemptions`**: `id`, `customer_id`, `reward_id`, `points_spent`, `status` (`pending` | `fulfilled`), `created_at`, `fulfilled_at`
6. **`audit_logs`**: `id`, `event_type`, `actor`, `details`, `created_at`

## Flow diagram

```mermaid
sequenceDiagram
    actor Owner as Factory Owner
    actor Cust as Customer
    participant API as FastAPI
    participant RL as Rate Limiter
    participant DB as SQLite (WAL)

    Owner->>API: POST /api/owner/batches (X-Owner-Token)
    API->>DB: Generate random codes, store salted hashes
    DB-->>Owner: Return plaintext codes once (CSV export)

    Cust->>API: POST /api/claim (contact, box_code)
    API->>RL: Check failed attempts (< 5/min)
    API->>DB: BEGIN IMMEDIATE -> UPDATE claim_codes WHERE status='unused'
    alt rowcount == 1
        DB-->>Cust: 200 OK (+points_awarded)
    else already used / invalid / voided
        DB-->>Cust: 409 / 404 / 400 + audit_log entry
    end

    Cust->>API: POST /api/rewards/redeem (reward_id)
    API->>DB: BEGIN IMMEDIATE -> UPDATE customers WHERE points_balance >= cost
    DB-->>Cust: 200 OK (redemption pending)
```
