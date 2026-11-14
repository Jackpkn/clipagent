"""Safe public web fetching with SSRF guards and HTML sanitization for PIME Brain."""

from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import ipaddress
import re
import socket
from typing import Any, Callable
import urllib.parse
from uuid import UUID

import httpx

from pime_brain.models import OpenLoop


def _is_ip_safe_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Validates whether an IP address is a safe, globally-routable public internet address."""
    # Check IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False

    if not ip.is_global:
        return False

    # Explicit subnet boundaries to catch CGNAT, link-local, unspecified, and private networks
    if isinstance(ip, ipaddress.IPv4Address):
        blocked_v4_networks = [
            ipaddress.ip_network("0.0.0.0/8"),
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("100.64.0.0/10"),  # Carrier-grade NAT
            ipaddress.ip_network("127.0.0.0/8"),    # Loopback
            ipaddress.ip_network("169.254.0.0/16"), # Link-local / cloud metadata (169.254.169.254)
            ipaddress.ip_network("172.16.0.0/12"),  # Private RFC1918
            ipaddress.ip_network("192.168.0.0/16"), # Private RFC1918
            ipaddress.ip_network("224.0.0.0/4"),    # Multicast
            ipaddress.ip_network("240.0.0.0/4"),    # Reserved
        ]
        for net in blocked_v4_networks:
            if ip in net:
                return False
    elif isinstance(ip, ipaddress.IPv6Address):
        blocked_v6_networks = [
            ipaddress.ip_network("::/128"),
            ipaddress.ip_network("::1/128"),
            ipaddress.ip_network("fc00::/7"),   # IPv6 ULA
            ipaddress.ip_network("fe80::/10"),  # Link-local
            ipaddress.ip_network("ff00::/8"),   # Multicast
        ]
        for net in blocked_v6_networks:
            if ip in net:
                return False

    return True


def is_safe_public_url(
    url: str,
    resolve_dns: Callable[[str], list[str]] | None = None,
) -> bool:
    """SSRF Guard: Validates that a URL is strictly HTTP/HTTPS targeting a safe public internet host.

    Rejects:
    - Non-http/https schemes (file, ftp, javascript, data, gopher, etc.)
    - URLs with userinfo credentials (user:pass@host)
    - Localhost, *.local, *.internal domains
    - Loopback, private (RFC1918), link-local (cloud metadata 169.254.169.254),
      multicast, reserved, unspecified, CGNAT (100.64.0.0/10), and IPv6 ULA.
    - Any hostname whose resolved DNS IPs fail public safety checks.
    """
    if not url or not isinstance(url, str):
        return False

    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except Exception:
        return False

    # 1. Scheme validation: strictly http or https
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False

    # 2. Hostname validation
    hostname = parsed.hostname
    if not hostname:
        return False

    # 3. Reject userinfo credentials in URL
    if parsed.username or parsed.password:
        return False

    hostname_lower = hostname.lower().strip()

    # 4. Block local/internal special domain names
    if hostname_lower == "localhost" or hostname_lower.endswith(".localhost"):
        return False
    if hostname_lower == "local" or hostname_lower.endswith(".local"):
        return False
    if hostname_lower == "internal" or hostname_lower.endswith(".internal"):
        return False

    # 5. Check if hostname is an IP literal
    raw_ip_str = hostname_lower.strip("[]")
    is_ip_literal = False
    try:
        direct_ip = ipaddress.ip_address(raw_ip_str)
        is_ip_literal = True
        if not _is_ip_safe_public(direct_ip):
            return False
    except ValueError:
        pass

    # 6. DNS resolution check
    resolved_ips: list[str] = []
    if resolve_dns is not None:
        try:
            resolved_ips = resolve_dns(hostname_lower)
        except Exception:
            return False
    elif is_ip_literal:
        resolved_ips = [raw_ip_str]
    else:
        try:
            addrinfo = socket.getaddrinfo(hostname_lower, None)
            resolved_ips = [item[4][0] for item in addrinfo if item and item[4]]
        except Exception:
            return False

    if not resolved_ips:
        return False

    # 7. Validate every resolved IP
    for ip_str in resolved_ips:
        try:
            ip_obj = ipaddress.ip_address(ip_str.strip("[]"))
            if not _is_ip_safe_public(ip_obj):
                return False
        except ValueError:
            return False

    return True


class _ReadableHTMLStripper(HTMLParser):
    """Clean HTML parser that strips scripts, styles, hidden tags, and extracts text & title."""

    def __init__(self) -> None:
        super().__init__()
        self._ignored_tags = {
            "script",
            "style",
            "noscript",
            "template",
            "head",
            "svg",
            "iframe",
            "meta",
            "link",
        }
        self._block_tags = {
            "p",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "li",
            "br",
            "tr",
            "hr",
            "header",
            "footer",
            "article",
            "section",
            "nav",
            "main",
        }
        self._tag_stack: list[str] = []
        self._text_parts: list[str] = []
        self._title_parts: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        self._tag_stack.append(tag_lower)
        if tag_lower == "title":
            self._in_title = True
        elif tag_lower in self._block_tags:
            self._text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == "title":
            self._in_title = False
        elif tag_lower in self._block_tags:
            self._text_parts.append("\n")

        if tag_lower in self._tag_stack:
            # Pop backwards to handle unclosed inner tags cleanly
            idx = len(self._tag_stack) - 1 - self._tag_stack[::-1].index(tag_lower)
            self._tag_stack.pop(idx)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            clean = data.strip()
            if clean:
                self._title_parts.append(clean)
            return

        # Ignore text inside script, style, head, etc.
        if any(t in self._ignored_tags for t in self._tag_stack):
            return

        clean = data.strip()
        if clean:
            self._text_parts.append(data)

    def get_title(self) -> str:
        return " ".join(self._title_parts).strip()

    def get_text(self) -> str:
        raw = "".join(self._text_parts)
        # Normalize whitespace paragraphs
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.split("\n")]
        return "\n".join(l for l in lines if l).strip()


def _sanitize_html_content(raw_html: str, max_chars: int) -> tuple[str, str]:
    """Parses raw HTML and returns (title, clamped_readable_text)."""
    if "<" not in raw_html and ">" not in raw_html:
        # Plain text
        cleaned = re.sub(r"\s+", " ", raw_html).strip()
        return "", cleaned[:max_chars]

    parser = _ReadableHTMLStripper()
    try:
        parser.feed(raw_html)
        parser.close()
        title = parser.get_title()
        text = parser.get_text()
    except Exception:
        # Fallback regex strip if HTMLParser encounters malformed input
        title = ""
        no_script = re.sub(r"<(script|style|noscript|head)[^>]*>.*?</\1>", " ", raw_html, flags=re.DOTALL | re.IGNORECASE)
        no_tags = re.sub(r"<[^>]+>", " ", no_script)
        text = re.sub(r"\s+", " ", no_tags).strip()

    return title, text[:max_chars]


def fetch_sanitized_web_results(
    open_loop: OpenLoop,
    *,
    search_urls: list[str] | None = None,
    fetcher: Callable[[str], str] | None = None,
    http_client: httpx.Client | None = None,
    max_bytes: int = 512_000,
    max_chars: int = 12_000,
    timeout_s: float = 10.0,
    resolve_dns: Callable[[str], list[str]] | None = None,
) -> list[dict[str, str]]:
    """Safely fetches and sanitizes web content for an OpenLoop target.

    Extracts candidate URLs from explicit search_urls or open_loop metadata/query,
    validates SSRF safety, streams response bodies capped to max_bytes, strips
    scripts and styling to readable text, clamps text to max_chars, and computes
    SHA-256 content hashes.
    """
    candidate_urls: list[str] = []

    if search_urls:
        candidate_urls.extend(search_urls)
    else:
        # Check metadata dict if present
        metadata = getattr(open_loop, "metadata", None)
        if isinstance(metadata, dict):
            for key in ("watch_urls", "urls", "target_urls", "seed_urls"):
                val = metadata.get(key)
                if isinstance(val, list):
                    candidate_urls.extend(str(u) for u in val if u)
                elif isinstance(val, str) and val.strip():
                    candidate_urls.append(val.strip())

        # Check sanitized_query_or_url and search_query
        query_str = getattr(open_loop, "search_query", None) or open_loop.sanitized_query_or_url or ""
        urls_in_query = re.findall(r"https?://[^\s<>\"']+", query_str)
        if urls_in_query:
            candidate_urls.extend(urls_in_query)
        elif query_str.startswith("http://") or query_str.startswith("https://"):
            candidate_urls.append(query_str.strip())

    # De-duplicate while preserving order
    seen: set[str] = set()
    deduped_urls: list[str] = []
    for u in candidate_urls:
        u_clean = u.strip()
        if u_clean and u_clean not in seen:
            seen.add(u_clean)
            deduped_urls.append(u_clean)

    if not deduped_urls:
        return []

    results: list[dict[str, str]] = []

    owned_client: httpx.Client | None = None
    client_to_use: httpx.Client | None = None
    if fetcher is None:
        if http_client is not None:
            client_to_use = http_client
        else:
            owned_client = httpx.Client(
                timeout=timeout_s,
                follow_redirects=False,
                headers={"User-Agent": "PIME-Brain-Watcher/1.0 (+https://github.com/pime)"},
            )
            client_to_use = owned_client

    try:
        for target_url in deduped_urls:
            if not is_safe_public_url(target_url, resolve_dns=resolve_dns):
                continue

            raw_content = ""
            try:
                if fetcher is not None:
                    raw_content = fetcher(target_url)
                elif client_to_use is not None:
                    curr_url = target_url
                    max_redirects = 3
                    for _ in range(max_redirects + 1):
                        if not is_safe_public_url(curr_url, resolve_dns=resolve_dns):
                            raw_content = ""
                            break

                        with client_to_use.stream("GET", curr_url) as resp:
                            if 300 <= resp.status_code < 400:
                                loc = resp.headers.get("Location")
                                if not loc:
                                    break
                                next_url = urllib.parse.urljoin(curr_url, loc)
                                curr_url = next_url
                                continue
                            elif resp.status_code == 200:
                                body_bytes = bytearray()
                                for chunk in resp.iter_bytes(chunk_size=8192):
                                    body_bytes.extend(chunk)
                                    if len(body_bytes) >= max_bytes:
                                        break
                                raw_content = body_bytes[:max_bytes].decode("utf-8", errors="replace")
                                break
                            else:
                                # Non-200 status
                                break
            except Exception:
                # Skip unreachable or failing URLs safely
                continue

            if not raw_content:
                continue

            title, text = _sanitize_html_content(raw_content, max_chars=max_chars)
            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

            results.append(
                {
                    "url": target_url,
                    "title": title or target_url,
                    "text": text,
                    "content_hash": content_hash,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                }
            )
    finally:
        if owned_client is not None:
            try:
                owned_client.close()
            except Exception:
                pass

    return results
