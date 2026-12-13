import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen


def crawl(scholar_id):
    # The fallback can run even if installing or importing scholarly failed.
    from scholarly import scholarly

    scholarly.set_timeout(20)
    scholarly.set_retries(2)
    author = scholarly.search_author_id(scholar_id)
    return scholarly.fill(author, sections=["basics", "indices", "counts", "publications"])


def serpapi_page(scholar_id, api_key, start):
    params = urlencode({
        "engine": "google_scholar_author",
        "author_id": scholar_id,
        "hl": "en",
        "num": 100,
        "start": start,
        "api_key": api_key,
    })
    # The request URL contains the key. Never log it or the raw error body.
    try:
        with urlopen(f"https://serpapi.com/search.json?{params}", timeout=45) as response:
            data = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"SerpApi returned HTTP {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"SerpApi request failed ({type(exc).__name__})") from None

    if "error" in data or data.get("search_metadata", {}).get("status", "Success") != "Success":
        raise ValueError("SerpApi search failed. Check the key and remaining quota.")
    if data.get("search_parameters", {}).get("author_id", scholar_id) != scholar_id:
        raise ValueError("SerpApi returned a different author")
    return data


def parse_count(value):
    if isinstance(value, str):
        value = value.replace(",", "").strip()
        if value.isdecimal():
            return int(value)
    if type(value) is not int or value < 0:
        raise ValueError("Invalid citation count")
    return value


def crawl_serpapi(scholar_id, api_key):
    page = serpapi_page(scholar_id, api_key, 0)
    profile = page["author"]
    stats = page["cited_by"]
    metrics = {key: values for row in stats["table"] for key, values in row.items()}
    author = {
        "scholar_id": scholar_id,
        "source": "SERPAPI",
        "name": profile["name"],
        "affiliation": profile.get("affiliations", ""),
        "interests": [item["title"] for item in profile.get("interests", [])],
        "homepage": profile.get("website", ""),
        "url_picture": profile.get("thumbnail", ""),
        "cites_per_year": {
            str(row["year"]): parse_count(row["citations"]) for row in stats.get("graph", [])
        },
        "publications": serpapi_publications(page, scholar_id, api_key),
    }
    for key, field in (("citations", "citedby"), ("h_index", "hindex"), ("i10_index", "i10index")):
        for period, value in metrics.get(key, {}).items():
            if period == "all":
                author[field] = parse_count(value)
            elif period.startswith("since_"):
                author[field + "5y"] = parse_count(value)
    return author


def serpapi_publications(page, scholar_id, api_key):
    start = 0
    while True:
        articles = page["articles"]
        if not articles:
            raise ValueError("SerpApi returned an empty publication page")
        for article in articles:
            citations = (article.get("cited_by") or {}).get("value")
            yield {
                "author_pub_id": article["citation_id"],
                "bib": {"title": article["title"], "pub_year": str(article.get("year") or "")},
                "num_citations": 0 if citations is None else citations,
            }
        if not page.get("serpapi_pagination", {}).get("next"):
            return
        # Rebuild the request with the same host and parameters for every page.
        start += len(articles)
        page = serpapi_page(scholar_id, api_key, start)


def prepare_stats(author, scholar_id):
    if not author.get("name") or author["scholar_id"] != scholar_id:
        raise ValueError("Invalid Scholar profile")
    citedby = parse_count(author.get("citedby"))
    publications = {}
    for paper in author["publications"]:
        paper_id = paper["author_pub_id"]
        if not paper_id.startswith(scholar_id + ":") or paper_id in publications:
            raise ValueError("Invalid or duplicate publication ID")
        paper["num_citations"] = parse_count(paper["num_citations"])
        publications[paper_id] = paper
    if not publications:
        raise ValueError("No publications returned")

    author["publications"] = publications
    author["citedby"] = str(citedby)
    author["updated"] = datetime.now(timezone.utc).isoformat()
    return author


def main(argv=None, results=Path("results")):
    parser = argparse.ArgumentParser()
    parser.add_argument("--serpapi", action="store_true", help="Use the SerpApi fallback")
    args = parser.parse_args(argv)
    scholar_id = os.environ.get("GOOGLE_SCHOLAR_ID", "").strip()
    if not scholar_id:
        raise SystemExit("GOOGLE_SCHOLAR_ID is required")

    if args.serpapi:
        api_key = os.environ.get("SERPAPI_KEY", "").strip()
        if not api_key:
            raise SystemExit("Direct fetch failed. Add SERPAPI_KEY to the repository's Actions secrets.")
        author = crawl_serpapi(scholar_id, api_key)
    else:
        author = crawl(scholar_id)
    author = prepare_stats(author, scholar_id)
    shield = {"schemaVersion": 1, "label": "citations", "message": author["citedby"], "color": "9cf"}
    results.mkdir(exist_ok=True)
    for name, data in [("gs_data.json", author), ("gs_data_shieldsio.json", shield)]:
        (results / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"{author['name']}: {author['citedby']} citations, {len(author['publications'])} publications")


if __name__ == "__main__":
    main()
