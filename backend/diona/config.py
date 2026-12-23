from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://diona:diona@localhost:5432/diona"
    secret_key: str = ""          # signs sessions and media links
    encryption_key: str = ""      # Fernet key for stored credentials
    founder_email: str = ""
    founder_password: str = ""    # used once, to create the first account
    public_base_url: str = "http://localhost:3000"
    cookie_secure: bool = False
    data_dir: str = "./data"
    timezone: str = "Asia/Kolkata"

    # models: comma separated preference order among anthropic, openai, gemini
    llm_providers: str = "anthropic,openai,gemini"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-6"
    anthropic_effort: str = "medium"
    openai_api_key: str = ""
    openai_model: str = ""
    openai_input_price: float = 0.0   # USD per 1M tokens, from your provider's price list
    openai_output_price: float = 0.0
    gemini_api_key: str = ""
    gemini_model: str = ""
    gemini_input_price: float = 0.0
    gemini_output_price: float = 0.0

    # research
    brave_search_api_key: str = ""
    google_places_api_key: str = ""

    # media
    openai_image_model: str = ""
    openai_tts_model: str = ""
    openai_tts_voice: str = "alloy"
    fal_api_key: str = ""
    fal_image_model: str = ""
    image_cost_usd: float = 0.05
    tts_cost_usd: float = 0.02
    font_file: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = ""

    # OAuth apps
    google_client_id: str = ""
    google_client_secret: str = ""
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_verify_token: str = ""
    meta_graph_version: str = "v23.0"
    linkedin_client_id: str = ""
    linkedin_client_secret: str = ""
    linkedin_api_version: str = "202509"
    x_client_id: str = ""
    x_client_secret: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
