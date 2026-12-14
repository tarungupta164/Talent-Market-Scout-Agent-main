"""Settings from .env and every limit in one place (see docs/04-LLD.md section 6)."""

from pydantic import AliasChoices, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_QUESTIONS = 3
MAX_CLARIFY_ROUNDS = 2
MAX_PLAN_REVISIONS = 2
MIN_POSTINGS = 30
MAX_BROADEN_ROUNDS = 2
MAX_AGENT_TURNS_PER_ROUND = 4
MAX_TOOL_CALLS_PER_ROUND = 6
MAX_PARALLEL_BATCHES = 4
MAX_PAGES_PER_CALL = 2
RESULTS_PER_PAGE = 50
MAX_API_REQUESTS_PER_RUN = 30
MIN_SECONDS_BETWEEN_REQUESTS = 2.5
HTTP_TIMEOUT_SECONDS = 15
HTTP_MAX_RETRIES = 2
MAX_POSTINGS = 400
BATCH_SIZE = 20
DESCRIPTION_CHARS = 600
MIN_RELEVANT_FOR_OUTLOOK = 5  # fewer matching postings: say so, do not rate the market
MIN_SALARY_SAMPLES = 5
# outlook rule: a large, fresh volume is hard to fill; many employers or postings is competitive
HARD_TO_FILL_MIN_POSTINGS = 150
HARD_TO_FILL_MIN_RECENT_7D = 0.4
COMPETITIVE_MIN_EMPLOYERS = 15
COMPETITIVE_MIN_POSTINGS = 50
DEFAULT_MAX_DAYS_OLD = 30
MAX_REQUEST_CHARS = 300


class ConfigError(Exception):
    """A setting is missing or wrong. The message names it."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    adzuna_app_id: str
    adzuna_app_key: SecretStr
    openrouter_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("OPENROUTER_API_KEY", "OPEN_ROUTER_API_KEY")
    )
    gemini_api_key: SecretStr | None = None
    llm_model: str = Field("openai/gpt-4o-mini", validation_alias=AliasChoices("LLM_MODEL", "OPEN_ROUTER_MODEL"))
    fallback_model: str = "google/gemini-3.5-flash"
    mongodb_uri: SecretStr | None = None
    log_level: str = "INFO"


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as e:
        names = ", ".join(str(err["loc"][0]).upper() for err in e.errors())
        raise ConfigError(f"Missing or invalid settings in .env: {names}") from None
