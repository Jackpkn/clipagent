"""Tests for privacy-tiered ModelGateway and embedding provider."""

import json
import math
from pathlib import Path
import re
from typing import Any

import httpx
from pydantic import BaseModel
import pytest

from pime_brain.config import BrainConfig, PrivacyTier


class SampleSchema(BaseModel):
    summary: str
    confidence: float
    tags: list[str] = []


def make_test_config(tmp_path: Path, ollama_host: str = "http://127.0.0.1:11434") -> BrainConfig:
    return BrainConfig(
        pime_dir=tmp_path,
        auth_token="test_token_123",
        ollama_host=ollama_host,
        embedding_model="nomic-embed-text",
        embedding_dim=768,
    )


def test_review_focus_1_local_only_isolation_under_failure_with_gemini_key_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus #1:

    When privacy_tier="local_only" and Ollama encounters a transport failure (ConnectError),
    complete_text / complete_json MUST raise OllamaOfflineForLocalTierError AND record
    ZERO HTTP requests to any Gemini/Vertex endpoint even when GEMINI_API_KEY is present!
    """
    from pime_brain import ModelGateway, OllamaOfflineForLocalTierError

    dummy_gemini_key = "AIzaTestDummyKey12345678901234567890"
    monkeypatch.setenv("GEMINI_API_KEY", dummy_gemini_key)
    monkeypatch.setenv("GOOGLE_API_KEY", dummy_gemini_key)

    recorded_requests: list[httpx.Request] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(request)
        url_str = str(request.url)
        # Verify if any cloud endpoint is attempted
        if "googleapis.com" in url_str:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "cloud reply"}]}}]})
        # Ollama endpoint simulates offline / unreachable connection error
        if "127.0.0.1:11434" in url_str:
            raise httpx.ConnectError(f"Connection refused to {url_str}")
        return httpx.Response(404, text="Not Found")

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, cloud_api_key=dummy_gemini_key) as gateway:
        # 1. Test complete_text with local_only
        with pytest.raises(OllamaOfflineForLocalTierError) as exc_info:
            gateway.complete_text(
                "My secret personal journal entry",
                privacy_tier="local_only",
                system="Confidential system instructions",
            )
        assert "offline" in str(exc_info.value).lower() or "local_only" in str(exc_info.value).lower()

        # 2. Test complete_json with local_only
        with pytest.raises(OllamaOfflineForLocalTierError):
            gateway.complete_json(
                "Extract structured facts from personal file",
                privacy_tier="local_only",
                schema_model=SampleSchema,
            )

    # STRICT ASSERTION: Zero calls to any Google / Gemini / Vertex endpoint
    cloud_requests = [
        req for req in recorded_requests if "googleapis.com" in str(req.url) or "vertex" in str(req.url)
    ]
    assert len(cloud_requests) == 0, f"Expected 0 cloud requests, but recorded: {cloud_requests}"

    # Verify all attempted requests were strictly to local Ollama and carried NO cloud API key
    assert len(recorded_requests) >= 2
    for req in recorded_requests:
        assert "127.0.0.1:11434" in str(req.url)
        assert dummy_gemini_key not in str(req.url)
        assert req.headers.get("x-goog-api-key") is None
        assert req.headers.get("authorization") is None


def test_local_only_rejects_non_loopback_host(tmp_path: Path) -> None:
    """ModelGateway must reject local_only dispatch if ollama_host is not a loopback address."""
    from pime_brain import ModelGateway

    config = make_test_config(tmp_path, ollama_host="http://remote-external-server.com:11434")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"No HTTP request should be sent to remote host for local_only! URL: {request.url}")

    transport = httpx.MockTransport(mock_handler)
    with ModelGateway(config=config, transport=transport) as gateway:
        with pytest.raises(ValueError) as exc_info:
            gateway.complete_text("Sensitive notes", privacy_tier="local_only")
        assert "loopback" in str(exc_info.value).lower() or "local" in str(exc_info.value).lower()


def test_local_only_ollama_5xx_raises_ollama_offline_error(tmp_path: Path) -> None:
    """When Ollama returns HTTP 500 or 503, local_only raises OllamaOfflineForLocalTierError."""
    from pime_brain import ModelGateway, OllamaOfflineForLocalTierError

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable: model loading")

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)
    with ModelGateway(config=config, transport=transport) as gateway:
        with pytest.raises(OllamaOfflineForLocalTierError) as exc_info:
            gateway.complete_text("Local query", privacy_tier="local_only")
        assert "503" in str(exc_info.value) or "offline" in str(exc_info.value).lower()


def test_sanitized_cloud_and_public_scrubs_secrets_before_gemini(tmp_path: Path) -> None:
    """sanitized_cloud and public tiers MUST scrub secrets before hitting Gemini."""
    from pime_brain import ModelGateway

    recorded_bodies: list[dict[str, Any]] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert "generativelanguage.googleapis.com" in str(request.url)
        assert "key=" not in str(request.url), f"API key must NOT leak into URL query parameters: {request.url}"
        assert request.headers.get("x-goog-api-key") == "AIzaSyValidDummyKey987654321012345678"
        body = json.loads(request.content.decode("utf-8"))
        recorded_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": json.dumps({"summary": "Cloud summary", "confidence": 0.95, "tags": ["tag1"]})}
                            ]
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    cloud_key = "AIzaSyValidDummyKey987654321012345678"
    with ModelGateway(config=config, transport=transport, cloud_api_key=cloud_key) as gateway:
        prompt_with_secrets = (
            "Analyze repo for user. Secret token is sk-proj-1234567890abcdef12345678 and db password is "
            "postgresql://admin:super_secret_password_123@prod-db.internal:5432/main."
        )
        system_with_secrets = "System prompt with Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.token"

        # 1. sanitized_cloud
        result = gateway.complete_text(
            prompt_with_secrets,
            privacy_tier="sanitized_cloud",
            system=system_with_secrets,
        )
        assert "Cloud summary" in result

        # 2. public
        result_json = gateway.complete_json(
            prompt_with_secrets,
            privacy_tier="public",
            schema_model=SampleSchema,
            system=system_with_secrets,
        )
        assert isinstance(result_json, SampleSchema)
        assert result_json.confidence == 0.95

    # Verify that in all dispatched cloud payloads, the secrets were redacted
    assert len(recorded_bodies) == 2
    for body in recorded_bodies:
        body_text = json.dumps(body)
        assert "sk-proj-1234567890abcdef12345678" not in body_text
        assert "super_secret_password_123" not in body_text
        assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in body_text
        assert "[REDACTED]" in body_text


def test_sanitized_cloud_falls_back_to_ollama_when_no_cloud_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When neither cloud API key nor Vertex ADC is configured, sanitized_cloud falls back to Ollama (with scrubbing)."""
    from pime_brain import ModelGateway

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("PIME_VERTEX_ADC_PATH", raising=False)
    monkeypatch.delenv("PIME_DISABLE_VERTEX_ADC", raising=False)

    recorded_requests: list[httpx.Request] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(request)
        assert "127.0.0.1:11434" in str(request.url)
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": "Ollama fallback answer"}
            },
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(
        config=config,
        transport=transport,
        cloud_api_key=None,
        vertex_adc_path=tmp_path / "missing_adc.json",
    ) as gateway:
        prompt = "Explain quantum computing. Secret: sk-ant-123456789012345678901234."
        reply = gateway.complete_text(prompt, privacy_tier="sanitized_cloud")
        assert reply == "Ollama fallback answer"

    assert len(recorded_requests) == 1
    req_body = recorded_requests[0].content.decode("utf-8")
    assert "sk-ant-123456789012345678901234" not in req_body
    assert "[REDACTED]" in req_body


def test_complete_json_repair_retry_success(tmp_path: Path) -> None:
    """When attempt 1 returns invalid JSON or schema error, complete_json repairs once and succeeds."""
    from pime_brain import ModelGateway

    call_count = 0

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # First attempt: Malformed JSON
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": "```json\n{ summary: 'broken', confidence: invalid\n```"}},
            )
        # Second attempt (repair): Correct JSON matching SampleSchema
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": '```json\n{"summary": "repaired summary", "confidence": 0.88, "tags": ["repaired"]}\n```',
                }
            },
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport) as gateway:
        result = gateway.complete_json(
            "Extract entity summary",
            privacy_tier="local_only",
            schema_model=SampleSchema,
        )
        assert isinstance(result, SampleSchema)
        assert result.summary == "repaired summary"
        assert result.confidence == 0.88
        assert result.tags == ["repaired"]

    assert call_count == 2


def test_complete_json_repair_retry_fails_and_raises(tmp_path: Path) -> None:
    """When both attempt 1 and repair attempt fail, complete_json raises without infinite retries."""
    from pime_brain import ModelGateway

    call_count = 0

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        # Always return malformed JSON
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": "Still totally invalid JSON {{"}},
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport) as gateway:
        with pytest.raises((ValueError, Exception)) as exc_info:
            gateway.complete_json(
                "Extract entity summary",
                privacy_tier="local_only",
                schema_model=SampleSchema,
            )
        assert "json" in str(exc_info.value).lower() or "validation" in str(exc_info.value).lower()

    # Crucial: exactly 2 attempts, zero infinite loop
    assert call_count == 2


def test_embed_parses_768_dim_vector_from_ollama(tmp_path: Path) -> None:
    """embed parses 768-dim vector from Ollama /api/embeddings."""
    from pime_brain import ModelGateway

    mock_vector = [0.01 * (i % 10) for i in range(768)]

    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert "/api/embeddings" in str(request.url) or "/api/embed" in str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "nomic-embed-text"
        assert body["prompt"] == "Embed this text"
        return httpx.Response(200, json={"embedding": mock_vector})

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, test_mode=False) as gateway:
        vec = gateway.embed("Embed this text")
        assert len(vec) == 768
        assert vec == mock_vector


def test_embed_handles_ollama_api_embed_shape(tmp_path: Path) -> None:
    """embed also accepts Ollama /api/embed response shape (embeddings list-of-lists)."""
    from pime_brain import ModelGateway

    mock_vector = [0.02 * (i % 5) for i in range(768)]

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [mock_vector]})

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, test_mode=False) as gateway:
        vec = gateway.embed("Another text")
        assert len(vec) == 768
        assert vec == mock_vector


def test_embed_raises_on_dimension_mismatch(tmp_path: Path) -> None:
    """embed raises ValueError if returned vector dimension does not match config.embedding_dim."""
    from pime_brain import ModelGateway

    short_vector = [0.1] * 512

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embedding": short_vector})

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)  # config.embedding_dim = 768

    with ModelGateway(config=config, transport=transport, test_mode=False) as gateway:
        with pytest.raises(ValueError) as exc_info:
            gateway.embed("Test mismatch")
        assert "768" in str(exc_info.value)
        assert "512" in str(exc_info.value)


def test_embed_raises_when_ollama_offline_in_production_mode(tmp_path: Path) -> None:
    """When test_mode=False and Ollama is offline, embed raises an error (zero silent fake vectors)."""
    from pime_brain import ModelGateway

    def mock_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Ollama daemon is not running")

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, test_mode=False) as gateway:
        with pytest.raises(Exception):
            gateway.embed("Should fail because production mode must not fake vectors")


def test_embed_test_mode_deterministic_unit_normalized(tmp_path: Path) -> None:
    """When test_mode=True, embed produces deterministic unit-normalized 768-dim vectors without network calls."""
    from pime_brain import ModelGateway

    def mock_handler(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"test_mode=True must NEVER make network calls! Called: {request.url}")

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, test_mode=True) as gateway:
        v1 = gateway.embed("Machine learning with graph neural networks")
        v2 = gateway.embed("Machine learning with graph neural networks")
        v3 = gateway.embed("Completely different sentence about cooking")

        assert len(v1) == 768
        assert len(v2) == 768
        assert len(v3) == 768

        # Determinism
        assert v1 == v2
        assert v1 != v3

        # Unit-normalized L2 norm == 1.0
        norm1 = math.sqrt(sum(x * x for x in v1))
        norm3 = math.sqrt(sum(x * x for x in v3))
        assert math.isclose(norm1, 1.0, rel_tol=1e-5)
        assert math.isclose(norm3, 1.0, rel_tol=1e-5)


def test_reexports_in_init() -> None:
    """Verify ModelGateway and OllamaOfflineForLocalTierError are cleanly exported from pime_brain."""
    import pime_brain

    assert hasattr(pime_brain, "ModelGateway")
    assert hasattr(pime_brain, "OllamaOfflineForLocalTierError")


def test_local_only_timeout_and_dns_error_raises_ollama_offline_error(tmp_path: Path) -> None:
    """httpx.TimeoutException and OSError (DNS/connection failure) raise OllamaOfflineForLocalTierError."""
    from pime_brain import ModelGateway, OllamaOfflineForLocalTierError

    # 1. Timeout
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timeout waiting for Ollama")

    config = make_test_config(tmp_path)
    with ModelGateway(config=config, transport=httpx.MockTransport(timeout_handler)) as gateway:
        with pytest.raises(OllamaOfflineForLocalTierError):
            gateway.complete_text("Slow prompt", privacy_tier="local_only")

    # 2. OSError (e.g. DNS resolution failure)
    def oserror_handler(request: httpx.Request) -> httpx.Response:
        raise OSError("Host unreachable or getaddrinfo failed")

    with ModelGateway(config=config, transport=httpx.MockTransport(oserror_handler)) as gateway:
        with pytest.raises(OllamaOfflineForLocalTierError):
            gateway.complete_text("Unreachable prompt", privacy_tier="local_only")


def test_local_only_preserves_raw_content_for_local_ollama(tmp_path: Path) -> None:
    """local_only does NOT scrub secrets because local Ollama processes raw personal data locally."""
    from pime_brain import ModelGateway

    recorded_prompt: str = ""

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal recorded_prompt
        body = json.loads(request.content.decode("utf-8"))
        # Check user message prompt
        msgs = body.get("messages", [])
        if msgs:
            recorded_prompt = msgs[-1]["content"]
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Local response"}})

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    secret_key = "sk-proj-LocalSecret1234567890abcdef"
    with ModelGateway(config=config, transport=transport) as gateway:
        reply = gateway.complete_text(f"Debugging key {secret_key}", privacy_tier="local_only")
        assert reply == "Local response"

    # Crucial: local_only sends to local Ollama intact without redaction
    assert secret_key in recorded_prompt
    assert "[REDACTED]" not in recorded_prompt


def test_gemini_candidate_skips_thought_parts(tmp_path: Path) -> None:
    """Gemini response extraction skips parts marked with thought=True."""
    from pime_brain import ModelGateway

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Deep thinking about user intent..."},
                                {"thought": False, "text": "Clean final output"},
                            ]
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, cloud_api_key="AIzaSyDummy123456789012345678") as gateway:
        out = gateway.complete_text("Analyze this", privacy_tier="public")
        assert out == "Clean final output"
        assert "Deep thinking" not in out


def test_http_client_lifecycle_injected_vs_owned(tmp_path: Path) -> None:
    """Injected http_client is not closed by ModelGateway.close(); owned client is closed."""
    from pime_brain import ModelGateway

    config = make_test_config(tmp_path)

    # 1. Injected client
    injected_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200)))
    gw1 = ModelGateway(config=config, http_client=injected_client)
    gw1.close()
    assert not injected_client.is_closed  # Must remain open!
    injected_client.close()

    # 2. Owned client
    gw2 = ModelGateway(config=config, transport=httpx.MockTransport(lambda req: httpx.Response(200)))
    assert not gw2._client.is_closed
    gw2.close()
    assert gw2._client.is_closed


# =========================================================================
# Fix Round 1 Regression Tests (Findings 1 - 5)
# =========================================================================


def test_invalid_privacy_tier_raises_value_error_fail_closed(tmp_path: Path) -> None:
    """Finding 1 [Critical]: Fail-closed routing on invalid or unknown privacy_tier."""
    from pime_brain import ModelGateway

    requests_recorded: list[httpx.Request] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        requests_recorded.append(request)
        pytest.fail(f"No HTTP request should be dispatched for invalid privacy_tier! URL: {request.url}")

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    invalid_tiers = ["confidential", "local", "secret", "private", "", "LOCAL_ONLY", "Sanitized_Cloud"]

    with ModelGateway(config=config, transport=transport, cloud_api_key="AIzaSyDummy1234567890") as gateway:
        for bad_tier in invalid_tiers:
            # complete_text
            with pytest.raises(ValueError) as exc_info:
                gateway.complete_text("test", privacy_tier=bad_tier)  # type: ignore[arg-type]
            assert "Invalid or unrecognized privacy_tier" in str(exc_info.value)
            assert repr(bad_tier) in str(exc_info.value)

            # complete_json
            with pytest.raises(ValueError) as exc_info_json:
                gateway.complete_json("test", privacy_tier=bad_tier, schema_model=SampleSchema)  # type: ignore[arg-type]
            assert "Invalid or unrecognized privacy_tier" in str(exc_info_json.value)

    # STRICT ASSERTION: Exactly 0 HTTP requests issued across all bad tier calls
    assert len(requests_recorded) == 0


def test_gemini_url_never_leaks_api_key_in_query_params(tmp_path: Path) -> None:
    """Finding 2 [Critical]: API key must NOT be formatted as ?key=... in the URL query string."""
    from pime_brain import ModelGateway

    seen_urls: list[str] = []
    seen_headers: list[dict[str, str]] = []

    cloud_key = "AIzaSySuperSecretKey1234567890abcdef"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Gemini response text"}]}}
                ]
            },
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport, cloud_api_key=cloud_key) as gateway:
        gateway.complete_text("Hello Gemini", privacy_tier="sanitized_cloud")

    assert len(seen_urls) == 1
    dispatched_url = seen_urls[0]
    # URL must not contain ?key= or any query string with the key
    assert "key=" not in dispatched_url
    assert cloud_key not in dispatched_url
    assert dispatched_url == f"https://generativelanguage.googleapis.com/v1beta/models/{gateway.cloud_model}:generateContent"

    # Header must carry x-goog-api-key
    assert seen_headers[0].get("x-goog-api-key") == cloud_key


def test_is_loopback_or_local_host_scheme_and_hostname_validation() -> None:
    """Finding 3 [Important]: URL scheme and hostname validation in _is_loopback_or_local_host."""
    from pime_brain.llm import _is_loopback_or_local_host

    # Valid loopback URLs with HTTP / HTTPS schemes
    assert _is_loopback_or_local_host("http://127.0.0.1:11434") is True
    assert _is_loopback_or_local_host("http://localhost:11434") is True
    assert _is_loopback_or_local_host("https://localhost:11434") is True
    assert _is_loopback_or_local_host("http://[::1]:11434") is True
    assert _is_loopback_or_local_host("http://127.0.0.2:11434") is True

    # Invalid non-HTTP schemes (e.g. ftp://, file://)
    assert _is_loopback_or_local_host("ftp://127.0.0.1:11434") is False
    assert _is_loopback_or_local_host("file://localhost/path") is False
    assert _is_loopback_or_local_host("gopher://127.0.0.1:11434") is False

    # Scheme-less strings (parsed.scheme is empty)
    assert _is_loopback_or_local_host("127.0.0.1:11434") is False
    assert _is_loopback_or_local_host("localhost:11434") is False

    # Non-loopback / remote hosts
    assert _is_loopback_or_local_host("http://0.0.0.0:11434") is False
    assert _is_loopback_or_local_host("http://example.com:11434") is False
    assert _is_loopback_or_local_host("http://192.168.1.1:11434") is False
    assert _is_loopback_or_local_host("http://remote.host.internal:11434") is False

    # Empty / malformed inputs
    assert _is_loopback_or_local_host("") is False
    assert _is_loopback_or_local_host(None) is False  # type: ignore[arg-type]


def test_embed_validates_ollama_host_is_loopback(tmp_path: Path) -> None:
    """Finding 4 [Important]: embed() validates self.config.ollama_host is loopback before calling HTTP."""
    from pime_brain import ModelGateway

    requests_made: list[httpx.Request] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        requests_made.append(request)
        pytest.fail(f"embed() should NEVER make HTTP calls to non-loopback hosts! URL: {request.url}")

    transport = httpx.MockTransport(mock_handler)

    # 1. Remote host
    config_remote = make_test_config(tmp_path, ollama_host="http://remote-ollama.internal:11434")
    with ModelGateway(config=config_remote, transport=transport, test_mode=False) as gateway:
        with pytest.raises(ValueError) as exc_info:
            gateway.embed("Personal sensitive file embedding")
        assert "not a loopback/local address" in str(exc_info.value)
        assert "embedding dispatch" in str(exc_info.value)

    # 2. Non-http scheme (ftp://)
    config_ftp = make_test_config(tmp_path, ollama_host="ftp://127.0.0.1:11434")
    with ModelGateway(config=config_ftp, transport=transport, test_mode=False) as gateway:
        with pytest.raises(ValueError) as exc_info:
            gateway.embed("Personal sensitive file embedding")
        assert "not a loopback/local address" in str(exc_info.value)

    # 3. Scheme-less host
    config_schemeless = make_test_config(tmp_path, ollama_host="127.0.0.1:11434")
    with ModelGateway(config=config_schemeless, transport=transport, test_mode=False) as gateway:
        with pytest.raises(ValueError) as exc_info:
            gateway.embed("Personal sensitive file embedding")
        assert "not a loopback/local address" in str(exc_info.value)

    assert len(requests_made) == 0


def test_complete_json_repair_fences_previous_output_and_avoids_duplication(tmp_path: Path) -> None:
    """Finding 5 [Important]: complete_json repair fences raw_output in <previous_output> without raw text duplication in error summary."""
    from pime_brain import ModelGateway

    dispatched_prompts: list[str] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs = body.get("messages", [])
        if msgs:
            dispatched_prompts.append(msgs[-1]["content"])

        if len(dispatched_prompts) == 1:
            # First attempt returns malformed JSON with a distinct marker
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": "MALFORMED_OUTPUT_TOKEN_XYZ123 {bad_key: missing_val"}},
            )
        # Second attempt succeeds
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": '{"summary": "repaired", "confidence": 0.99, "tags": []}',
                }
            },
        )

    transport = httpx.MockTransport(mock_handler)
    config = make_test_config(tmp_path)

    with ModelGateway(config=config, transport=transport) as gateway:
        res = gateway.complete_json("Extract entity", privacy_tier="local_only", schema_model=SampleSchema)
        assert res.summary == "repaired"

    assert len(dispatched_prompts) == 2
    retry_prompt = dispatched_prompts[1]

    # Verify explicit <previous_output> fencing
    assert "<previous_output>\nMALFORMED_OUTPUT_TOKEN_XYZ123 {bad_key: missing_val\n</previous_output>" in retry_prompt

    # Verify that the malformed token appears EXACTLY ONCE (inside the fence, NOT duplicated in error message)
    assert retry_prompt.count("MALFORMED_OUTPUT_TOKEN_XYZ123") == 1


def test_local_only_auto_resolves_installed_ollama_model_when_default_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When default gemma4:26b is missing locally, ModelGateway discovers installed Ollama chat model."""
    from pime_brain import ModelGateway

    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("PIME_LOCAL_MODEL", raising=False)

    requested_models: list[str] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/tags"):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "nomic-embed-text:latest"},
                        {"name": "x/flux2-klein:latest"},
                        {"name": "llama3.2:latest"},
                        {"name": "gemma4:latest"},
                    ]
                },
            )
        if url.endswith("/api/chat"):
            body = json.loads(request.content.decode("utf-8"))
            requested_models.append(body["model"])
            if body["model"] == "gemma4:26b":
                return httpx.Response(404, json={"error": "model 'gemma4:26b' not found"})
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": '{"summary": "resolved", "confidence": 0.9, "tags": []}'}},
            )
        return httpx.Response(404, text="Not Found")

    config = make_test_config(tmp_path)
    with ModelGateway(config=config, transport=httpx.MockTransport(mock_handler)) as gateway:
        out = gateway.complete_json("Test prompt", privacy_tier="local_only", schema_model=SampleSchema)
        assert out.summary == "resolved"
        assert gateway.local_model == "gemma4:latest"

    assert requested_models == ["gemma4:26b", "gemma4:latest"]


def test_local_only_explicit_model_does_not_silently_fallback(tmp_path: Path) -> None:
    """Explicitly configured local_model should raise 404 instead of substituting another model."""
    from pime_brain import ModelGateway

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/api/tags"):
            pytest.fail("Should not auto-discover fallback when explicit local_model is specified")
        return httpx.Response(404, json={"error": "model 'custom-missing:latest' not found"})

    config = make_test_config(tmp_path)
    with ModelGateway(
        config=config,
        transport=httpx.MockTransport(mock_handler),
        local_model="custom-missing:latest",
    ) as gateway:
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            gateway.complete_text("Hello", privacy_tier="local_only")
        assert exc_info.value.response.status_code == 404


def test_default_cloud_model_is_gemini_4_argon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default cloud model must be gemini-4-argon unless overridden via arg/env."""
    from pime_brain import ModelGateway
    from pime_brain.llm import DEFAULT_CLOUD_MODEL

    monkeypatch.delenv("PIME_CLOUD_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    assert DEFAULT_CLOUD_MODEL == "gemini-4-argon"
    config = make_test_config(tmp_path)
    with ModelGateway(config=config) as gateway:
        assert gateway.cloud_model == "gemini-4-argon"


def test_sanitized_cloud_and_public_use_vertex_adc_and_cache_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When cloud_api_key is unset and ADC JSON exists, cloud tiers use Vertex gemini-4-argon."""
    from pime_brain import ModelGateway

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("PIME_CLOUD_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("PIME_DISABLE_VERTEX_ADC", raising=False)

    adc_file = tmp_path / "adc.json"
    adc_file.write_text(
        json.dumps(
            {
                "client_id": "test-client-id.apps.googleusercontent.com",
                "client_secret": "test-client-secret",
                "refresh_token": "1//test-refresh-token",
                "type": "authorized_user",
            }
        ),
        encoding="utf-8",
    )

    recorded_requests: list[httpx.Request] = []
    oauth_calls = 0

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal oauth_calls
        recorded_requests.append(request)
        url_str = str(request.url)

        if url_str == "https://oauth2.googleapis.com/token":
            oauth_calls += 1
            form_body = request.content.decode("utf-8")
            assert "grant_type=refresh_token" in form_body
            assert "1%2F%2Ftest-refresh-token" in form_body
            return httpx.Response(
                200,
                json={"access_token": "ya29.vertex_test_token", "expires_in": 3600},
            )

        assert url_str == (
            "https://aiplatform.googleapis.com/v1beta1/projects/aisre-509712"
            "/locations/global/publishers/google/models/gemini-4-argon:generateContent"
        )
        assert request.headers.get("authorization") == "Bearer ya29.vertex_test_token"
        assert request.headers.get("x-goog-user-project") == "aisre-509712"

        payload = json.loads(request.content.decode("utf-8"))
        assert payload["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}

        prompt_text = payload["contents"][0]["parts"][0]["text"]
        assert "sk-ant-123456789012345678901234" not in prompt_text

        if payload["generationConfig"].get("responseMimeType") == "application/json":
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "hidden thinking", "thought": True},
                                    {
                                        "text": '{"summary": "vertex ok", "confidence": 0.95, "tags": ["argon"]}'
                                    },
                                ]
                            }
                        }
                    ]
                },
            )

        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {"text": "Argon Vertex reply"},
                            ]
                        }
                    }
                ]
            },
        )

    config = make_test_config(tmp_path)
    with ModelGateway(
        config=config,
        transport=httpx.MockTransport(mock_handler),
        cloud_api_key=None,
        vertex_adc_path=adc_file,
    ) as gateway:
        reply = gateway.complete_text(
            "Summarize status. Secret: sk-ant-123456789012345678901234.",
            privacy_tier="sanitized_cloud",
        )
        assert reply == "Argon Vertex reply"

        structured = gateway.complete_json(
            "Return JSON status.",
            privacy_tier="public",
            schema_model=SampleSchema,
        )
        assert structured.summary == "vertex ok"
        assert structured.tags == ["argon"]

    # Token exchange happened only once across both Vertex calls due to caching.
    assert oauth_calls == 1
    assert len(recorded_requests) == 3
    first_vertex_body = recorded_requests[1].content.decode("utf-8")
    assert "[REDACTED]" in first_vertex_body


def test_vertex_adc_refreshes_token_once_on_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If Vertex returns 401 for a cached token, ModelGateway refreshes once and retries."""
    from pime_brain import ModelGateway

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("PIME_DISABLE_VERTEX_ADC", raising=False)

    adc_file = tmp_path / "adc.json"
    adc_file.write_text(
        json.dumps(
            {
                "client_id": "test-client",
                "client_secret": "test-secret",
                "refresh_token": "refresh-tok",
            }
        ),
        encoding="utf-8",
    )

    tokens_issued = ["ya29.stale_token", "ya29.fresh_token"]
    oauth_calls = 0

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal oauth_calls
        if str(request.url) == "https://oauth2.googleapis.com/token":
            token = tokens_issued[oauth_calls]
            oauth_calls += 1
            return httpx.Response(200, json={"access_token": token, "expires_in": 3600})

        auth = request.headers.get("authorization")
        if auth == "Bearer ya29.stale_token":
            return httpx.Response(401, json={"error": {"message": "Invalid Credentials"}})
        assert auth == "Bearer ya29.fresh_token"
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Recovered after refresh"}]}}]},
        )

    config = make_test_config(tmp_path)
    with ModelGateway(
        config=config,
        transport=httpx.MockTransport(mock_handler),
        cloud_api_key=None,
        vertex_adc_path=adc_file,
    ) as gateway:
        reply = gateway.complete_text("Hello", privacy_tier="sanitized_cloud")
        assert reply == "Recovered after refresh"

    assert oauth_calls == 2


def test_local_only_never_uses_vertex_adc_even_when_adc_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """local_only MUST remain isolated to Ollama and never touch OAuth or Vertex endpoints."""
    from pime_brain import ModelGateway
    from pime_brain.llm import OllamaOfflineForLocalTierError

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    adc_file = tmp_path / "adc.json"
    adc_file.write_text(
        json.dumps(
            {
                "client_id": "test-client",
                "client_secret": "test-secret",
                "refresh_token": "refresh-tok",
            }
        ),
        encoding="utf-8",
    )

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "googleapis.com" in url:
            pytest.fail(f"local_only contacted forbidden cloud endpoint: {url}")
        raise httpx.ConnectError("Ollama offline")

    config = make_test_config(tmp_path)
    with ModelGateway(
        config=config,
        transport=httpx.MockTransport(mock_handler),
        cloud_api_key=None,
        vertex_adc_path=adc_file,
    ) as gateway:
        with pytest.raises(OllamaOfflineForLocalTierError):
            gateway.complete_text("Secret local note", privacy_tier="local_only")
        with pytest.raises(OllamaOfflineForLocalTierError):
            gateway.complete_json(
                "Secret local schema",
                privacy_tier="local_only",
                schema_model=SampleSchema,
            )


def test_vertex_adc_retries_once_on_transient_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Transient cloud ReadTimeout on a stale connection recovers cleanly on single retry."""
    from pime_brain import ModelGateway

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("PIME_DISABLE_VERTEX_ADC", raising=False)

    adc_file = tmp_path / "adc.json"
    adc_file.write_text(
        json.dumps(
            {
                "client_id": "test-client",
                "client_secret": "test-secret",
                "refresh_token": "refresh-tok",
            }
        ),
        encoding="utf-8",
    )

    vertex_attempts = 0

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal vertex_attempts
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "ya29.tok", "expires_in": 3600})
        vertex_attempts += 1
        if vertex_attempts == 1:
            raise httpx.ReadTimeout("Transient Vertex stall")
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Recovered after timeout"}]}}]},
        )

    config = make_test_config(tmp_path)
    with ModelGateway(
        config=config,
        transport=httpx.MockTransport(mock_handler),
        cloud_api_key=None,
        vertex_adc_path=adc_file,
    ) as gateway:
        reply = gateway.complete_text("Hello", privacy_tier="sanitized_cloud")
        assert reply == "Recovered after timeout"

    assert vertex_attempts == 2



