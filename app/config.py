import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


BASE_DIR = Path(__file__).resolve().parent.parent
_load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    app_host: str = os.getenv("APP_HOST", "0.0.0.0")
    app_port: int = int(os.getenv("APP_PORT", "8000"))
    database_path: Path = Path(os.getenv("DATABASE_PATH", str(BASE_DIR / "loyalty.db")))
    secret_salt: str = os.getenv("SECRET_SALT", "dev-salt-change-me")
    owner_token: str = os.getenv("OWNER_TOKEN", "factory-owner-dev-token")
    max_failed_attempts_per_min: int = int(os.getenv("MAX_FAILED_ATTEMPTS_PER_MIN", "5"))


settings = Settings()
