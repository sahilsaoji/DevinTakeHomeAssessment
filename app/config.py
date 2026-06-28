from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    DEVIN_API_KEY: str
    DEVIN_ORG_ID: str = "org-36c1113c57bb493c80460a59fe263075"

    GITHUB_TOKEN: str
    GITHUB_REPO: str  # "owner/repo" format, e.g. "sahilsaoji/superset"
    FORK_URL: str  # e.g. "https://github.com/sahilsaoji/superset"

    DATABASE_URL: str = "postgresql+asyncpg://devin:devin@postgres:5432/remediation"

    # Max seconds to poll a Devin session before marking timed_out
    POLL_MAX_SECONDS: int = 3600

    # How often the cron scanner runs
    SCAN_INTERVAL_MINUTES: int = 5

    # Max concurrent Devin sessions launched by the scanner
    MAX_CONCURRENT_SESSIONS: int = 3

    # Optional: GitHub webhook secret for HMAC verification
    WEBHOOK_SECRET: str = ""

    # UTC hour (0-23) at which the nightly any-burndown scan runs.
    # Default: 2 AM UTC. Override in .env to suit your timezone.
    ANY_BURNDOWN_SCAN_HOUR: int = 2

    # Set to true to use the local stub instead of the real Devin v3 API.
    # The stub simulates the full session lifecycle (running → pr_open) without
    # spending ACUs. Swap back to the live client by removing this variable.
    USE_DEVIN_STUB: bool = False


settings = Settings()
