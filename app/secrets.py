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

"""Secure secret management via Google Cloud Secret Manager with local env fallback."""

from __future__ import annotations

import os
import time
from typing import Any

from app.observability.logging import get_logger
from app.observability.pii import register_secret_value
from app.observability.tracing import traced_span

_logger = get_logger("secrets")


class SecretManagerProvider:
    """Fetches secrets from environment variables or Google Cloud Secret Manager.

    Secrets are cached in memory for a short TTL, never logged, and registered
    with the PII/secret redactor so accidental exposure is scrubbed automatically.
    """

    def __init__(
        self,
        *,
        project_id: str | None = None,
        secret_prefix: str = "goal-pilot",
        ttl_seconds: int = 300,
        client: Any | None = None,
    ) -> None:
        self._project_id = project_id or os.environ.get("GOOGLE_CLOUD_PROJECT")
        self._secret_prefix = secret_prefix
        self._ttl_seconds = ttl_seconds
        self._client = client
        self._cache: dict[str, tuple[str, float]] = {}

    def _get_client(self) -> Any | None:
        if self._client is not None:
            return self._client
        if not self._project_id or self._project_id == "YOUR_PROJECT_ID":
            return None
        try:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
            return self._client
        except Exception as exc:
            _logger.warning(
                "Secret Manager client unavailable; relying on env fallback",
                extra={
                    "event_type": "secret_client_unavailable",
                    "structured_data": {"reason": type(exc).__name__},
                },
            )
            return None

    def get_secret(
        self,
        env_name: str,
        *,
        secret_id: str | None = None,
        default: str | None = None,
    ) -> str | None:
        """Resolve a secret from env first, then GCP Secret Manager, else default."""
        with traced_span("goal_pilot.secret.fetch", {"secret.env_name": env_name}):
            if env_value := os.environ.get(env_name):
                register_secret_value(env_value)
                return env_value

            now = time.monotonic()
            resolved_id = secret_id or (
                f"{self._secret_prefix}-{env_name.lower().replace('_', '-')}"
            )
            if resolved_id in self._cache:
                cached_val, expires_at = self._cache[resolved_id]
                if now < expires_at:
                    return cached_val

            client = self._get_client()
            if client is not None and self._project_id:
                resource_name = (
                    f"projects/{self._project_id}/secrets/{resolved_id}/versions/latest"
                )
                try:
                    response = client.access_secret_version(
                        request={"name": resource_name}
                    )
                    secret_val = response.payload.data.decode("utf-8")
                    register_secret_value(secret_val)
                    self._cache[resolved_id] = (secret_val, now + self._ttl_seconds)
                    _logger.info(
                        "Loaded secret from Secret Manager",
                        extra={
                            "event_type": "secret_loaded",
                            "structured_data": {"secret_id": resolved_id},
                        },
                    )
                    return secret_val
                except Exception as exc:
                    _logger.warning(
                        "Failed to fetch secret from Secret Manager",
                        extra={
                            "event_type": "secret_fetch_failed",
                            "structured_data": {
                                "secret_id": resolved_id,
                                "error_type": type(exc).__name__,
                            },
                        },
                    )

            if default is not None:
                register_secret_value(default)
            return default

    def clear_cache(self) -> None:
        """Clear the in-memory secret cache."""
        self._cache.clear()
