# Assumptions

The prompt leaves the exact mechanics open, so here's what I decided to assume and why.

## How a customer proves they bought a product
Instead of asking people to upload photos of paper receipts (which is messy to verify and easy to fake across different retail stores), I went with **unique single-use codes printed inside each sealed box** (`BOX-XXXX-XXXX-XXXX`).
- Customers only see the code after buying and opening the box.
- The URL also supports `/?code=BOX-...` so the factory can print a QR code on the card inside the box that pre-fills the form.

## Preventing fraud and code reuse
- **Non-guessable codes**: Generated with Python's `secrets` module using 12 characters from an unambiguous alphabet (skipping `0/O` and `1/I/L` so people don't misread printed cards).
- **Hashed storage**: Codes are stored as salted SHA-256 hashes in SQLite, not plaintext.
- **Race condition protection**: Claiming a code runs inside a SQLite `BEGIN IMMEDIATE` transaction with `UPDATE claim_codes SET status = 'redeemed' WHERE id = ? AND status = 'unused'`. If two people submit the same code at the exact same millisecond, only one `rowcount == 1` wins and the second gets `409 Conflict`.
- **Same protection on spending points**: Redeeming a reward checks `WHERE points_balance >= ?` atomically so someone can't double-spend points by clicking fast or sending parallel requests.
- **Brute-force protection**: After 5 invalid code guesses in 60 seconds (per IP + contact), further attempts get blocked with `429 Too Many Requests`.
- **Stolen/lost sticker rolls**: The factory owner can void an entire batch in one click, which marks all unused codes in that batch as `voided`.

## Customer accounts without passwords
Customers identify themselves with their email or phone number (lowercased/trimmed). Keeping it passwordless reduces friction for someone scanning a card on their phone. Downside is someone who knows your email could check your balance or spend your points—for a real production rollout I'd add a quick email/SMS OTP before redeeming rewards.

## How the factory owner manages everything
- `/owner` is gated behind `OWNER_TOKEN` from `.env` (sent as an `X-Owner-Token` header).
- The owner can generate batches of codes and download a CSV right away for the box printer, add new rewards, mark pending reward redemptions as fulfilled, and check the audit log for duplicate/invalid code spikes.
