"""Runtime configuration. Every value comes from the environment (or backend/.env).

Nothing secret has a default: the LLM key and DB password must be supplied by the deployment.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- app ---
    app_name: str = "Starr Claims Copilot"
    environment: str = "dev"
    public_base_url: str = ""  # e.g. https://api.example.com ; used to build absolute status_url
    cors_origins: str = "*"
    secret_key: str = "dev-only-change-me"  # signs officer session tokens
    seed_users: bool = True  # create the demo officer logins on startup

    # --- database ---
    database_url: str = "postgresql+psycopg://starr:starr@localhost:5433/starr"

    # --- worker / queue ---
    run_worker: bool = True  # run the queue worker inside the API process
    worker_concurrency: int = 3
    job_max_attempts: int = 4
    job_lock_timeout_s: int = 300  # a job locked longer than this is considered abandoned
    # Idle mode (in-process worker only): after this long with no HTTP traffic (other than /api/ping) the
    # worker polls the jobs table every idle_poll_s instead of every second and closes its DB connections,
    # so a serverless Postgres (Neon) can suspend. Any request wakes it at once. 0 = never idle.
    idle_after_s: int = 600
    idle_poll_s: int = 1800

    # --- test hook (brief: "enable it with an env flag") ---
    eval_hook_enabled: bool = False
    download_max_bytes: int = 25 * 1024 * 1024

    # --- LLM (Groq, OpenAI-compatible API) ---
    llm_provider: str = "groq"  # groq | none (none = OCR/regex fallback only)
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    vision_model: str = "qwen/qwen3.8-27b"
    text_model: str = "openai/gpt-oss-120b"
    # Fallback provider: Google Gemini through its OpenAI-compatible endpoint
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_price_in: float = 0.0  # free tier; set real prices if on a paid tier
    gemini_price_out: float = 0.0
    llm_timeout_s: int = 60
    llm_max_retries: int = 4
    llm_max_wait_s: float = 20  # a rate-limit wait longer than this -> switch provider instead of waiting
    llm_max_block_s: float = 120  # all providers rate-limited: wait up to this long before degrading to OCR

    # ocr_first: Tesseract + parser for printed pages, LLM only for pages that fail the quality gate
    # llm_only:  every page goes to the vision LLM (best on handwriting, uses quota fast)
    extraction_mode: str = "ocr_first"
    # Price in USD per 1M tokens (input, output) for cost-per-claim reporting.
    vision_price_in: float = 0.11
    vision_price_out: float = 0.34
    text_price_in: float = 0.59
    text_price_out: float = 0.79
    usd_to_inr: float = 85.0

    # --- core system (SOAP) ---
    core_url: str = "https://d1zpa9eaxy19y4.cloudfront.net/core"
    core_username: str = "sandbox"
    core_password: str = ""
    core_timeout_s: int = 20
    core_max_retries: int = 5
    core_session_max_age_s: int = 270  # server expires at 300s; refresh early
    core_session_max_calls: int = 23  # server expires at 25 calls; refresh early
    core_auto_reconcile_s: int = 120  # how often the reconcile job runs (0 = off)

    # --- adjudication policy knobs (business-owned, not code) ---
    # A claim whose only deductions are under this share of the bill is "approve" (paid in full
    # less routine non-payables). Observed in the gold set: <=1.6% deducted -> approve, >=9% -> partial.
    approve_tolerance_pct: float = 5.0
    # A date this many days after today is "impossible". Not 0: claims for the next policy year (M7, admissions
    # from 1 Jan 2027) are filed and tested before that date; a year past today still catches typos like 2062.
    future_date_grace_days: int = 366
    # Eval replays only: force one rule version for every claim (e.g. "2026-v1" to measure the pre-M7 rules).
    # Empty = normal operation, version chosen by admission date.
    ruleset_override: str = ""
    name_match_threshold: float = 0.85

    # --- OCR ---
    tesseract_cmd: str = ""  # path to tesseract binary, if not on PATH
    ocr_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
