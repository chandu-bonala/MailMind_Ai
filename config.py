"""Environment-backed application configuration."""

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "sqlite:///mailmind.db")
    # MailMind uses synchronous Flask-SQLAlchemy sessions. If a provider gives
    # an asyncpg URL, keep its host/credentials but use the installed sync driver.
    if url.startswith("postgresql+asyncpg://"):
        return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


class Config:
    DEBUG = os.getenv("FLASK_DEBUG", "0").lower() in {"1", "true", "yes"}
    SECRET_KEY = os.getenv("SECRET_KEY", "local-development-key-change-before-deploy")
    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    GOOGLE_CLIENT_SECRETS_FILE = os.getenv(
        "GOOGLE_CLIENT_SECRETS_FILE", str(BASE_DIR / "credentials.json")
    )
    GOOGLE_CLIENT_CONFIG_JSON = os.getenv("GOOGLE_CLIENT_CONFIG_JSON", "")
    GOOGLE_REDIRECT_URI = os.getenv(
        "GOOGLE_REDIRECT_URI", "http://127.0.0.1:5000/auth/google/callback"
    )
    TOKEN_ENCRYPTION_KEY = os.getenv("TOKEN_ENCRYPTION_KEY", "")
    MAILMIND_MAX_EMAILS = min(max(int(os.getenv("MAILMIND_MAX_EMAILS", "20")), 1), 50)
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    MAILMIND_GREETING_NAME = os.getenv("MAILMIND_GREETING_NAME", "Chandu").strip() or "Chandu"
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
    MAILMIND_DAILY_DIGEST_MAX = min(max(int(os.getenv("MAILMIND_DAILY_DIGEST_MAX", "200")), 1), 500)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv(
        "SESSION_COOKIE_SECURE", "0" if DEBUG else "1"
    ).lower() in {"1", "true", "yes"}
    WTF_CSRF_TIME_LIMIT = 3600

