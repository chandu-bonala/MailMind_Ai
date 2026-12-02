"""Run the local MailMind development server without the Flask CLI reloader."""

from wsgi import app
from app.telegram_scheduler import start_background_scheduler
from werkzeug.serving import WSGIRequestHandler

from app.request_logging import redact_oauth_callback_path


class MailMindRequestHandler(WSGIRequestHandler):
    """Do not write OAuth codes or state values into development access logs."""

    def log_request(self, code="-", size="-"):
        original_path = self.path
        self.path = redact_oauth_callback_path(original_path)
        try:
            super().log_request(code, size)
        finally:
            self.path = original_path


if __name__ == "__main__":
    start_background_scheduler(app)
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=app.config.get("DEBUG", False),
        use_reloader=False,
        request_handler=MailMindRequestHandler,
    )
