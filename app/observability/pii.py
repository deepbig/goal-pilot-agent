# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Deterministic PII and credential redaction with optional Cloud DLP hook."""

from __future__ import annotations

import os
import re
import threading
from typing import Any

_REGISTERED_SECRETS_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Private key blocks
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # Google API keys, OpenAI/Stripe-like keys, GitHub tokens, Slack tokens, JWT/Bearer
    (
        re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\b(?:sk|pk|rk)-(?:proj-|live-|test-)?[0-9A-Za-z\-_]{16,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"(?i)\bBearer\s+[0-9A-Za-z\-._~+/]+=*"),
        "Bearer [REDACTED_TOKEN]",
    ),
    # Email addresses
    (
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    # US Social Security Numbers
    (
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED_SSN]",
    ),
    # Credit / debit card-like sequences (13-19 digits with optional spaces/dashes)
    (
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        "[REDACTED_CARD]",
    ),
    # Phone numbers (US/international formats; requires separators or + prefix to avoid plain numbers)
    (
        re.compile(
            r"(?<!\w)(?:\+\d{1,3}[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]\d{3}[\s.\-]\d{4}(?!\w)"
        ),
        "[REDACTED_PHONE]",
    ),
]

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "access_token",
        "auth_token",
        "authorization",
        "password",
        "secret",
        "token",
        "ssn",
        "email",
        "phone",
        "phone_number",
    }
)


def register_secret_value(value: str) -> None:
    """Register a runtime secret so it is always redacted from logs and memory."""
    cleaned = value.strip()
    if len(cleaned) >= 6:
        with _REGISTERED_SECRETS_LOCK:
            _REGISTERED_SECRETS.add(cleaned)


def _redact_with_cloud_dlp(text: str) -> str | None:
    """Best-effort Cloud DLP de-identification when explicitly enabled."""
    if os.environ.get("ENABLE_CLOUD_DLP", "").lower() not in ("1", "true", "yes"):
        return None
    project_id = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
    if not project_id or project_id == "YOUR_PROJECT_ID":
        return None
    try:
        from google.cloud import dlp_v2  # type: ignore[import-not-found]

        client = dlp_v2.DlpServiceClient()
        parent = f"projects/{project_id}/locations/global"
        response = client.deidentify_content(
            request={
                "parent": parent,
                "deidentify_config": {
                    "info_type_transformations": {
                        "transformations": [
                            {
                                "primitive_transformation": {
                                    "replace_with_info_type_config": {}
                                }
                            }
                        ]
                    }
                },
                "inspect_config": {
                    "info_types": [
                        {"name": "EMAIL_ADDRESS"},
                        {"name": "PHONE_NUMBER"},
                        {"name": "US_SOCIAL_SECURITY_NUMBER"},
                        {"name": "CREDIT_CARD_NUMBER"},
                    ]
                },
                "item": {"value": text},
            }
        )
        return str(response.item.value)
    except Exception:
        return None


def redact_text(text: str) -> str:
    """Scrub PII, credentials, and registered runtime secrets from a string."""
    if not text:
        return text

    scrubbed = text
    with _REGISTERED_SECRETS_LOCK:
        secrets_snapshot = sorted(_REGISTERED_SECRETS, key=len, reverse=True)
    for secret in secrets_snapshot:
        if secret in scrubbed:
            scrubbed = scrubbed.replace(secret, "[REDACTED_SECRET]")

    for pattern, replacement in _PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)

    dlp_result = _redact_with_cloud_dlp(scrubbed)
    if dlp_result is not None:
        return dlp_result
    return scrubbed


def redact_pii(value: Any, *, key_name: str | None = None) -> Any:
    """Recursively scrub PII and secret values from strings and structured containers."""
    if key_name and key_name.lower() in _SENSITIVE_KEY_NAMES:
        if isinstance(value, str) and value:
            return "[REDACTED_FIELD]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            str(k): redact_pii(v, key_name=str(k)) for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_pii(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_pii(item) for item in value)
    return value
