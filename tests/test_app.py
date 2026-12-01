import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app import config, main
from app.codes import FailedAttemptLimiter
from app.db import init_db


class LoyaltyRewardsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="loyalty_test_"))
        self.db_path = self.tmp_dir / "test_loyalty.db"

        self.orig_settings = main.settings
        self.orig_limiter = main.rate_limiter
        main.settings = config.Settings(
            database_path=self.db_path,
            secret_salt="test-salt",
            owner_token="test-owner-secret",
            max_failed_attempts_per_min=5,
        )
        main.rate_limiter = FailedAttemptLimiter(window_seconds=60)
        init_db(self.db_path)
        self.client = TestClient(main.app)
        self.owner_headers = {"X-Owner-Token": "test-owner-secret"}

    def tearDown(self) -> None:
        main.settings = self.orig_settings
        main.rate_limiter = self.orig_limiter
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _create_batch(self, qty: int = 3, pts: int = 50) -> dict:
        res = self.client.post(
            "/api/owner/batches",
            headers=self.owner_headers,
            json={
                "batch_name": "Test-Batch",
                "product_sku": "BOX-SKU-1",
                "points_per_box": pts,
                "quantity": qty,
            },
        )
        self.assertEqual(res.status_code, 201)
        return res.json()

    def test_pages_and_owner_auth(self) -> None:
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/owner").status_code, 200)
        self.assertEqual(self.client.get("/api/owner/overview").status_code, 403)
        self.assertEqual(
            self.client.get("/api/owner/overview", headers=self.owner_headers).status_code,
            200,
        )

    def test_claim_code_and_prevent_reuse(self) -> None:
        batch = self._create_batch(qty=1, pts=60)
        code = batch["codes"][0]

        # Claim with lowercase/no dashes to verify normalization
        normalized_input = code.lower().replace("-", "")
        r1 = self.client.post(
            "/api/claim",
            json={"contact": "priya@example.com", "name": "Priya", "code": normalized_input},
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["points_balance"], 60)

        # Second claim of same code must be rejected with 409
        r2 = self.client.post(
            "/api/claim",
            json={"contact": "other@example.com", "code": code},
        )
        self.assertEqual(r2.status_code, 409)

    def test_concurrent_same_code_claim_only_one_wins(self) -> None:
        batch = self._create_batch(qty=1, pts=100)
        code = batch["codes"][0]

        def attempt(idx: int) -> int:
            r = self.client.post(
                "/api/claim",
                json={"contact": f"user{idx}@example.com", "code": code},
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            statuses = list(pool.map(attempt, range(5)))

        self.assertEqual(statuses.count(200), 1)
        self.assertEqual(statuses.count(409), 4)

    def test_bruteforce_rate_limiting(self) -> None:
        for i in range(5):
            r = self.client.post(
                "/api/claim",
                json={"contact": "attacker@example.com", "code": f"BOX-FAKE-000{i}-AAAA"},
            )
            self.assertEqual(r.status_code, 404)

        blocked = self.client.post(
            "/api/claim",
            json={"contact": "attacker@example.com", "code": "BOX-FAKE-9999-BBBB"},
        )
        self.assertEqual(blocked.status_code, 429)

    def test_void_batch_blocks_unused_codes(self) -> None:
        batch = self._create_batch(qty=2, pts=50)
        code_used, code_unused = batch["codes"]

        r_ok = self.client.post(
            "/api/claim",
            json={"contact": "buyer@example.com", "code": code_used},
        )
        self.assertEqual(r_ok.status_code, 200)

        void_res = self.client.post(
            f"/api/owner/batches/{batch['batch_id']}/void",
            headers=self.owner_headers,
        )
        self.assertEqual(void_res.status_code, 200)
        self.assertEqual(void_res.json()["voided_unused_codes"], 1)

        r_void = self.client.post(
            "/api/claim",
            json={"contact": "buyer@example.com", "code": code_unused},
        )
        self.assertEqual(r_void.status_code, 400)

    def test_reward_redemption_and_double_spend_prevention(self) -> None:
        batch = self._create_batch(qty=1, pts=100)
        self.client.post(
            "/api/claim",
            json={"contact": "sam@example.com", "code": batch["codes"][0]},
        )

        bal = self.client.get("/api/customers/balance?contact=sam@example.com").json()
        reward_100 = next(r for r in bal["rewards"] if r["points_cost"] == 100)

        # 3 concurrent attempts to spend the same 100 points
        def try_redeem(_: int) -> int:
            return self.client.post(
                "/api/rewards/redeem",
                json={"contact": "sam@example.com", "reward_id": reward_100["id"]},
            ).status_code

        with ThreadPoolExecutor(max_workers=3) as pool:
            codes = list(pool.map(try_redeem, range(3)))

        self.assertEqual(codes.count(200), 1)
        self.assertEqual(codes.count(400), 2)

        # Owner fulfills the redemption
        overview = self.client.get("/api/owner/overview", headers=self.owner_headers).json()
        redemption_id = overview["redemptions"][0]["id"]
        fulfill = self.client.post(
            f"/api/owner/redemptions/{redemption_id}/fulfill",
            headers=self.owner_headers,
        )
        self.assertEqual(fulfill.status_code, 200)
        self.assertEqual(fulfill.json()["status"], "fulfilled")


if __name__ == "__main__":
    unittest.main()
