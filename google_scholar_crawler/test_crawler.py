import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from google_scholar_crawler import main as crawler


def response(data):
    return io.BytesIO(json.dumps(data).encode())


class CrawlerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.results = Path(directory.name)
        self.stats = self.results / "gs_data.json"
        self.badge = self.results / "gs_data_shieldsio.json"
        env = patch.dict(os.environ, GOOGLE_SCHOLAR_ID="abc", SERPAPI_KEY="test-key")
        env.start()
        self.addCleanup(env.stop)
        request = patch.object(crawler, "urlopen")
        self.request = request.start()
        self.addCleanup(request.stop)
        self.page = {
            "author": {"name": "Test Author"},
            "cited_by": {
                "table": [
                    {"h_index": {"all": 12}},
                    {"citations": {"since_2021": 920, "all": "1,234"}},
                ],
                "graph": [{"year": 2025, "citations": "53"}],
            },
            "articles": [
                {"citation_id": "abc:p1", "title": "Paper 1", "cited_by": {"value": 50}},
                {"citation_id": "abc:p2", "title": "Paper 2"},
            ],
        }

    def test_direct_does_not_need_serpapi(self):
        del os.environ["SERPAPI_KEY"]
        author = {
            "name": "Test Author", "scholar_id": "abc", "citedby": 51,
            "publications": [{"author_pub_id": "abc:p1", "num_citations": 50}],
        }
        with patch.object(crawler, "crawl", return_value=author):
            crawler.main([], self.results)
        self.request.assert_not_called()
        self.assertEqual(json.loads(self.stats.read_text())["citedby"], "51")

    def test_fallback_preserves_total_and_per_paper_format(self):
        self.request.return_value = response(self.page)
        with patch.object(crawler, "crawl") as direct:
            crawler.main(["--serpapi"], self.results)
        direct.assert_not_called()
        self.request.assert_called_once()
        url = urlsplit(self.request.call_args.args[0])
        self.assertEqual(url.hostname, "serpapi.com")
        params = parse_qs(url.query)
        self.assertEqual(params["engine"], ["google_scholar_author"])
        self.assertEqual(params["author_id"], ["abc"])
        self.assertEqual(params["num"], ["100"])
        self.assertEqual(params["api_key"], ["test-key"])
        data = json.loads(self.stats.read_text())
        self.assertEqual(data["citedby"], "1234")
        self.assertEqual(data["citedby5y"], 920)
        self.assertEqual(data["hindex"], 12)
        self.assertEqual(data["cites_per_year"], {"2025": 53})
        self.assertEqual(data["publications"]["abc:p1"]["num_citations"], 50)
        self.assertEqual(data["publications"]["abc:p2"]["num_citations"], 0)
        self.assertEqual(json.loads(self.badge.read_text())["message"], "1234")
        self.assertNotIn("test-key", self.stats.read_text() + self.badge.read_text())

    def test_pagination_uses_next_offset_on_same_host(self):
        self.page["serpapi_pagination"] = {"next": "https://other.invalid/"}
        second = {"articles": [{"citation_id": "abc:p3", "title": "Paper 3"}]}
        self.request.side_effect = [response(self.page), response(second)]
        crawler.main(["--serpapi"], self.results)
        url = urlsplit(self.request.call_args.args[0])
        self.assertEqual(url.hostname, "serpapi.com")
        self.assertEqual(parse_qs(url.query)["start"], ["2"])
        self.assertEqual(len(json.loads(self.stats.read_text())["publications"]), 3)

    def test_missing_secret_fails_without_requesting(self):
        os.environ["SERPAPI_KEY"] = " "
        with self.assertRaisesRegex(SystemExit, "SERPAPI_KEY"):
            crawler.main(["--serpapi"], self.results)
        self.request.assert_not_called()

    def test_failed_fetch_does_not_overwrite_previous_results(self):
        self.stats.write_text("previous stats")
        self.badge.write_text("previous badge")
        with patch.object(crawler, "crawl", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                crawler.main([], self.results)
        for bad_page in (
            {"error": "failed with test-key"},
            {**self.page, "cited_by": {"table": []}},
            {**self.page, "articles": []},
            {**self.page, "articles": self.page["articles"] * 2},
        ):
            self.request.return_value = response(bad_page)
            with self.assertRaises(ValueError) as error:
                crawler.main(["--serpapi"], self.results)
            self.assertNotIn("test-key", str(error.exception))
        self.assertEqual(self.stats.read_text(), "previous stats")
        self.assertEqual(self.badge.read_text(), "previous badge")

    def test_http_errors_hide_key(self):
        self.request.side_effect = HTTPError("https://serpapi.com", 401, "test-key", {}, None)
        with self.assertRaisesRegex(RuntimeError, "HTTP 401") as error:
            crawler.main(["--serpapi"], self.results)
        self.assertNotIn("test-key", str(error.exception))


if __name__ == "__main__":
    unittest.main()
