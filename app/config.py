from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings, overridable with PCB_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="PCB_")

    pubchem_base: str = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
    timeout_seconds: float = 35.0
    # PubChem asks for at most 5 requests per second; stay well below that.
    max_concurrency: int = 2
    min_interval_seconds: float = 0.25
    max_waiting: int = 20  # callers queued for PubChem before we answer "busy"
    max_retries: int = 1  # only for network errors; a 503 pauses all calls instead
    backoff_seconds: float = 1.0
    pause_seconds: float = 30.0  # after a 503 or a "Black" throttling header
    max_response_bytes: int = 50_000_000
    cache_ttl_seconds: int = 24 * 3600
    cache_bytes: int = 100_000_000  # gzip-compressed CSV, roughly 1 GB of text
    snapshot_dir: Path = ROOT / "data" / "snapshots"
    max_limit: int = 10_000
    default_limit: int = 1_000
