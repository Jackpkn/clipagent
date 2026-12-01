from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import re
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from clipagent.env import load_project_env, mask_api_key

DEFAULT_BASE_URL = "https://api.andiai.com"
DEFAULT_TIMEOUT_SECONDS = 30.0


class AndiAPIError(RuntimeError):
    """Structured error raised when an Andi Search API call fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: Any = None,
        retry_after: str | None = None,
        cost_dollars: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.retry_after = retry_after
        self.cost_dollars = cost_dollars


@dataclass(frozen=True)
class AndiResponse:
    endpoint: str
    url: str
    status_code: int
    latency_ms: float
    content_type: str
    cost_dollars: float | None
    headers: dict[str, str] = field(default_factory=dict)
    data: Any = None
    raw_text: str = ""
    warnings: list[str] = field(default_factory=list)


def get_andi_api_key(explicit_key: str | None = None) -> str:
    """Resolve ANDI_API_KEY from argument, environment, or project .env."""
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    load_project_env()
    key = (os.environ.get("ANDI_API_KEY") or "").strip()
    if not key:
        raise ValueError(
            "ANDI_API_KEY not found. Add ANDI_API_KEY=... to your .env file or environment."
        )
    return key


def _parse_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_warnings(data: Any, raw_text: str) -> list[str]:
    warnings: list[str] = []
    if isinstance(data, dict):
        raw_warnings = data.get("warnings")
        if isinstance(raw_warnings, list):
            warnings.extend(str(w) for w in raw_warnings if w)
        elif isinstance(raw_warnings, str) and raw_warnings.strip():
            warnings.append(raw_warnings.strip())
        meta = data.get("meta") or data.get("metadata") or {}
        if isinstance(meta, dict):
            meta_warnings = meta.get("warnings")
            if isinstance(meta_warnings, list):
                warnings.extend(str(w) for w in meta_warnings if w)
    elif raw_text:
        for line in raw_text.splitlines()[:40]:
            stripped = line.strip()
            if stripped.lower().startswith("warning:"):
                warnings.append(stripped)
    # Preserve order while deduplicating.
    return list(dict.fromkeys(warnings))


def _extract_cost(headers: dict[str, str], data: Any) -> float | None:
    for h_key, h_val in headers.items():
        if h_key.lower() == "x-andi-cost-dollars":
            parsed = _parse_float(h_val)
            if parsed is not None:
                return parsed
    if isinstance(data, dict):
        for container in (data, data.get("metrics"), data.get("meta"), data.get("metadata")):
            if isinstance(container, dict):
                for key in ("cost_dollars", "costDollars", "cost"):
                    parsed = _parse_float(container.get(key))
                    if parsed is not None:
                        return parsed
    return None


class AndiSearchClient:
    """Zero-dependency client for the Andi Search & Fetch API (api.andiai.com)."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._api_key = get_andi_api_key(api_key)
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @property
    def masked_key(self) -> str:
        return mask_api_key(self._api_key)

    def _request(self, endpoint: str, params: dict[str, Any], *, retry_503: bool = True) -> AndiResponse:
        clean_params: dict[str, str] = {}
        for k, v in params.items():
            if v is None:
                continue
            if isinstance(v, bool):
                clean_params[k] = "true" if v else "false"
            else:
                text = str(v).strip()
                if text:
                    clean_params[k] = text

        qs = urllib.parse.urlencode(clean_params)
        url = f"{self.base_url}{endpoint}"
        if qs:
            url = f"{url}?{qs}"

        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "x-api-key": self._api_key,
                "Accept": "application/json, text/markdown, text/plain;q=0.9, */*;q=0.8",
                "User-Agent": "clipagent-andi-client/1.0",
            },
        )

        started = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                raw_bytes = resp.read()
                raw_text = raw_bytes.decode("utf-8", errors="replace")
                headers = dict(resp.headers.items())
                content_type = resp.headers.get("Content-Type", "")
                status_code = getattr(resp, "status", resp.getcode())
        except urllib.error.HTTPError as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            err_raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            err_headers = dict(exc.headers.items()) if exc.headers else {}
            retry_after = err_headers.get("Retry-After") or err_headers.get("retry-after")

            if exc.code == 503 and retry_503:
                wait_sec = min(5.0, _parse_float(retry_after) or 1.5)
                time.sleep(wait_sec)
                return self._request(endpoint, params, retry_503=False)

            parsed_err: Any = err_raw
            try:
                parsed_err = json.loads(err_raw) if err_raw.strip() else {}
            except json.JSONDecodeError:
                pass

            raise AndiAPIError(
                f"Andi API HTTP {exc.code} on {endpoint} ({elapsed_ms:.0f} ms): {err_raw[:400]}",
                status_code=exc.code,
                body=parsed_err,
                retry_after=retry_after,
                cost_dollars=_extract_cost(err_headers, parsed_err),
            ) from exc
        except urllib.error.URLError as exc:
            raise AndiAPIError(f"Network error calling {endpoint}: {exc.reason}") from exc

        data: Any = None
        if "json" in content_type.lower() or raw_text.lstrip().startswith(("{", "[")):
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                data = None

        return AndiResponse(
            endpoint=endpoint,
            url=url,
            status_code=status_code,
            latency_ms=elapsed_ms,
            content_type=content_type,
            cost_dollars=_extract_cost(headers, data),
            headers=headers,
            data=data,
            raw_text=raw_text,
            warnings=_extract_warnings(data, raw_text),
        )

    def search(
        self,
        query: str,
        *,
        preset: str | None = None,
        format: str | None = None,
        search_mode: str | None = None,
        date_range: str | None = None,
        country: str | None = None,
        language: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        metadata: str | None = None,
        content: str | bool | None = None,
        extracts: bool | None = None,
        max_tokens: int | None = None,
        include_domains: str | None = None,
        exclude_domains: str | None = None,
        extra_params: dict[str, Any] | None = None,
    ) -> AndiResponse:
        params: dict[str, Any] = {
            "q": query,
            "preset": preset,
            "format": format,
            "searchMode": search_mode,
            "dateRange": date_range,
            "country": country,
            "language": language,
            "limit": limit,
            "offset": offset,
            "metadata": metadata,
            "content": content,
            "extracts": extracts,
            "maxTokens": max_tokens,
            "includeDomains": include_domains,
            "excludeDomains": exclude_domains,
        }
        if extra_params:
            params.update(extra_params)
        return self._request("/api/v1/search", params)

    def fetch(
        self,
        url: str,
        *,
        query: str | None = None,
        preset: str | None = None,
        format: str | None = None,
        max_content_length: int | None = None,
        effort: str | None = None,
        max_cost: float | None = None,
    ) -> AndiResponse:
        params: dict[str, Any] = {
            "url": url,
            "query": query,
            "preset": preset,
            "format": format,
            "maxContentLength": max_content_length,
            "effort": effort,
            "maxCost": max_cost,
        }
        return self._request("/api/v1/fetch", params)


_TYPO_FIXES: dict[str, str] = {
    "stokc": "stock",
    "stokcs": "stocks",
    "stoks": "stocks",
    "sahre": "share",
    "shres": "shares",
    "mrket": "market",
    "maket": "market",
    "prce": "price",
    "goldees": "goldbees",
}

_HINGLISH_FALL_RE = re.compile(
    r"\b(?:gira|gir\s+gaya|gir\s+gayi|gir\s+raha|gir\s+rahi|tuta|toota|toot\s+gaya|crash\s+hua|down\s+hua)\b",
    re.IGNORECASE,
)
_HINGLISH_RISE_RE = re.compile(
    r"\b(?:badha|badh\s+gaya|badh\s+raha|chadha|chadh\s+gaya|bhaga|bhag\s+gaya|up\s+hua|tezi)\b",
    re.IGNORECASE,
)
_HINGLISH_WHY_RE = re.compile(r"\b(?:kyo|kyu|kyun|kyon|kya\s+wajah|reason\s+kya)\b", re.IGNORECASE)
_HINGLISH_NOISE_RE = re.compile(r"\b(?:hai|hain|hua|hui|ho\s+gaya|raha|rahi|aaj|kal|itna|bahut|jyada)\b", re.IGNORECASE)
_COMMODITY_TERMS_RE = re.compile(r"\b(?:gold|silver|crude|copper|bullion|mcx|goldbees|silverbees)\b", re.IGNORECASE)
_INDIA_EQUITY_TERMS_RE = re.compile(
    r"\b(?:nifty|sensex|bank\s*nifty|nse|bse|hdfc|icici|sbi|axis|reliance|tcs|infosys|tata|adani|goldbees|etf|stock|stocks|share|shares)\b",
    re.IGNORECASE,
)


def normalize_financial_query(query: str, *, country: str = "IN") -> str:
    """Convert raw Hinglish/typo financial queries into clean English search queries."""
    tokens = [
        _TYPO_FIXES.get(tok.lower(), tok)
        for tok in query.strip().split()
    ]
    text = " ".join(tokens)

    wants_why = bool(_HINGLISH_WHY_RE.search(text)) or text.lower().startswith("why ")
    has_fall = bool(_HINGLISH_FALL_RE.search(text)) or bool(
        re.search(r"\b(?:fall|fell|falling|drop|dropped|crash|plunge|slump|down)\b", text, re.IGNORECASE)
    )
    has_rise = bool(_HINGLISH_RISE_RE.search(text)) or bool(
        re.search(r"\b(?:rise|rose|rising|surge|rally|jump|up)\b", text, re.IGNORECASE)
    )
    mentions_today = bool(re.search(r"\b(?:aaj|today)\b", text, re.IGNORECASE))

    cleaned = _HINGLISH_WHY_RE.sub(" ", text)
    cleaned = _HINGLISH_FALL_RE.sub(" ", cleaned)
    cleaned = _HINGLISH_RISE_RE.sub(" ", cleaned)
    cleaned = _HINGLISH_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if not cleaned:
        return query.strip()

    # If the query already looks like clean English, avoid mangling it.
    is_hinglish = bool(
        _HINGLISH_WHY_RE.search(text)
        or _HINGLISH_FALL_RE.search(text)
        or _HINGLISH_RISE_RE.search(text)
        or any(tok.lower() in _TYPO_FIXES for tok in query.strip().split())
    )
    if not is_hinglish:
        return text

    parts: list[str] = []
    if wants_why and not cleaned.lower().startswith("why "):
        parts.append("why did")
    parts.append(cleaned)
    if has_fall and not re.search(r"\b(?:fall|fell|drop|crash)\b", cleaned, re.IGNORECASE):
        parts.append("fall")
    elif has_rise and not re.search(r"\b(?:rise|rose|surge|rally)\b", cleaned, re.IGNORECASE):
        parts.append("rise")
    parts.append("today" if mentions_today else "recently")

    if country.upper() == "IN":
        if "india" not in cleaned.lower():
            parts.append("India")
        if _COMMODITY_TERMS_RE.search(cleaned) and "mcx" not in cleaned.lower():
            parts.append("MCX")
        elif _INDIA_EQUITY_TERMS_RE.search(cleaned) and "nse" not in cleaned.lower():
            parts.append("NSE")

    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def merge_search_and_news_results(data: Any) -> list[dict[str, Any]]:
    """Return deduplicated items across Andi's top-level `results` and `news` arrays."""
    if not isinstance(data, dict):
        return []
    merged: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for bucket in ("results", "news"):
        items = data.get(bucket)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("link") or item.get("url") or "").strip()
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            merged.append(item)
    return merged


def is_suspicious_quote_hijack(data: Any, *, query: str, country: str | None = None) -> str | None:
    """Detect false instant stock-quote matches (e.g. NYSE `GOLD` Gold.com Inc on Indian gold queries)."""
    if not isinstance(data, dict):
        return None
    quote = data.get("quote")
    if not isinstance(quote, dict):
        return None

    symbol = str(quote.get("symbol") or "").upper()
    name = str(quote.get("name") or "")
    exchange = str(quote.get("exchange") or "").upper()
    currency = str(quote.get("currency") or "").upper()
    q_low = query.lower()

    if symbol == "GOLD" and "gold.com" not in q_low and "nyse:gold" not in q_low:
        return (
            f"Instant quote hijacked by {name} ({exchange}:{symbol}, {currency} {quote.get('price')}, "
            f"{quote.get('changePercent')}%) instead of spot/MCX gold or Indian gold ETFs/stocks."
        )

    if country and country.upper() == "IN" and currency == "USD" and exchange in {"NYSE", "NASDAQ"}:
        if "us " not in q_low and "nyse" not in q_low and "nasdaq" not in q_low:
            return (
                f"Country was set to IN, but instant quote returned US equity {name} "
                f"({exchange}:{symbol} in {currency})."
            )
    return None

