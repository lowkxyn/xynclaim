"""Check a shared server code and its label, and keep the code out of logs."""
from __future__ import annotations

import re


def normalize_server_code(value: str) -> str:
    """Validate without assuming DBOG's undocumented code alphabet."""
    code = value.strip()
    if not code:
        raise ValueError("Enter the shared server code before starting")
    if len(code) > 64:
        raise ValueError("Shared server codes can't exceed 64 characters")
    if not code.isascii() or any(character.isspace() for character in code):
        raise ValueError("Shared server codes must use visible ASCII characters without spaces")
    if not all(33 <= ord(character) <= 126 for character in code):
        raise ValueError("Shared server code contains unsupported characters")
    return code


def normalize_profile_name(value: str, access_mode: str, server_code: str = "") -> str:
    default = "Shared private server" if access_mode == "shared" else "My private server"
    name = value.strip() or default
    if len(name) > 40 or any(not character.isprintable() for character in name):
        raise ValueError(
            "Server label must be valid one-line text and no more than 40 characters"
        )
    if server_code and server_code.casefold() in name.casefold():
        raise ValueError("Server label can't contain the private server code")
    return name


def _pattern(secret: str) -> re.Pattern[str]:
    """Also the code the way OCR reads it: in other capitals, or with a space somewhere."""
    return re.compile(r"\s*".join(map(re.escape, secret)), re.IGNORECASE)


def redact_secret(value: str, secret: str) -> str:
    return _pattern(secret).sub("[REDACTED]", value) if secret else value


def contains_secret(value: str, secret: str) -> bool:
    return bool(secret) and _pattern(secret).search(value) is not None
