from __future__ import annotations

import json
import logging
from datetime import datetime

import boto3
from botocore.config import Config as BotoConfig

from lingua_calc.config import Settings
from lingua_calc.nlp.claude import LOGS_DIR, MAX_OUTPUT_TOKENS, SYSTEM_PROMPT, ChunkedClaudeProvider

logger = logging.getLogger(__name__)


class BedrockClaudeProvider(ChunkedClaudeProvider):
    """Claude through Amazon Bedrock (``LINGUA_PROVIDER=bedrock``, the default)."""

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__(settings)
        # Configure boto3 client with a larger read timeout to handle big files
        botocore_cfg = BotoConfig(
            read_timeout=self._settings.bedrock_timeout_seconds,
            connect_timeout=10,
            # Adaptive retries back off automatically if parallel calls hit
            # Bedrock throttling limits.
            retries={"max_attempts": 5, "mode": "adaptive"},
        )
        # Use credentials from .env / Settings if present; otherwise fall back to
        # boto3's default chain (env vars / ~/.aws / IAM role) so a developer's
        # existing setup keeps working.
        client_kwargs = {
            "region_name": self._settings.aws_region,
            "config": botocore_cfg,
        }
        if self._settings.aws_access_key_id and self._settings.aws_secret_access_key:
            client_kwargs["aws_access_key_id"] = self._settings.aws_access_key_id
            client_kwargs["aws_secret_access_key"] = self._settings.aws_secret_access_key
        self._client = boto3.client("bedrock-runtime", **client_kwargs)

    def _invoke(self, user_message: str) -> tuple[str, str | None]:
        # Bedrock's own request envelope: `anthropic_version` here is Bedrock's
        # body-format version, not the Claude API version the SDK sends, which
        # is why `temperature` is still accepted on this path.
        body = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": MAX_OUTPUT_TOKENS,
            "temperature": 0.1,
            "system": SYSTEM_PROMPT,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": user_message}],
                }
            ],
        }
        resp = self._client.invoke_model(
            modelId=self._settings.bedrock_model_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        body_bytes = resp["body"].read()
        try:
            payload = json.loads(body_bytes)
        except Exception as e:
            logger.exception("Failed to parse Bedrock response body: %s", e)
            (LOGS_DIR / "bedrock_raw_failures.bin").write_bytes(body_bytes)
            raise

        parts = payload.get("content") or []
        model_text = ""
        if parts and parts[0].get("type") == "text":
            model_text = parts[0].get("text") or ""
        else:
            logger.warning("Unexpected Bedrock response shape; persisting payload.")
            (LOGS_DIR / f"bedrock_unexpected_{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}.json").write_text(
                json.dumps({"resp": payload, "input_len": len(user_message)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            raise RuntimeError("Unexpected Bedrock response shape.")

        self._note_model(self._settings.bedrock_model_id)
        self._log_call({
            "provider": "bedrock",
            "model_id": self._settings.bedrock_model_id,
            "input_len": len(user_message),
            "payload": payload,
            "model_text": model_text,
            "stop_reason": payload.get("stop_reason"),
        })

        return model_text, payload.get("stop_reason")
