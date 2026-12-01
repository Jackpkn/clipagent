"""Privacy-Tiered Model Gateway and Embedding Provider."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, TypeVar
import urllib.parse

import httpx
from pydantic import BaseModel, ValidationError

from pime_brain.config import BrainConfig, PrivacyTier
from pime_brain.scrubber import scrub_secrets

T = TypeVar("T", bound=BaseModel)

DEFAULT_LOCAL_MODEL = "gemma4:26b"
DEFAULT_CLOUD_MODEL = "gemini-4-argon"
DEFAULT_VERTEX_PROJECT = "aisre-509712"
DEFAULT_VERTEX_LOCATION = "global"

VALID_PRIVACY_TIERS: set[str] = {"local_only", "sanitized_cloud", "public"}
_NON_CHAT_MODEL_MARKERS = ("embed", "nomic", "bge", "minilm", "flux", "sdxl", "whisper")
_GEMINI_THINKING_MODEL_MARKERS = ("gemini-4", "gemini-3", "argon")


def _build_gemini_request_body(
    prompt: str,
    system: str = "",
    json_mode: bool = False,
    cloud_model: str = "",
) -> dict[str, Any]:
    """Builds a Gemini generateContent request payload shared by API-key and Vertex backends."""
    gen_config: dict[str, Any] = {"temperature": 0.1}
    if json_mode:
        gen_config["responseMimeType"] = "application/json"
    lower_model = cloud_model.lower()
    if any(marker in lower_model for marker in _GEMINI_THINKING_MODEL_MARKERS):
        gen_config["thinkingConfig"] = {"thinkingLevel": "LOW"}

    body: dict[str, Any] = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": prompt}],
            }
        ],
        "generationConfig": gen_config,
    }
    if system:
        body["systemInstruction"] = {
            "parts": [{"text": system}],
        }
    return body


def _extract_gemini_text(data: Any) -> str:
    """Extracts generated text from a Gemini/Vertex response while skipping thought parts."""
    if not isinstance(data, dict):
        raise ValueError(f"Expected dict response from Gemini, got {type(data).__name__}")

    candidates = data.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        raise RuntimeError(f"Gemini returned no candidates: {data}")

    cand = candidates[0]
    content = cand.get("content") or {}
    parts = content.get("parts") or []
    texts: list[str] = []
    for part in parts:
        if isinstance(part, dict) and part.get("text") and not part.get("thought"):
            texts.append(part["text"])
    if not texts and parts:
        for part in parts:
            if isinstance(part, dict) and part.get("text"):
                texts.append(part["text"])

    return "".join(texts)


def _pick_ollama_chat_model(models: list[str], preferred: str) -> str | None:
    """Selects the best installed chat/completion model from Ollama /api/tags output."""
    candidates = [
        m.strip()
        for m in models
        if isinstance(m, str)
        and m.strip()
        and not any(marker in m.lower() for marker in _NON_CHAT_MODEL_MARKERS)
    ]
    if not candidates:
        return None
    if preferred in candidates:
        return preferred
    for prefix in ("gemma4:latest", "gemma4:", "gemma", "qwen", "llama", "mistral", "deepseek", "phi"):
        for name in candidates:
            if name.lower().startswith(prefix):
                return name
    return candidates[0]


class OllamaOfflineForLocalTierError(RuntimeError):
    """Raised whenever privacy_tier == 'local_only' encounters Ollama connection/transport/offline errors."""


def _is_loopback_or_local_host(url: str) -> bool:
    """Validates whether a URL points strictly to a local loopback interface via HTTP/HTTPS."""
    if not url or not isinstance(url, str):
        return False
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return False
    if hostname in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
        return ip.is_loopback
    except ValueError:
        return False


def _strip_json_fences(raw: str) -> str:
    """Strips markdown code fences (```json ... ``` or ``` ... ```) from LLM output."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _extract_and_validate(raw_text: str, schema_model: type[T]) -> T:
    """Parses raw text into JSON and validates against schema_model without echoing raw text in errors."""
    cleaned = _strip_json_fences(raw_text)
    data: Any
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as err:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError as inner_err:
                raise ValueError(
                    f"Invalid JSON: {inner_err.msg} at line {inner_err.lineno} col {inner_err.colno}"
                ) from inner_err
        else:
            raise ValueError(
                f"Invalid JSON: {err.msg} at line {err.lineno} col {err.colno}"
            ) from err

    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object (dict), got {type(data).__name__}")

    return schema_model.model_validate(data)


def _deterministic_hash_embedding(text: str, dim: int = 768) -> list[float]:
    """Generates a deterministic, unit-normalized float vector of dimension dim via SHA-256 expansion."""
    raw_values: list[float] = []
    counter = 0
    while len(raw_values) < dim:
        digest = hashlib.sha256(f"{text}:{counter}".encode("utf-8")).digest()
        for i in range(0, len(digest), 4):
            val = int.from_bytes(digest[i : i + 4], byteorder="little", signed=True)
            raw_values.append(float(val))
            if len(raw_values) == dim:
                break
        counter += 1

    norm = math.sqrt(sum(x * x for x in raw_values))
    if norm > 0:
        return [x / norm for x in raw_values]
    return [0.0] * dim


class ModelGateway:
    """Privacy-tiered LLM and embedding gateway.

    Strict Privacy Tier Enforcement:
    - 'local_only': MUST ONLY ever contact local Ollama (validating host is loopback).
      Never falls back to cloud. Raises OllamaOfflineForLocalTierError on offline/error.
      Never reads or attaches any cloud API key or Vertex ADC credentials to local requests.
    - 'sanitized_cloud' / 'public': Scrubs secrets from prompt & system before dispatch.
      Routes to Gemini API (generativelanguage.googleapis.com) when a cloud API key is configured,
      or Vertex AI (aiplatform.googleapis.com, e.g. gemini-4-argon) when local gcloud ADC
      credentials are present, or falls back to Ollama if neither cloud credential is configured
      (never falling back from local_only!).
    - Invalid or unknown tiers fail-closed by raising ValueError with zero dispatched requests.
    """

    def __init__(
        self,
        config: BrainConfig,
        *,
        http_client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        local_model: str | None = None,
        cloud_model: str | None = None,
        cloud_api_key: str | None = None,
        vertex_project: str | None = None,
        vertex_location: str | None = None,
        vertex_adc_path: Path | str | None = None,
        test_mode: bool = False,
    ) -> None:
        self.config = config
        explicit_local = local_model or os.environ.get("PIME_LOCAL_MODEL") or os.environ.get("OLLAMA_MODEL")
        self._explicit_local_model = bool(explicit_local)
        self.local_model = explicit_local or DEFAULT_LOCAL_MODEL
        self.cloud_model = (
            cloud_model
            or os.environ.get("PIME_CLOUD_MODEL")
            or os.environ.get("GEMINI_MODEL")
            or DEFAULT_CLOUD_MODEL
        )
        self.cloud_api_key = (
            cloud_api_key
            if cloud_api_key is not None
            else (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        )
        self.vertex_project = (
            vertex_project
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or os.environ.get("VERTEX_PROJECT")
            or DEFAULT_VERTEX_PROJECT
        )
        self.vertex_location = (
            vertex_location
            or os.environ.get("GOOGLE_CLOUD_LOCATION")
            or os.environ.get("VERTEX_LOCATION")
            or DEFAULT_VERTEX_LOCATION
        )
        self._vertex_adc_explicit = vertex_adc_path is not None
        if vertex_adc_path is not None:
            self._vertex_adc_path = Path(vertex_adc_path).expanduser()
        else:
            env_adc = (
                os.environ.get("PIME_VERTEX_ADC_PATH")
                or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
            )
            self._vertex_adc_path = (
                Path(env_adc).expanduser()
                if env_adc
                else Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
            )
        self._vertex_token_lock = threading.Lock()
        self._vertex_access_token: str | None = None
        self._vertex_token_expires_at: float = 0.0
        self.test_mode = test_mode

        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            self._client = httpx.Client(
                transport=transport,
                timeout=httpx.Timeout(300.0, connect=5.0),
            )
            self._owns_client = True

    def close(self) -> None:
        """Closes underlying HTTP client if owned."""
        if self._owns_client and self._client is not None:
            self._client.close()

    def __enter__(self) -> ModelGateway:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def embed(self, text: str) -> list[float]:
        """Generates embedding vector.

        If test_mode is True, returns deterministic unit-normalized vector without network calls.
        If test_mode is False, validates ollama_host is loopback, calls Ollama embeddings API,
        and validates dimension == config.embedding_dim.
        """
        if self.test_mode:
            return _deterministic_hash_embedding(text, dim=self.config.embedding_dim)

        if not _is_loopback_or_local_host(self.config.ollama_host):
            raise ValueError(
                f"ollama_host ({self.config.ollama_host}) is not a loopback/local address; "
                f"refusing embedding dispatch."
            )

        url = f"{self.config.ollama_host.rstrip('/')}/api/embeddings"
        payload = {"model": self.config.embedding_model, "prompt": text}

        try:
            resp = self._client.post(url, json=payload)
            if resp.status_code == 404:
                # Fallback to Ollama /api/embed shape
                alt_url = f"{self.config.ollama_host.rstrip('/')}/api/embed"
                resp = self._client.post(alt_url, json={"model": self.config.embedding_model, "input": text})
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            raise

        vec: list[float] | None = None
        if isinstance(data, dict):
            if "embedding" in data and isinstance(data["embedding"], list):
                vec = data["embedding"]
            elif "embeddings" in data and isinstance(data["embeddings"], list) and len(data["embeddings"]) > 0:
                vec = data["embeddings"][0]

        if vec is None:
            raise ValueError(f"Ollama embedding response did not contain valid embedding: {data}")

        if len(vec) != self.config.embedding_dim:
            raise ValueError(
                f"Embedding dimension mismatch: expected {self.config.embedding_dim}, got {len(vec)}"
            )

        return vec

    def complete_text(
        self,
        prompt: str,
        *,
        privacy_tier: PrivacyTier,
        system: str = "",
    ) -> str:
        """Completes text prompt enforcing strict privacy tier routing."""
        if privacy_tier not in VALID_PRIVACY_TIERS:
            raise ValueError(f"Invalid or unrecognized privacy_tier: {privacy_tier!r}")
        return self._dispatch(
            prompt=prompt,
            privacy_tier=privacy_tier,
            system=system,
            json_mode=False,
        )

    def complete_json(
        self,
        prompt: str,
        *,
        privacy_tier: PrivacyTier,
        schema_model: type[T],
        system: str = "",
    ) -> T:
        """Completes JSON prompt, validating against schema_model with 1 repair retry on error."""
        if privacy_tier not in VALID_PRIVACY_TIERS:
            raise ValueError(f"Invalid or unrecognized privacy_tier: {privacy_tier!r}")

        field_list = ", ".join(schema_model.model_fields.keys())
        effective_system = (
            f"{system}\n\nOutput strictly ONE valid compact (no whitespace indentation) JSON object with keys: {field_list}."
        ).strip()

        # Attempt 1
        raw_output = self._dispatch(
            prompt=prompt,
            privacy_tier=privacy_tier,
            system=effective_system,
            json_mode=True,
        )

        try:
            return _extract_and_validate(raw_output, schema_model)
        except (ValueError, ValidationError) as exc:
            first_err = exc

        # Attempt 2: Automatic repair retry asking the SAME allowed tier/provider
        err_type = type(first_err).__name__
        err_msg = str(first_err).strip()
        repair_prompt = (
            f"{prompt}\n\n"
            f"Your previous output failed validation ({err_type}):\n{err_msg}\n\n"
            f"<previous_output>\n{raw_output}\n</previous_output>\n\n"
            f"Please fix the error and output ONLY the valid JSON object conforming to the schema."
        )

        repair_output = self._dispatch(
            prompt=repair_prompt,
            privacy_tier=privacy_tier,
            system=effective_system,
            json_mode=True,
        )

        # Second attempt raises cleanly on failure without infinite loops
        return _extract_and_validate(repair_output, schema_model)

    def _dispatch(
        self,
        prompt: str,
        *,
        privacy_tier: PrivacyTier,
        system: str = "",
        json_mode: bool = False,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        if privacy_tier not in VALID_PRIVACY_TIERS:
            raise ValueError(f"Invalid or unrecognized privacy_tier: {privacy_tier!r}")

        if privacy_tier == "local_only":
            if not _is_loopback_or_local_host(self.config.ollama_host):
                raise ValueError(
                    f"ollama_host ({self.config.ollama_host}) is not a loopback/local address; "
                    f"refusing local_only dispatch."
                )
            return self._call_ollama(
                prompt=prompt,
                system=system,
                json_mode=json_mode,
                json_schema=json_schema,
                privacy_tier=privacy_tier,
            )

        # For sanitized_cloud and public:
        scrubbed_prompt = scrub_secrets(prompt)
        scrubbed_system = scrub_secrets(system)

        if self.cloud_api_key:
            if self._should_use_vertex_express():
                if self._has_vertex_adc():
                    try:
                        return self._call_vertex_adc(
                            prompt=scrubbed_prompt,
                            system=scrubbed_system,
                            json_mode=json_mode,
                        )
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code not in {401, 403}:
                            raise
                return self._call_vertex_express(
                    prompt=scrubbed_prompt,
                    system=scrubbed_system,
                    json_mode=json_mode,
                )
            return self._call_gemini(
                prompt=scrubbed_prompt,
                system=scrubbed_system,
                json_mode=json_mode,
            )
        if self._has_vertex_adc():
            return self._call_vertex_adc(
                prompt=scrubbed_prompt,
                system=scrubbed_system,
                json_mode=json_mode,
            )
        return self._call_ollama(
            prompt=scrubbed_prompt,
            system=scrubbed_system,
            json_mode=json_mode,
            json_schema=json_schema,
            privacy_tier=privacy_tier,
        )

    def _discover_installed_ollama_model(self) -> str | None:
        if not _is_loopback_or_local_host(self.config.ollama_host):
            return None
        tags_url = f"{self.config.ollama_host.rstrip('/')}/api/tags"
        try:
            resp = self._client.get(tags_url, headers={"Content-Type": "application/json"})
            if resp.status_code != 200:
                return None
            data = resp.json()
            raw_models = data.get("models") if isinstance(data, dict) else None
            if not isinstance(raw_models, list):
                return None
            names = [
                str(item.get("name", ""))
                for item in raw_models
                if isinstance(item, dict) and item.get("name")
            ]
            return _pick_ollama_chat_model(names, self.local_model)
        except Exception:
            return None

    @staticmethod
    def _is_model_not_found(resp: httpx.Response) -> bool:
        body_lower = resp.text.lower()
        return resp.status_code == 404 and "model" in body_lower and "not found" in body_lower

    def _post_ollama_with_fallback(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> httpx.Response:
        """Posts to an Ollama endpoint, stripping unsupported optional params on 400 and discovering missing models on 404."""
        resp = self._client.post(url, json=payload, headers=headers)
        if resp.status_code == 400 and "think" in payload and "think" in resp.text.lower():
            payload.pop("think", None)
            resp = self._client.post(url, json=payload, headers=headers)
        if resp.status_code == 400 and isinstance(payload.get("format"), dict):
            payload["format"] = "json"
            resp = self._client.post(url, json=payload, headers=headers)

        if self._is_model_not_found(resp) and not self._explicit_local_model:
            candidate = self._discover_installed_ollama_model()
            if candidate and candidate != self.local_model:
                self.local_model = candidate
                payload["model"] = candidate
                resp = self._client.post(url, json=payload, headers=headers)
                if resp.status_code == 400 and "think" in payload and "think" in resp.text.lower():
                    payload.pop("think", None)
                    resp = self._client.post(url, json=payload, headers=headers)
                if resp.status_code == 400 and isinstance(payload.get("format"), dict):
                    payload["format"] = "json"
                    resp = self._client.post(url, json=payload, headers=headers)
        return resp

    def _call_ollama(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        json_schema: dict[str, Any] | None = None,
        privacy_tier: PrivacyTier = "local_only",
    ) -> str:
        chat_url = f"{self.config.ollama_host.rstrip('/')}/api/chat"
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": self.local_model,
            "messages": messages,
            "stream": False,
            "think": False,
        }
        if json_mode:
            payload["format"] = "json"

        # Explicitly ensure NO cloud API keys or auth headers are attached
        headers = {"Content-Type": "application/json"}

        try:
            resp = self._post_ollama_with_fallback(chat_url, payload, headers)

            if resp.status_code == 404:
                # Fallback to /api/generate
                gen_url = f"{self.config.ollama_host.rstrip('/')}/api/generate"
                gen_payload: dict[str, Any] = {
                    "model": self.local_model,
                    "prompt": prompt,
                    "stream": False,
                    "think": False,
                }
                if system:
                    gen_payload["system"] = system
                if json_mode:
                    gen_payload["format"] = "json"
                resp = self._post_ollama_with_fallback(gen_url, gen_payload, headers)

            if resp.status_code >= 500:
                raise httpx.HTTPStatusError(
                    f"Ollama server error {resp.status_code}: {resp.text}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, OSError) as exc:
            if privacy_tier == "local_only":
                raise OllamaOfflineForLocalTierError(
                    f"Local Ollama is offline or unavailable for local_only tier: {exc}"
                ) from exc
            raise
        except httpx.HTTPStatusError as exc:
            if privacy_tier == "local_only" and exc.response.status_code >= 500:
                raise OllamaOfflineForLocalTierError(
                    f"Local Ollama returned server error {exc.response.status_code} for local_only tier: {exc}"
                ) from exc
            raise

        if isinstance(data, dict):
            if "message" in data and isinstance(data["message"], dict):
                return str(data["message"].get("content", ""))
            if "response" in data:
                return str(data.get("response", ""))
            if "choices" in data and isinstance(data["choices"], list) and data["choices"]:
                msg = data["choices"][0].get("message", {})
                return str(msg.get("content", ""))

        raise ValueError(f"Unexpected response shape from Ollama: {data}")

    _CLOUD_TIMEOUT = httpx.Timeout(45.0, connect=10.0)

    def _post_cloud_with_retry(
        self,
        url: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str],
    ) -> httpx.Response:
        """Posts a cloud inference request with bounded timeout and one transient retry."""
        # Stale keep-alive sockets or transient global Vertex stalls recover cleanly on retry.
        for attempt in range(2):
            try:
                return self._client.post(
                    url,
                    json=json_body,
                    headers=headers,
                    timeout=self._CLOUD_TIMEOUT,
                )
            except (httpx.TimeoutException, httpx.RemoteProtocolError):
                if attempt == 1:
                    raise
        raise AssertionError("unreachable")

    def _should_use_vertex_express(self) -> bool:
        """Detects Vertex AI Express API keys (AQ.* prefix or GOOGLE_GENAI_USE_VERTEXAI=true)."""
        key = (self.cloud_api_key or "").strip()
        if not key:
            return False
        if key.startswith("AQ."):
            return True
        return os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in {"1", "true", "yes"}

    def _call_vertex_express(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
    ) -> str:
        """Dispatches generateContent via Vertex AI Express endpoint using a Vertex API key."""
        model = urllib.parse.quote(self.cloud_model, safe="")
        url = (
            f"https://aiplatform.googleapis.com/v1beta1/publishers/google/models/"
            f"{model}:generateContent"
        )
        body = _build_gemini_request_body(
            prompt=prompt,
            system=system,
            json_mode=json_mode,
            cloud_model=self.cloud_model,
        )
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.cloud_api_key or "",
        }
        resp = self._post_cloud_with_retry(url, json_body=body, headers=headers)
        resp.raise_for_status()
        return _extract_gemini_text(resp.json())

    def _call_gemini(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
    ) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.cloud_model}:generateContent"
        )
        body = _build_gemini_request_body(
            prompt=prompt,
            system=system,
            json_mode=json_mode,
            cloud_model=self.cloud_model,
        )
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.cloud_api_key or "",
        }

        resp = self._post_cloud_with_retry(url, json_body=body, headers=headers)
        resp.raise_for_status()
        return _extract_gemini_text(resp.json())

    def _load_vertex_adc_credentials(self) -> dict[str, str] | None:
        """Loads OAuth authorized-user ADC JSON credentials if present and enabled."""
        if not self._vertex_adc_explicit:
            if os.environ.get("PIME_DISABLE_VERTEX_ADC", "").strip().lower() in {"1", "true", "yes"}:
                return None
        try:
            data = json.loads(self._vertex_adc_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        creds: dict[str, str] = {}
        for key in ("client_id", "client_secret", "refresh_token"):
            value = data.get(key)
            if not isinstance(value, str) or not value:
                return None
            creds[key] = value
        return creds

    def _has_vertex_adc(self) -> bool:
        """Returns True when usable Vertex AI ADC credentials exist on disk."""
        return self._load_vertex_adc_credentials() is not None

    def _get_vertex_adc_token(self) -> str:
        """Exchanges the local ADC refresh token for a cached short-lived OAuth bearer token."""
        with self._vertex_token_lock:
            if self._vertex_access_token and time.monotonic() < self._vertex_token_expires_at:
                return self._vertex_access_token

            creds = self._load_vertex_adc_credentials()
            if creds is None:
                raise RuntimeError(
                    f"Vertex AI ADC credentials not found or invalid at {self._vertex_adc_path}"
                )

            resp = self._client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": creds["client_id"],
                    "client_secret": creds["client_secret"],
                    "refresh_token": creds["refresh_token"],
                    "grant_type": "refresh_token",
                },
                timeout=self._CLOUD_TIMEOUT,
            )
            resp.raise_for_status()
            token_data = resp.json()
            if not isinstance(token_data, dict) or not isinstance(token_data.get("access_token"), str):
                raise RuntimeError(f"Unexpected OAuth token response from Google: {token_data}")

            token = token_data["access_token"]
            expires_in = float(token_data.get("expires_in", 3600))
            self._vertex_access_token = token
            self._vertex_token_expires_at = time.monotonic() + max(expires_in - 120.0, 60.0)
            return token

    def _call_vertex_adc(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
    ) -> str:
        """Dispatches a Gemini generateContent request to Vertex AI using ADC OAuth."""
        project = urllib.parse.quote(self.vertex_project, safe="")
        location = urllib.parse.quote(self.vertex_location, safe="")
        model = urllib.parse.quote(self.cloud_model, safe="")
        host = (
            "https://aiplatform.googleapis.com"
            if self.vertex_location == "global"
            else f"https://{self.vertex_location}-aiplatform.googleapis.com"
        )
        url = (
            f"{host}/v1beta1/projects/{project}/locations/{location}"
            f"/publishers/google/models/{model}:generateContent"
        )
        body = _build_gemini_request_body(
            prompt=prompt,
            system=system,
            json_mode=json_mode,
            cloud_model=self.cloud_model,
        )

        token = self._get_vertex_adc_token()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "x-goog-user-project": self.vertex_project,
        }
        resp = self._post_cloud_with_retry(url, json_body=body, headers=headers)
        if resp.status_code == 401:
            with self._vertex_token_lock:
                self._vertex_access_token = None
                self._vertex_token_expires_at = 0.0
            token = self._get_vertex_adc_token()
            headers["Authorization"] = f"Bearer {token}"
            resp = self._post_cloud_with_retry(url, json_body=body, headers=headers)

        resp.raise_for_status()
        return _extract_gemini_text(resp.json())
