from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Database
    database_url: str = "postgresql+asyncpg://chief:chief@localhost:5432/chief_of_staff"
    database_pool_size: int = 5
    database_echo: bool = False

    # Telegram
    telegram_bot_token: SecretStr = SecretStr("changeme")
    telegram_authorized_user_id: int = 0

    # LLM
    anthropic_api_key: SecretStr = SecretStr("changeme")
    openai_api_key: SecretStr = SecretStr("changeme")

    # Search
    tavily_api_key: SecretStr = SecretStr("changeme")

    # Banking
    fintoc_api_key: SecretStr = SecretStr("changeme")

    # Gmail API (N26 email parser)
    gmail_client_id: str = ""
    gmail_client_secret: SecretStr = SecretStr("")
    gmail_refresh_token: SecretStr = SecretStr("")

    # Evaluator
    evaluator_model: str = "gpt-5.4"

    # Audio
    audio_storage_path: Path = Path("./data/audio")

    # Transcription (faster-whisper)
    whisper_model: str = "base"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    # TTS (OpenAI)
    tts_model: str = "tts-1"
    tts_voice: str = "alloy"

    # Logging
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
