import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.extensions import db


class TestConfig:
    TESTING = True
    SECRET_KEY = "test-secret-only"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    TOKEN_ENCRYPTION_KEY = Fernet.generate_key().decode("ascii")
    GOOGLE_CLIENT_SECRETS_FILE = "credentials.json"
    GOOGLE_REDIRECT_URI = "http://localhost/auth/google/callback"
    MAILMIND_MAX_EMAILS = 20
    WTF_CSRF_ENABLED = False


@pytest.fixture
def app():
    application = create_app(TestConfig)
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()

