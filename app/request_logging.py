"""Helpers for avoiding secrets in HTTP access logs."""


def redact_oauth_callback_path(path: str) -> str:
    """Remove callback query parameters, which contain one-time OAuth codes."""
    if path.partition("?")[0] == "/auth/google/callback":
        return "/auth/google/callback"
    return path

