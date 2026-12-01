from __future__ import annotations

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import urllib.error

from clipagent.andi_search import (
    AndiAPIError,
    AndiResponse,
    AndiSearchClient,
    _extract_cost,
    _extract_warnings,
    get_andi_api_key,
    is_suspicious_quote_hijack,
    merge_search_and_news_results,
    normalize_financial_query,
)


class _FakeHTTPResponse:
    def __init__(self, body: str, *, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self._body = body.encode("utf-8")
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class AndiSearchClientTests(unittest.TestCase):
    def test_get_andi_api_key_prefers_explicit(self) -> None:
        self.assertEqual(get_andi_api_key("ak-test-1234"), "ak-test-1234")

    def test_extract_cost_and_warnings(self) -> None:
        headers = {"X-Andi-Cost-Dollars": "0.0025"}
        data = {"warnings": ["dateRange adjusted"], "results": []}
        self.assertAlmostEqual(_extract_cost(headers, data) or 0.0, 0.0025)
        self.assertEqual(_extract_warnings(data, ""), ["dateRange adjusted"])

    def test_search_sends_api_key_header_and_parses_json(self) -> None:
        captured: dict[str, object] = {}

        def fake_urlopen(req, timeout=30.0):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            payload = json.dumps(
                {
                    "results": [
                        {
                            "title": "Gold prices dip 1.2%",
                            "link": "https://www.moneycontrol.com/news/gold-dip",
                            "desc": "MCX gold fell 1.2% to Rs 75,000.",
                            "source": "moneycontrol.com",
                            "date": "2026-11-22",
                        }
                    ],
                    "metrics": {"cost_dollars": 0.004},
                }
            )
            return _FakeHTTPResponse(
                payload,
                headers={"Content-Type": "application/json", "X-Andi-Cost-Dollars": "0.004"},
            )

        client = AndiSearchClient(api_key="ak-secret-value-9999")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = client.search("gold stokc kyo gira", country="IN", date_range="7d", limit=5)

        self.assertIsInstance(resp, AndiResponse)
        self.assertEqual(resp.status_code, 200)
        self.assertAlmostEqual(resp.cost_dollars or 0.0, 0.004)
        self.assertIn("country=IN", str(captured["url"]))
        self.assertIn("dateRange=7d", str(captured["url"]))
        self.assertNotIn("ak-secret", str(captured["url"]))
        headers_lower = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(headers_lower.get("x-api-key"), "ak-secret-value-9999")

    def test_http_error_raises_structured_andi_error(self) -> None:
        err = urllib.error.HTTPError(
            url="https://api.andiai.com/api/v1/search?q=gold",
            code=401,
            msg="Unauthorized",
            hdrs={},
            fp=io.BytesIO(b'{"error":"invalid_api_key"}'),
        )
        client = AndiSearchClient(api_key="ak-bad")
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(AndiAPIError) as ctx:
                client.search("gold")
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.body, {"error": "invalid_api_key"})

    def test_dotenv_has_andi_key_loaded(self) -> None:
        # Ensure real .env in repo parses cleanly without exposing value
        env_path = Path(__file__).resolve().parents[1] / ".env"
        if env_path.is_file():
            key = get_andi_api_key()
            self.assertTrue(len(key) > 10)

    def test_quote_hijack_and_news_merge_helpers(self) -> None:
        sample = {
            "quote": {
                "symbol": "GOLD",
                "name": "Gold.com Inc",
                "exchange": "NYSE",
                "currency": "USD",
                "price": 38.72,
                "changePercent": 7.14,
            },
            "results": [{"link": "https://a.example/1", "title": "A"}],
            "news": [
                {"link": "https://a.example/1", "title": "A dup"},
                {"link": "https://b.example/2", "title": "B news-only"},
            ],
        }
        hijack = is_suspicious_quote_hijack(sample, query="gold stokc kyo gira", country="IN")
        self.assertIsNotNone(hijack)
        self.assertIn("Gold.com Inc", hijack or "")
        merged = merge_search_and_news_results(sample)
        self.assertEqual([m["link"] for m in merged], ["https://a.example/1", "https://b.example/2"])

    def test_normalize_financial_query_hinglish_and_typos(self) -> None:
        self.assertEqual(
            normalize_financial_query("nifty bank kyo gira", country="IN"),
            "why did nifty bank fall recently India NSE",
        )
        self.assertEqual(
            normalize_financial_query("gold stokc kyo gira", country="IN"),
            "why did gold stock fall recently India MCX",
        )
        self.assertEqual(
            normalize_financial_query("hdfc share aaj kyu badha", country="IN"),
            "why did hdfc share rise today India NSE",
        )
        self.assertEqual(
            normalize_financial_query("why did goldbees and mcx gold fall", country="IN"),
            "why did goldbees and mcx gold fall",
        )


if __name__ == "__main__":
    unittest.main()
