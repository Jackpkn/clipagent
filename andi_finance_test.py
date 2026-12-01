#!/usr/bin/env python3
"""Financial search & diagnostic audit runner for the Andi Search API.

Reads ANDI_API_KEY from the workspace `.env` file via `clipagent.env`, executes
financial search & fetch probes (including Hinglish / typo queries like
"gold stokc kyo gira"), and audits responses for API warnings, schema quirks,
freshness, ambiguity, and content extraction quality.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from clipagent.andi_search import (  # noqa: E402
    AndiAPIError,
    AndiResponse,
    AndiSearchClient,
    is_suspicious_quote_hijack,
    merge_search_and_news_results,
    normalize_financial_query,
)

_NUMBER_RE = re.compile(
    r"(?:₹|\$|Rs\.?|INR|USD)\s*\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?\s*%",
    re.IGNORECASE,
)
_FINANCE_DOMAIN_HINTS = (
    "moneycontrol",
    "economictimes",
    "livemint",
    "business-standard",
    "reuters",
    "bloomberg",
    "cnbc",
    "ft.com",
    "wsj",
    "investing.com",
    "marketwatch",
    "yahoo",
    "kitco",
    "bullionvault",
    "ndtvprofit",
    "financialexpress",
    "businesstoday",
    "zeebiz",
    "groww",
    "zerodha",
    "nseindia",
    "mcxindia",
    "goodreturns",
)
_GOLD_STOCK_HINTS = (
    "etf",
    "goldbees",
    "mining",
    "miner",
    "barrick",
    "newmont",
    "titan",
    "kalyan",
    "muthoot",
    "manappuram",
    "stock",
    "share",
    "shares",
    "equity",
    "equities",
)
_GOLD_COMMODITY_HINTS = (
    "mcx",
    "comex",
    "spot gold",
    "bullion",
    "24k",
    "22k",
    "10 gram",
    "per ounce",
    "gold price",
    "gold rate",
    "gold futures",
)


def _extract_results(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        for key in ("results", "items", "web", "data"):
            val = data.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    elif isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _result_url(item: dict[str, Any]) -> str:
    return str(item.get("link") or item.get("url") or "").strip()


def _result_text(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("title") or ""),
        str(item.get("desc") or ""),
        str(item.get("snippet") or ""),
        str(item.get("answer") or ""),
    ]
    extracts = item.get("extracts")
    if isinstance(extracts, list):
        parts.extend(str(e) for e in extracts)
    return " ".join(p for p in parts if p).strip()


def _audit_search_response(
    label: str,
    query: str,
    resp: AndiResponse,
    *,
    requested_country: str | None = None,
) -> dict[str, Any]:
    findings: list[str] = []
    results = _extract_results(resp.data)
    top_keys = sorted(resp.data.keys()) if isinstance(resp.data, dict) else []

    if resp.warnings:
        findings.append(f"API warnings returned: {resp.warnings}")

    if isinstance(resp.data, dict):
        if not results:
            findings.append(f"No `results` list found or 0 results returned (top-level keys: {top_keys}).")

        hijack_msg = is_suspicious_quote_hijack(resp.data, query=query, country=requested_country)
        if hijack_msg:
            findings.append(f"Quote hijack: {hijack_msg}")

        locale = resp.data.get("locale") or {}
        if isinstance(locale, dict) and locale.get("language") == "und":
            corrected = resp.data.get("correctedQuery")
            findings.append(
                f"Language undetected (`und`, confidence={locale.get('languageConfidence')}); "
                f"country={locale.get('country')}, correctedQuery={corrected!r}."
            )

        metrics = resp.data.get("metrics") or {}
        if isinstance(metrics, dict):
            mode = metrics.get("search_mode")
            if mode in {"deep", "exhaustive"}:
                findings.append(
                    f"Auto-escalated searchMode to `{mode}` (reason={metrics.get('mode_reason')}), "
                    f"increasing cost/latency (cost=${resp.cost_dollars or 0:.4f}, {resp.latency_ms:.0f} ms)."
                )

        merged_all = merge_search_and_news_results(resp.data)
        extra_news_count = max(0, len(merged_all) - len(results))
        if extra_news_count > 0:
            findings.append(
                f"{extra_news_count} additional unique article(s) exist only in top-level `news[]` (not in `results[]`)."
            )

    dates_present = 0
    stale_count = 0
    finance_domain_count = 0
    numeric_evidence_count = 0
    stock_mention_count = 0
    commodity_mention_count = 0
    stripped_title_numbers = 0
    paywall_or_boilerplate = 0
    opposite_direction_count = 0
    mirror_domain_count = 0
    current_year = datetime.now(timezone.utc).year

    q_lower = query.lower()
    query_expects_fall = bool(
        re.search(r"\b(?:gira|gir\s+gaya|tuta|fall|fell|falling|drop|crash|plunge|slump|down)\b", q_lower)
    )
    query_expects_rise = bool(
        re.search(r"\b(?:badha|chadha|rise|rose|surge|rally|jump)\b", q_lower)
    )

    sample_results: list[dict[str, Any]] = []
    for idx, item in enumerate(results, 1):
        title = str(item.get("title") or "").strip()
        url = _result_url(item)
        source = str(item.get("source") or "").strip()
        date_str = str(
            item.get("date")
            or item.get("dateModified")
            or item.get("publishedDate")
            or item.get("published_at")
            or ""
        ).strip()
        combined = _result_text(item)
        lowered = f"{title} {url} {combined}".lower()
        title_low = title.lower()

        if date_str:
            dates_present += 1
            year_match = re.search(r"\b(20\d{2})\b", date_str)
            if year_match and int(year_match.group(1)) < current_year:
                stale_count += 1

        if re.search(r"\b(?:to|at)\s+rs\s+lakh\b", title_low):
            stripped_title_numbers += 1
        if any(
            marker in combined.lower()
            for marker in (
                "past performance is not indicative",
                "continue reading your article with",
                "already a wsj subscriber",
                "download the mint news app",
                "catch all the business news",
                "value: value; chg: chg",
                "shareholders approved the re-appointment",
            )
        ):
            paywall_or_boilerplate += 1

        if query_expects_fall and not query_expects_rise:
            bullish_title = bool(
                re.search(r"\b(?:surges?|record high|lifetime high|scales?\s+[\d,]+|rall(?:y|ies)|jumps?|soars?)\b", title_low)
            )
            bearish_title = bool(
                re.search(r"\b(?:fall|falls|fell|drop|drops|crash|plunge|plunges|slump|retreat|slide|tumbles?|sink|sinks)\b", title_low)
            )
            if bullish_title and not bearish_title:
                opposite_direction_count += 1

        if re.search(r"https?://(?:uk|ph|au|ca|za)\.investing\.com/", url.lower()):
            mirror_domain_count += 1

        if any(hint in (source + " " + url).lower() for hint in _FINANCE_DOMAIN_HINTS):
            finance_domain_count += 1
        if _NUMBER_RE.search(combined):
            numeric_evidence_count += 1
        if any(h in lowered for h in _GOLD_STOCK_HINTS):
            stock_mention_count += 1
        if any(h in lowered for h in _GOLD_COMMODITY_HINTS):
            commodity_mention_count += 1

        if idx <= 6:
            sample_results.append(
                {
                    "rank": idx,
                    "title": title,
                    "url": url,
                    "source": source,
                    "date": date_str,
                    "type": item.get("type"),
                    "desc": str(item.get("desc") or "")[:240],
                    "snippet": str(item.get("snippet") or "")[:240],
                    "has_extracts": bool(item.get("extracts")),
                    "keys": sorted(item.keys()),
                }
            )

    total = len(results)
    if total > 0:
        if dates_present < total:
            findings.append(f"Missing publication/modified date on {total - dates_present}/{total} results.")
        if stale_count > 0:
            findings.append(f"Stale results detected: {stale_count}/{total} have a pre-{current_year} date.")
        if stripped_title_numbers > 0:
            findings.append(
                f"Corrupted headline(s): {stripped_title_numbers} result title(s) appear to have numbers stripped (e.g. 'To Rs Lakh')."
            )
        if paywall_or_boilerplate > 0:
            findings.append(
                f"Boilerplate/nav/paywall text leaked into snippet/extracts on {paywall_or_boilerplate}/{total} results."
            )
        if opposite_direction_count > 0:
            findings.append(
                f"Opposite-direction headlines: {opposite_direction_count}/{total} describe a rally/record-high despite a fall query (try `--date-range 24h` for same-day drops)."
            )
        if mirror_domain_count > 0:
            findings.append(
                f"Foreign Investing.com mirror subdomain(s) returned ({mirror_domain_count}/{total}) instead of India-primary sources."
            )
        if finance_domain_count == 0:
            findings.append("None of the returned results came from major recognized financial news/data domains.")
        if numeric_evidence_count < max(1, total // 2):
            findings.append(
                f"Thin quantitative data in snippets: only {numeric_evidence_count}/{total} include prices or % figures."
            )
        if "stokc" in query.lower() or "stock" in query.lower():
            if stock_mention_count == 0 and commodity_mention_count > 0:
                findings.append(
                    "Query asked about 'gold stokc' (gold stocks/ETFs), but results focused solely on spot/bullion gold prices (possible intent conflation)."
                )
            elif stock_mention_count > 0 and commodity_mention_count > 0:
                findings.append(
                    f"Mixed intent results: {stock_mention_count}/{total} mention stocks/ETFs and {commodity_mention_count}/{total} mention spot/MCX/COMEX gold prices."
                )

    top_level_meta = (
        {k: v for k, v in resp.data.items() if k not in ("results", "items", "web", "data")}
        if isinstance(resp.data, dict)
        else None
    )
    andi_headers = {
        k: v for k, v in resp.headers.items() if k.lower().startswith(("x-andi", "x-rate", "retry-after", "x-request"))
    }

    return {
        "label": label,
        "query": query,
        "status_code": resp.status_code,
        "latency_ms": round(resp.latency_ms, 1),
        "cost_dollars": resp.cost_dollars,
        "content_type": resp.content_type,
        "andi_headers": andi_headers,
        "warnings": resp.warnings,
        "top_level_keys": top_keys,
        "top_level_meta": top_level_meta,
        "result_count": total,
        "dates_present": dates_present,
        "finance_domain_count": finance_domain_count,
        "numeric_evidence_count": numeric_evidence_count,
        "stock_mention_count": stock_mention_count,
        "commodity_mention_count": commodity_mention_count,
        "findings": findings,
        "results": sample_results,
        "raw_first_result": results[0] if results else None,
    }


def _print_report(report: dict[str, Any]) -> None:
    print(f"\n{'=' * 78}")
    print(f"[{report['label']}] query={report['query']!r}")
    cost_str = f"${report['cost_dollars']:.6f}" if report["cost_dollars"] is not None else "n/a"
    print(
        f"HTTP {report['status_code']} | {report['latency_ms']} ms | cost={cost_str} "
        f"| results={report['result_count']} | content-type={report['content_type']}"
    )
    if report["top_level_keys"]:
        print(f"Top-level JSON keys: {report['top_level_keys']}")
    if report["warnings"]:
        print(f"Warnings: {report['warnings']}")

    if report["results"]:
        print("\nTop Results:")
        for r in report["results"]:
            date_tag = f" [{r['date']}]" if r["date"] else " [no-date]"
            type_tag = f" ({r['type']})" if r.get("type") else ""
            print(f"  {r['rank']}. {r['title']}{date_tag}{type_tag}")
            print(f"     {r['url']}")
            blurb = r["snippet"] or r["desc"]
            if blurb:
                print(f"     -> {blurb}")

    if report["findings"]:
        print("\nAudit Findings / Potential Issues:")
        for f in report["findings"]:
            print(f"  - {f}")
    else:
        print("\nAudit Findings: No obvious issues flagged.")


def _pick_fetch_candidate(results: list[dict[str, Any]]) -> str | None:
    """Prefer a real financial news article over static index/quote pages."""
    fallback: str | None = None
    for item in results:
        url = str(item.get("url") or "").strip()
        if not url.startswith("http"):
            continue
        if fallback is None:
            fallback = url
        low = url.lower()
        if any(skip in low for skip in ("/indices/", "/investing/stock/", "/currencies/", "/etfs/", "/quote/")):
            continue
        return url
    return fallback


def run_audit(
    query: str,
    *,
    clean_query_override: str | None = None,
    fetch_top: bool = True,
    single_call: bool = False,
    country: str = "IN",
    date_range: str = "7d",
    search_mode: str | None = None,
    dump_json: Path | None = None,
) -> int:
    client = AndiSearchClient()
    print(f"Using ANDI_API_KEY: {client.masked_key} (base={client.base_url})")

    summary: dict[str, Any] = {
        "ran_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_query": query,
        "probes": [],
        "fetch_probe": None,
        "agent_context_probe": None,
        "total_cost_dollars": 0.0,
    }

    def track_cost(resp: AndiResponse | None) -> None:
        if resp and resp.cost_dollars is not None:
            summary["total_cost_dollars"] += resp.cost_dollars

    if single_call:
        try:
            r = client.search(
                query,
                limit=6,
                country=country,
                date_range=date_range,
                search_mode=search_mode,
                metadata="full",
            )
            track_cost(r)
            rep = _audit_search_response(
                f"Single Query ({country}, {date_range}, mode={search_mode or 'auto'})",
                query,
                r,
                requested_country=country,
            )
            summary["probes"].append(rep)
            _print_report(rep)
        except AndiAPIError as exc:
            print(f"\n[Search FAILED] {exc}")
            summary["probes"].append({"label": "Single Query", "error": str(exc), "status_code": exc.status_code})
        print(f"\n{'=' * 78}")
        print(f"Total tracked Andi API cost: ${summary['total_cost_dollars']:.6f}")
        if dump_json is not None:
            dump_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Saved detailed JSON report to: {dump_json}")
        return 0 if any(isinstance(p, dict) and not p.get("error") for p in summary["probes"]) else 1

    # Probe 1: Exact raw user query (Hinglish + typo) with default JSON output + full metadata
    top_fetch_candidate: str | None = None
    try:
        r1 = client.search(query, limit=6, search_mode=search_mode, metadata="full")
        track_cost(r1)
        rep1 = _audit_search_response("Probe 1: Raw Query (JSON, metadata=full)", query, r1)
        summary["probes"].append(rep1)
        _print_report(rep1)
        top_fetch_candidate = _pick_fetch_candidate(rep1["results"])
    except AndiAPIError as exc:
        print(f"\n[Probe 1 FAILED] {exc}")
        summary["probes"].append({"label": "Probe 1", "error": str(exc), "status_code": exc.status_code})

    # Probe 2: Same raw query constrained to country + dateRange
    try:
        r2 = client.search(
            query,
            limit=6,
            country=country,
            date_range=date_range,
            search_mode=search_mode,
            metadata="full",
        )
        track_cost(r2)
        rep2 = _audit_search_response(
            f"Probe 2: Raw Query + country={country}, dateRange={date_range}",
            query,
            r2,
            requested_country=country,
        )
        summary["probes"].append(rep2)
        _print_report(rep2)
        candidate_2 = _pick_fetch_candidate(rep2["results"])
        if candidate_2:
            top_fetch_candidate = candidate_2
    except AndiAPIError as exc:
        print(f"\n[Probe 2 FAILED] {exc}")
        summary["probes"].append({"label": "Probe 2", "error": str(exc), "status_code": exc.status_code})

    # Probe 3: Dynamically normalized English financial query derived from user's query
    clean_query = (clean_query_override or "").strip() or normalize_financial_query(query, country=country)
    if clean_query.lower() == query.strip().lower():
        clean_query = f"{query.strip()} reasons latest market news"
    try:
        r3 = client.search(
            clean_query,
            limit=6,
            country=country,
            date_range=date_range,
            search_mode=search_mode,
            metadata="full",
        )
        track_cost(r3)
        rep3 = _audit_search_response(
            f"Probe 3: Normalized Financial Query ({country}, {date_range})",
            clean_query,
            r3,
            requested_country=country,
        )
        summary["probes"].append(rep3)
        _print_report(rep3)
        candidate_3 = _pick_fetch_candidate(rep3["results"])
        if candidate_3:
            top_fetch_candidate = candidate_3
    except AndiAPIError as exc:
        print(f"\n[Probe 3 FAILED] {exc}")
        summary["probes"].append({"label": "Probe 3", "error": str(exc), "status_code": exc.status_code})

    # Probe 4: Agent preset (`preset=agent`, LLM-ready markdown context) on raw query with CLI filters
    try:
        r4 = client.search(
            query,
            preset="agent",
            country=country,
            date_range=date_range,
            search_mode=search_mode,
            max_tokens=2500,
        )
        track_cost(r4)
        preview = r4.raw_text[:1200]
        agent_info = {
            "status_code": r4.status_code,
            "latency_ms": round(r4.latency_ms, 1),
            "cost_dollars": r4.cost_dollars,
            "content_type": r4.content_type,
            "warnings": r4.warnings,
            "char_length": len(r4.raw_text),
            "preview": preview,
        }
        summary["agent_context_probe"] = agent_info
        print(f"\n{'=' * 78}")
        cost_str = f"${r4.cost_dollars:.6f}" if r4.cost_dollars is not None else "n/a"
        print(
            f"[Probe 4: preset=agent Markdown Context] HTTP {r4.status_code} | "
            f"{r4.latency_ms:.1f} ms | cost={cost_str} | chars={len(r4.raw_text)}"
        )
        if r4.warnings:
            print(f"Warnings: {r4.warnings}")
        print("\n--- Context Preview (first 1200 chars) ---")
        print(preview)
    except AndiAPIError as exc:
        print(f"\n[Probe 4 FAILED] {exc}")
        summary["agent_context_probe"] = {"error": str(exc), "status_code": exc.status_code}

    # Probe 5: /api/v1/fetch on top financial article for THIS query
    if fetch_top and top_fetch_candidate:
        fetch_focus = f"{clean_query} reasons numbers"
        try:
            rf = client.fetch(
                top_fetch_candidate,
                query=fetch_focus,
                preset="agent",
                max_content_length=4000,
            )
            track_cost(rf)
            fetch_info = {
                "target_url": top_fetch_candidate,
                "status_code": rf.status_code,
                "latency_ms": round(rf.latency_ms, 1),
                "cost_dollars": rf.cost_dollars,
                "content_type": rf.content_type,
                "warnings": rf.warnings,
                "char_length": len(rf.raw_text),
                "preview": rf.raw_text[:1200],
            }
            summary["fetch_probe"] = fetch_info
            print(f"\n{'=' * 78}")
            cost_str = f"${rf.cost_dollars:.6f}" if rf.cost_dollars is not None else "n/a"
            print(
                f"[Probe 5: /api/v1/fetch] HTTP {rf.status_code} | {rf.latency_ms:.1f} ms | "
                f"cost={cost_str} | chars={len(rf.raw_text)}"
            )
            print(f"URL: {top_fetch_candidate}")
            if rf.warnings:
                print(f"Warnings: {rf.warnings}")
            print("\n--- Fetch Preview (first 1200 chars) ---")
            print(rf.raw_text[:1200])
        except AndiAPIError as exc:
            print(f"\n[Probe 5 /api/v1/fetch FAILED] URL={top_fetch_candidate} | {exc}")
            summary["fetch_probe"] = {
                "target_url": top_fetch_candidate,
                "error": str(exc),
                "status_code": exc.status_code,
                "body": exc.body,
            }

    print(f"\n{'=' * 78}")
    print(f"Total tracked Andi API cost across probes: ${summary['total_cost_dollars']:.6f}")

    if dump_json is not None:
        dump_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved detailed JSON report to: {dump_json}")

    any_probe_ok = any(
        isinstance(p, dict) and not p.get("error") for p in summary["probes"]
    ) or (
        isinstance(summary["agent_context_probe"], dict)
        and not summary["agent_context_probe"].get("error")
    )
    return 0 if any_probe_ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Search financial data with Andi Search API and audit response quality."
    )
    parser.add_argument(
        "query",
        nargs="?",
        default="gold stokc kyo gira",
        help="Search query to test (default: 'gold stokc kyo gira').",
    )
    parser.add_argument(
        "--single",
        action="store_true",
        help="Run a single cost-saving search call instead of the full 5-probe audit.",
    )
    parser.add_argument(
        "--country",
        default="IN",
        help="ISO 3166-1 country bias (default: IN).",
    )
    parser.add_argument(
        "--date-range",
        default="7d",
        help="Recency filter: 24h, 7d, 30d, 90d, 1y (default: 7d).",
    )
    parser.add_argument(
        "--search-mode",
        default=None,
        help="Optional Andi searchMode (instant, low-cost, fast, balanced, deep, exhaustive).",
    )
    parser.add_argument(
        "--clean-query",
        default=None,
        help="Optional explicit English query for Probe 3 (auto-normalized from `query` if omitted).",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip the /api/v1/fetch probe.",
    )
    parser.add_argument(
        "--dump-json",
        type=Path,
        default=None,
        help="Optional path to save full structured audit output as JSON.",
    )
    args = parser.parse_args(argv)
    return run_audit(
        args.query,
        clean_query_override=args.clean_query,
        fetch_top=not args.no_fetch,
        single_call=args.single,
        country=args.country,
        date_range=args.date_range,
        search_mode=args.search_mode,
        dump_json=args.dump_json,
    )


if __name__ == "__main__":
    raise SystemExit(main())
