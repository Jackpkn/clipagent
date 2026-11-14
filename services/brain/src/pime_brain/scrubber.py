"""System 1 Secret Scrubber, Dedupe Hashing, and Privacy Tier Resolution."""

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any

from pime_brain.config import PrivacyTier
from pime_brain.models import EventIn

# 1. PEM private key blocks (multi-line)
PEM_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9\s_-]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9\s_-]*PRIVATE KEY-----"
)

# 2. URI embedded passwords: scheme://user:pass@host or scheme://:pass@host -> scheme://[REDACTED]@host
URL_PASSWORD_PATTERN = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)(?:[^:\s/@]*):(?:[^@\s/]+)@"
)

# 3. .env secret key-value assignments (including inline, multiline, and semicolon-chained assignments)
ENV_SECRET_PATTERN = re.compile(
    r"(?m)((?:^|(?<=[;&|\s]))\s*(?:export\s+)?(?:[A-Za-z0-9_]*?(?:API_KEY|SECRET|PASSWORD|PASSWD|TOKEN|DATABASE_URL)[A-Za-z0-9_]*|(?:[A-Za-z0-9_]*_)?PASS(?:_[A-Za-z0-9_]*)?)\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^\r\n]+?)(?=\s*(?:&&|\|\||[;|]|\s+&|[\r\n]|$))"
)

# 4. Bearer tokens: Bearer <token> (enforce >= 8 chars so normal phrases like 'Bearer of bad news' are not matched)
BEARER_PATTERN = re.compile(
    r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]{8,}=*"
)

# 5. Vendor API Keys & Tokens
API_KEY_PATTERNS = [
    # OpenAI & Anthropic keys
    re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b"),
    # GitHub Personal & OAuth tokens (ghp_, gho_, ghu_, ghs_, ghr_)
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    # AWS Access Key ID
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # Google API Key
    re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b"),
    # Slack tokens
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-_]{10,}\b"),
]

# Sensitive keys whose string values should always be redacted in payload dictionaries
SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "secret",
    "token",
    "api_key",
    "auth_token",
    "access_token",
    "private_key",
)

SENSITIVE_PERSONAL_SOURCES = {
    "laptop_file",
    "terminal",
    "ai_chat",
    "tori_prompt",
}

BROWSER_TELEMETRY_SOURCES = {
    "browser_search",
    "browser_visit",
}


def scrub_secrets(text: str) -> str:
    """Masks secrets in text including API keys, Bearer headers, passwords, .env, and PEM keys."""
    if not text:
        return ""

    # 1. Mask PEM private keys first
    scrubbed = PEM_PRIVATE_KEY_PATTERN.sub("[REDACTED_PRIVATE_KEY]", text)

    # 2. Mask URL embedded passwords
    scrubbed = URL_PASSWORD_PATTERN.sub(r"\1[REDACTED]@", scrubbed)

    # 3. Mask .env secret assignments
    scrubbed = ENV_SECRET_PATTERN.sub(r"\1[REDACTED]", scrubbed)

    # 4. Mask Bearer authorization tokens
    scrubbed = BEARER_PATTERN.sub(r"\1[REDACTED]", scrubbed)

    # 5. Mask vendor API keys
    for pattern in API_KEY_PATTERNS:
        scrubbed = pattern.sub("[REDACTED]", scrubbed)

    return scrubbed


def scrub_payload(value: Any) -> Any:
    """Recursively scrub string values and redact values of sensitive keys in payloads."""
    if isinstance(value, str):
        return scrub_secrets(value)
    if isinstance(value, dict):
        scrubbed_dict: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            k_lower = k_str.lower()
            k_clean = scrub_secrets(k_str)
            if any(sub in k_lower for sub in SENSITIVE_KEY_SUBSTRINGS) and isinstance(v, str):
                scrubbed_dict[k_clean] = "[REDACTED]"
            else:
                scrubbed_dict[k_clean] = scrub_payload(v)
        return scrubbed_dict
    if isinstance(value, list):
        return [scrub_payload(v) for v in value]
    if isinstance(value, tuple):
        return tuple(scrub_payload(v) for v in value)
    return value


def resolve_privacy_tier(
    event: EventIn,
    source_default: PrivacyTier | None = None,
) -> PrivacyTier:
    """Resolves privacy tier based on explicit fields, source rules, and defaults."""
    if "privacy_tier" in event.model_fields_set:
        return event.privacy_tier

    source_key = event.source.lower()
    event_type_key = event.event_type.lower()
    keys = {source_key, event_type_key}

    if keys & SENSITIVE_PERSONAL_SOURCES:
        return "local_only"

    if keys & BROWSER_TELEMETRY_SOURCES:
        if source_default == "sanitized_cloud":
            return "sanitized_cloud"
        return "local_only"

    if "world_web" in keys:
        return "public"

    return source_default or "local_only"


def compute_dedupe_hash(event: EventIn) -> str:
    """Computes a deterministic SHA-256 deduplication hash across event fields."""
    ts_str = event.timestamp.isoformat() if event.timestamp else ""
    payload_str = json.dumps(event.raw_payload, sort_keys=True, default=str)
    canonical = (
        f"{event.source}|{event.event_type}|{event.domain_or_app}|"
        f"{event.title}|{event.content_text}|{payload_str}|{ts_str}"
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
