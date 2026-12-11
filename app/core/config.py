from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Task Tracker API"
    app_env: str = "development"
    debug: bool = False

    database_url: str

    jwt_secret_key: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7

    auth_register_limit: int = Field(default=5, ge=1)
    auth_login_limit: int = Field(default=20, ge=1)
    auth_account_limit: int = Field(default=5, ge=1)
    auth_refresh_limit: int = Field(default=30, ge=1)

    bcrypt_rounds: int = Field(default=12, ge=4, le=16)


@lru_cache
def get_settings() -> Settings:
    return Settings()
