"""MailMind AI Flask application factory."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from flask import Flask

from .extensions import csrf, db, migrate


def _configure_oauthlib_transport(app: Flask) -> None:
    """Permit HTTP OAuth callbacks only for local debug development."""
    redirect_uri = urlsplit(str(app.config.get("GOOGLE_REDIRECT_URI", "")))
    is_loopback = redirect_uri.hostname in {"localhost", "127.0.0.1", "::1"}
    local_debug_http = (
        app.config.get("DEBUG", False)
        and redirect_uri.scheme == "http"
        and is_loopback
    )
    if local_debug_http:
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
    else:
        os.environ.pop("OAUTHLIB_INSECURE_TRANSPORT", None)


def create_app(config_class: type | None = None) -> Flask:
    # Local commands should use this checkout's .env consistently; deployed
    # Vercel instances must keep their managed environment variables in charge.
    is_vercel = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
    project_root = Path(__file__).resolve().parent.parent
    env_file = project_root / ".env"
    load_dotenv(dotenv_path=env_file, override=not is_vercel)
    if config_class is None:
        from config import Config

        config_class = Config
    app_options = {
        "instance_relative_config": True,
        # Service rewrites can route /static requests through Flask, so resolve
        # the public assets from the repository root explicitly.
        "static_folder": str(project_root / "public" / "static"),
    }
    configured_instance_path = os.getenv("FLASK_INSTANCE_PATH")
    if configured_instance_path:
        app_options["instance_path"] = configured_instance_path
    elif os.getenv("VERCEL"):
        app_options["instance_path"] = "/tmp/mailmind"
    app = Flask(__name__, **app_options)
    app.config.from_object(config_class)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    _configure_oauthlib_transport(app)
    if (
        not app.config.get("DEBUG", False)
        and app.config["SECRET_KEY"] == "local-development-key-change-before-deploy"
    ):
        raise RuntimeError("Set a private SECRET_KEY before running MailMind outside debug mode.")
    if not app.config.get("DEBUG", False) and not app.config.get("TOKEN_ENCRYPTION_KEY"):
        raise RuntimeError("Set TOKEN_ENCRYPTION_KEY before running MailMind outside debug mode.")
    if os.getenv("VERCEL_ENV") in {"preview", "production"} and app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:"):
        raise RuntimeError("Set DATABASE_URL to a persistent PostgreSQL database before deploying MailMind to Vercel.")

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    from . import models  # noqa: F401
    from .blueprints.auth import auth_bp
    from .blueprints.dashboard import dashboard_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)

    @app.get("/health")
    def health():
        return {"status": "ok"}, 200

    return app

