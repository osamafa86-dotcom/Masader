"""Runtime settings, read from environment variables prefixed with MARSAD_."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MARSAD_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://marsad:marsad@localhost:5432/marsad"
    secret_key: str = "dev-insecure-change-me"  # encrypts stored 2FA secrets; set a long random value in production
    require_editor_2fa: bool = False
    storage_dir: str = "./storage"

    # Site policy
    site_name: str = "مصادر"
    site_url: str = "http://localhost:3000"
    site_commercial: bool = False
    contact_email: str = "editor@example.org"

    # HTTP politeness
    user_agent: str = "MarsadBot/0.1 (+{site_url}; {contact_email})"
    per_host_delay_s: float = 5.0
    http_timeout_s: float = 30.0

    # AI
    llm_backend: str = "anthropic"  # "anthropic" | "gemini" | "fake"
    gemini_api_key: str = ""  # also read from GEMINI_API_KEY
    gemini_model: str = "gemini-3.8-flash"  # translation, summaries; Claude model names in the settings below map here
    gemini_model_light: str = "gemini-3.5-flash-lite"  # classification (the Haiku slot)
    model_translate: str = "claude-opus-5-5"
    model_summarize: str = "claude-opus-5-5"
    model_classify: str = "claude-haiku-5-5"
    model_judge: str = "claude-sonnet-5-5"
    effort_translate: str = "medium"
    effort_classify: str = "low"
    qa_llm_judge: bool = False
    chunk_words: int = 1800
    translate_threads: int = 4  # parts of one long text sent to the model at the same time
    batch_enabled: bool = True  # translate non-urgent items through Message Batches at half price
    batch_max_importance: int = 3
    batch_max_docs: int = 50
    daily_budget_usd: float = 15.0

    # Embeddings (semantic search, related items)
    embed_backend: str = "auto"  # auto | voyage | gemini | fake | none
    embed_model: str = "voyage-3.5"
    voyage_api_key: str = ""
    gemini_embed_model: str = "gemini-embedding-2"
    semantic_min_similarity: float = 0.0  # 0 = the threshold measured for the backend in use

    # Email (newsletter)
    mail_backend: str = "auto"  # auto | smtp | fake | none
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    smtp_from: str = "مصادر <newsletter@example.org>"
    mail_batch: int = 50
    fake_mail_dir: str = ""  # with mail_backend=fake: write outgoing mail here for local development

    # Quality evaluation
    golden_dir: str = "./golden"  # editor-reviewed references added with `marsad eval add`
    eval_runs_dir: str = "./eval_runs"

    # Editorial policy
    review_min_importance: int = 3  # with auto_publish: items at or above this wait for an editor (6 = none)
    auto_publish: bool = False
    auto_publish_min_importance: int = 2  # below this (news briefs, podcast teasers) an item is never published by itself
    review_on_notes: bool = True  # with auto_publish: items carrying translator's notes wait for an editor
    max_quote_words: int = 150

    # Monitoring
    alert_emails: str = ""  # comma-separated; alerts are emailed here
    worker_stale_minutes: int = 10
    sentry_dsn: str = ""

    # Worker
    worker_interval_s: int = 60
    worker_batch: int = 5

    def resolved_user_agent(self) -> str:
        return self.user_agent.format(site_url=self.site_url, contact_email=self.contact_email)


@lru_cache
def get_settings() -> Settings:
    return Settings()
