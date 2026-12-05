from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "NEXUS Creator AI"
    app_env: str = "development"
    secret_key: str = "development-only-change-me"
    database_url: str = "sqlite:///./nexus_creator.db"
    owner_email: str = ""
    trial_days: int = 3
    monthly_price_usd: int = 20
    yearly_price_usd: int = 199
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    openai_api_key: str = ""
    image_provider_api_key: str = ""
    tts_provider_api_key: str = ""
    object_storage_bucket: str = ""


settings = Settings()
