import os
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()


@lru_cache
def get_settings():
    return Settings()


class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "mysql+pymysql://root@localhost:3306/medical_dashboard?charset=utf8mb4",
    )
    session_secret: str = os.getenv("SESSION_SECRET", "dev-insecure-change-me")
    encryption_key: str = os.getenv("ENCRYPTION_KEY", "my_secure_medical_crm_key_2026")
    ai_api_key: str = os.getenv("AI_API_KEY", "")
    ai_api_url: str = os.getenv(
        "AI_API_URL",
        "https://ce.smsgupshup.com/ai/ai_studio/api/agents/8/chat/stream",
    )
    app_debug: bool = os.getenv("APP_DEBUG", "false").lower() in ("1", "true", "yes")
