from functools import lru_cache
from pathlib import Path
from typing import Literal
import re

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


from .providers.openrouter_routing import (
    FAST_MODEL, GENERATION_MODEL, RECOMMENDATION_MODEL, RERANK_MODEL, VERIFICATION_MODEL, VISION_MODEL,
    OutputLimits,
)


class Settings(BaseSettings):
    answer_quality_pass_threshold: float = Field(default=1.0, gt=0, le=1)
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["pretty", "json"] = "pretty"
    log_color: bool = True

    google_client_id: str = ""
    mongodb_uri: str = ""
    mongodb_database: str = "citewise"
    jwt_secret: str = Field(default="", min_length=32, validate_default=False)
    citewise_demo_mode: bool = False
    # Review-only by default: automatic rewriting for similarity has not passed live validation.
    orchestra_automatic_originality_revision_enabled: bool = False
    # Experimental model-written correction proposals for flagged claims; manual author corrections never need this.
    orchestra_ai_claim_correction_enabled: bool = False
    # Author-requested, evidence-grounded rewrites of one flagged passage. Each is only a proposal: it is checked
    # (citations, claim verification, preservation, originality recheck) and changes nothing until the author approves.
    orchestra_originality_rewrite_proposals_enabled: bool = False
    orchestra_latex_image: str = ""
    orchestra_latex_socket: str = ""
    # Optional parent folder for sandbox build directories. It must be shared with the container runtime
    # (Colima and Docker Desktop on macOS share only $HOME by default, not the system temp folder).
    orchestra_latex_workdir: str = ""
    # Bounded LaTeX compilation: concurrent sandboxes (384 MB each) and requests allowed to wait for one.
    orchestra_latex_concurrency: int = Field(default=1, ge=1, le=4)
    orchestra_latex_queue: int = Field(default=2, ge=0, le=10)
    studio_ollama_enabled: bool = False
    studio_ollama_url: str = "http://127.0.0.1:11434"
    studio_ollama_model: str = "deepseek-r1:8b"
    ollama_shared_minute_requests: int = Field(default=0, ge=0, le=60)
    ollama_pilot_admin_only: bool = False
    ollama_owner_minute_requests: int = Field(default=0, ge=0, le=59)
    # Fair scheduling between research answers and manuscript jobs on the shared local model. Off by default:
    # the single slot, queue and start limits are unchanged; only waiting order and wait limits differ when on.
    ollama_fair_scheduling_enabled: bool = False
    ollama_interactive_wait_seconds: int = Field(default=90, ge=1, le=300)
    ollama_background_wait_seconds: int = Field(default=60, ge=1, le=120)
    studio_ollama_context_tokens: int = Field(default=8192, ge=4096, le=8192)
    studio_ollama_output_tokens: int = Field(default=1100, ge=256, le=1800)
    studio_ollama_timeout_seconds: int = Field(default=150, ge=10, le=200)
    studio_ollama_think: bool = False
    studio_refine_connection_retries: int = Field(default=2, ge=0, le=5)
    studio_refine_connection_retry_seconds: int = Field(default=15, ge=5, le=60)
    studio_refine_queue_timeout_seconds: int = Field(default=180, ge=30, le=600)
    # Refine & Polish may use its own installed local model (an instruction model suits editing better than a
    # reasoning model). Empty: refinement uses studio_ollama_model. Manuscript writing and Research Q&A are unaffected.
    studio_refine_ollama_model: str = Field(default="", max_length=80)
    studio_gemini_enabled: bool = False
    studio_gemini_api_key: SecretStr | None = None
    studio_gemini_project: str = ""
    studio_gemini_minute_requests: int = Field(default=0, ge=0, le=1000)
    studio_gemini_daily_requests: int = Field(default=0, ge=0, le=2000)
    studio_gemini_minute_input_tokens: int = Field(default=0, ge=0)
    studio_gemini_daily_tokens: int = Field(default=0, ge=0)
    studio_gemini_daily_micros: int = Field(default=0, ge=0)
    studio_groq_enabled: bool = False
    studio_groq_free_confirmed: bool = False
    studio_groq_trial_passed: bool = False
    studio_groq_api_key: SecretStr | None = None
    studio_groq_organization: str = ""
    studio_groq_minute_requests: int = Field(default=0, ge=0, le=30)
    studio_groq_daily_requests: int = Field(default=0, ge=0, le=1000)
    studio_groq_minute_tokens: int = Field(default=0, ge=0, le=8000)
    studio_groq_daily_tokens: int = Field(default=0, ge=0, le=200000)
    citewise_demo_mongodb_uri: str = "mongodb://127.0.0.1:27017"
    citewise_demo_database: str = "citewise_demo_mentor"
    citewise_demo_jwt_secret: SecretStr | None = None
    allowed_origins: str = "http://localhost:5173"
    session_cookie_secure: bool = False
    session_cookie_name: str = "citewise_session"
    session_duration_minutes: int = Field(default=60, ge=5, le=1440)  # inactivity timeout (sliding)
    session_max_hours: int = Field(default=12, ge=1, le=24)  # absolute limit after sign-in
    storage_directory: Path = Path(__file__).resolve().parents[1] / "storage"
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: SecretStr | None = None
    max_pdf_size_mb: int = Field(default=25, ge=1, le=25)
    max_pdf_pages: int = Field(default=300, ge=1, le=1000)
    max_pdf_characters: int = Field(default=2_000_000, ge=1000)
    # Small batches keep the embedding peak low on a 2 GB server (measured: 8 is also faster than 32 on CPU).
    embedding_batch_size: int = Field(default=8, ge=1, le=64)
    openrouter_api_key: SecretStr | None = None
    openrouter_generation_model: str = GENERATION_MODEL
    openrouter_external_generation_model: str = ""
    openrouter_verification_model: str = VERIFICATION_MODEL
    openrouter_structured_fallback_model: str = FAST_MODEL
    openrouter_recommendation_model: str = RECOMMENDATION_MODEL
    openrouter_generation_fallback: str | None = None
    openrouter_rerank_model: str = RERANK_MODEL
    openrouter_rerank_enabled: bool = False
    openrouter_vision_model: str = VISION_MODEL
    openrouter_vision_enabled: bool = False
    openrouter_require_zdr: bool = False
    openrouter_simple_max_tokens: int = Field(default=OutputLimits.simple, ge=600, le=1200)
    openrouter_research_max_tokens: int = Field(default=OutputLimits.research, ge=1500, le=8192)
    openrouter_external_max_tokens: int = Field(default=OutputLimits.external, ge=1500, le=8192)
    openrouter_assessment_max_tokens: int = Field(default=OutputLimits.assessment, ge=2048, le=8192)
    openrouter_verification_max_tokens: int = Field(default=OutputLimits.verification, ge=4096, le=8192)
    openrouter_recommendation_max_tokens: int = Field(default=OutputLimits.recommendations, ge=768, le=3072)
    openrouter_daily_limit: int = Field(default=50, ge=1, le=50)
    openrouter_minute_limit: int = Field(default=20, ge=1, le=20)
    openrouter_research_dispatch_limit: int = Field(default=8, ge=1, le=20)
    answer_timeout_seconds: int = Field(default=120, ge=10, le=300)
    # Research Q&A provider, chosen independently of Research Studio. "ollama" is for local testing only and connects
    # to a loopback server; it never falls back to a paid provider.
    research_qa_provider: Literal["openrouter", "ollama"] = "openrouter"
    research_qa_ollama_url: str = "http://127.0.0.1:11434"
    research_qa_ollama_model: str = "deepseek-r1:8b"
    # Measured locally: one evidence assessment took 137 s (1,635 in / 707 out tokens); 180 s timed out on another.
    research_qa_ollama_timeout_seconds: int = Field(default=300, ge=30, le=600)
    research_qa_ollama_context_tokens: int = Field(default=8192, ge=4096, le=32768)
    tavily_api_key: SecretStr | None = None
    openalex_api_key: SecretStr | None = None
    ncbi_api_key: SecretStr | None = None
    crossref_contact_email: str = ""

    @model_validator(mode="after")
    def validate_pdf_storage(self) -> "Settings":
        if self.ollama_pilot_admin_only and not self.ollama_shared_minute_requests:
            raise ValueError("The Ollama pilot requires a shared request limit.")
        if self.ollama_owner_minute_requests and self.ollama_owner_minute_requests >= self.ollama_shared_minute_requests:
            raise ValueError("The per-account limit must be below the shared request limit.")
        if (self.ollama_fair_scheduling_enabled
                and self.ollama_background_wait_seconds + self.studio_ollama_timeout_seconds > 230):
            # A queued manuscript call must start and finish inside its run's four-minute lease, or another worker
            # could claim the same run while the call is still pending.
            raise ValueError("The background wait plus the Studio call timeout must stay within the run lease.")
        if self.studio_ollama_enabled and (self.citewise_demo_mode or self.studio_gemini_enabled or self.studio_groq_enabled):
            raise ValueError("Local Ollama requires regular Studio with Gemini and Groq disabled.")
        if self.studio_groq_enabled and (self.citewise_demo_mode or self.studio_gemini_enabled or not all((
            self.studio_groq_free_confirmed, self.studio_groq_trial_passed, self.studio_groq_organization.strip(),
            self.studio_groq_api_key and self.studio_groq_api_key.get_secret_value().strip(),
            self.studio_groq_minute_requests, self.studio_groq_daily_requests,
            self.studio_groq_minute_tokens, self.studio_groq_daily_tokens,
        ))):
            raise ValueError("Studio Groq requires a confirmed Free organization, credential, verified limits, and a passed live trial. Enable only one Studio provider.")
        if self.studio_gemini_enabled and (self.citewise_demo_mode or not all((
            self.studio_gemini_api_key and self.studio_gemini_api_key.get_secret_value().strip(),
            self.studio_gemini_project.strip(), self.studio_gemini_minute_requests, self.studio_gemini_daily_requests,
            self.studio_gemini_minute_input_tokens, self.studio_gemini_daily_tokens, self.studio_gemini_daily_micros,
        ))):
            raise ValueError("Studio Gemini requires an explicit Cloud project, credential, and positive budgets.")
        if self.citewise_demo_mode:
            if (not re.fullmatch(r"citewise_demo_[a-z0-9_-]{1,40}", self.citewise_demo_database)
                    or self.citewise_demo_database == self.mongodb_database):
                raise ValueError("Demo mode requires a separate citewise_demo_* database.")
            secret = self.citewise_demo_jwt_secret.get_secret_value() if self.citewise_demo_jwt_secret else ""
            if len(secret) < 32 or secret == self.jwt_secret:
                raise ValueError("Demo mode requires a separate session secret of at least 32 characters.")
            self.session_cookie_name = "citewise_demo_session"
            return self
        if not (self.mongodb_uri and self.jwt_secret and self.google_client_id):
            raise ValueError("The MongoDB URI, Google client ID, and session secret are required.")
        if not (
            self.cloudinary_cloud_name and self.cloudinary_api_key
            and self.cloudinary_api_secret and self.cloudinary_api_secret.get_secret_value()
        ):
            raise ValueError("Cloudinary storage requires a cloud name, API key, and API secret.")
        return self

    @property
    def session_signing_secret(self) -> str:
        if self.citewise_demo_mode and self.citewise_demo_jwt_secret is not None:
            return self.citewise_demo_jwt_secret.get_secret_value()
        return self.jwt_secret

    @property
    def data_directory(self) -> Path:
        if self.citewise_demo_mode:
            return self.storage_directory / "citewise-demo" / self.citewise_demo_database
        return self.storage_directory

    @property
    def openrouter_output_limits(self) -> OutputLimits:
        return OutputLimits(self.openrouter_simple_max_tokens, self.openrouter_research_max_tokens,
                            self.openrouter_external_max_tokens, self.openrouter_assessment_max_tokens,
                            self.openrouter_verification_max_tokens, self.openrouter_recommendation_max_tokens)

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
