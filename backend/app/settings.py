from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "NEXUS Creator AI"
    app_env: str = "development"
    secret_key: str = "development-only-change-me"
    database_url: str = "sqlite:///./nexus_creator.db"
    app_base_url: str = "http://localhost:8000"
    owner_email: str = ""
    contact_email: str = ""
    trial_days: int = 3
    weekly_price_usd: int = 6
    monthly_price_usd: int = 20
    yearly_price_usd: int = 199
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    smtp_use_tls: bool = True
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    ton_receiver_address: str = "UQDSZ-PzGJ5aMUNJJ0QzS7Uyj4JbA-B1MlKJhiULGRCL9g2-"
    toncenter_api_key: str = ""
    ton_payment_network: str = "mainnet"
    openai_api_key: str = ""
    openai_model: str = "gpt-6-luna"
    image_provider_api_key: str = ""
    tts_provider_api_key: str = ""
    object_storage_bucket: str = ""


settings = Settings()
