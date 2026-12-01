# Customer Loyalty Rewards System

A loyalty points app for a factory that sells physical products in boxes. Each box gets a unique one-time claim code printed on an insert (or QR link). Customers enter the code to earn points and trade them for rewards, while the factory owner has a dashboard to generate code batches, void lost batches, track redemptions, and spot suspicious attempts.

## Tech stack

- Python 3.12 + FastAPI + Uvicorn
- SQLite (WAL mode)
- Plain HTML, CSS, and JS (Jinja2 templates, no frontend build step)

## How to run it

1. Clone the repo and enter the folder:
   ```bash
   git clone <your-repo-url>
   cd customer-loyalty-rewards
   ```

2. Create a virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   # macOS/Linux:
   source .venv/bin/activate
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1

   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   ```
   (On Windows PowerShell: `copy .env.example .env`)

4. Start the server:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

5. Open in your browser:
   - **Customer Portal**: `http://localhost:8000/`
   - **Factory Owner Dashboard**: `http://localhost:8000/owner` (use the `OWNER_TOKEN` value from `.env` to unlock)

## Running tests

```bash
python -m unittest discover -s tests -v
```

## Live link

Not deployed to a public server for this submission—runs locally via Uvicorn.
