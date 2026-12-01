# AI Log

Main prompts I used to build the loyalty rewards system, plus three places where the AI got something wrong and how I fixed it.

---

### 1. Deciding how customers prove purchase
**Me:**
> a factory sells physical products in boxes and wants a loyalty rewards app. should customers upload store receipts or should we put unique codes inside the boxes? let's build it with fastapi + sqlite + plain html/js.

**What happened:** We went with single-use codes printed inside each box (plus QR deep-link support `/?code=...`), since the factory sells through different stores and receipt OCR would be unreliable.

---

### 2. Fixing predictable box codes (AI mistake #1)
**Me:**
> write a helper to generate 1000 box codes for a batch and store them in sqlite.

**Where the AI messed up:** The first snippet generated sequential padded codes like `BOX-00001`, `BOX-00002`, etc.

**How I caught it:** Looking at the generated CSV, anyone who bought `BOX-00042` could obviously just guess `BOX-00043` and `BOX-00044` and steal points from boxes still sitting on store shelves.

**How I fixed it:** Switched to `secrets.choice` picking 12 random characters from a 32-character alphabet (no `0/O/1/I/L`), and stored only the salted SHA-256 hash in the database.

---

### 3. Race condition on claiming the same code twice (AI mistake #2)
**Me:**
> write the /api/claim endpoint so a code can only be used once and credits points to the customer.

**Where the AI messed up:** First version did a `SELECT status FROM claim_codes`, checked `if status == 'unused'` in Python, and then ran `UPDATE claim_codes SET status = 'redeemed'` in a separate query without `BEGIN IMMEDIATE`.

**How I caught it:** I wrote a multi-threaded test firing 5 `POST /api/claim` requests with the exact same code at once. Two of the 5 threads both read `unused` before either updated it, so both returned `200` and awarded double points.

**How I fixed it:** Wrapped the claim in `BEGIN IMMEDIATE` and moved the check into the `UPDATE ... WHERE id = ? AND status = 'unused'` statement, checking `cur.rowcount == 1`. Did the exact same thing for `redeem_reward_atomic` (`WHERE points_balance >= ?`) so points can't be double-spent either.

---

### 4. Missing brute-force protection (AI mistake #3)
**Me:**
> what stops someone from writing a quick python script to guess codes against /api/claim?

**Where the AI messed up:** The initial `/api/claim` endpoint had zero rate limiting—you could send 500 invalid codes a second and it would happily check every one.

**How I caught it:** Tested sending a loop of fake codes and saw every single one return `404` with no slowdown or block.

**How I fixed it:** Added a sliding-window `FailedAttemptLimiter` (5 failed attempts per 60s -> `429 Too Many Requests`), plus logged `CLAIM_INVALID` and `CLAIM_DUPLICATE` events in `audit_logs` so the owner can see them.

---

### 5. Owner dashboard & CSV export
**Me:**
> build /owner so the factory owner can log in with a token from .env, generate batches and download them as csv, void a batch, fulfill rewards, and see audit logs.

**What happened:** Built `owner.html` with `sessionStorage` token auth, batch CSV download, void button, and live stats cards.

---

### 6. Customer portal
**Me:**
> now build / for customers to claim codes, see their points, and redeem rewards. also prefill the code if ?code= is in the url.

**What happened:** Built `customer.html` with `localStorage` remembering the customer's email/phone and `?code=` QR pre-fill.

---

### 7. Automated tests
**Me:**
> write unittest tests covering owner auth, code reuse, 5-thread race condition on the same code, rate limiting, batch voiding, and double-spend prevention on rewards.

**What happened:** Created `tests/test_app.py` with isolated temp SQLite DBs per test. All 6 tests pass.
