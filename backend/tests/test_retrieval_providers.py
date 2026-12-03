from app.research_harness.web import KeenableTinyFishProvider


def test_search_falls_back_to_tinyfish_when_keenable_has_no_results():
    provider = KeenableTinyFishProvider("k", "t")
    calls = []

    def request(name, url, method, body=None):
        calls.append(name)
        if name == "keenable":
            return {"results": [], "usage": {"credits": 1}}
        return {
            "results": [
                {"position": 1, "site_name": "example.org", "title": "A paper", "snippet": "Evidence", "url": "https://example.org/paper"}
            ]
        }

    provider._request = request
    result = provider.search("Indian materials research laboratory", 10)

    assert calls == ["keenable", "tinyfish"]
    assert result["success"] is True
    assert result["data"]["web"][0]["position"] == 1


def test_fetch_uses_tinyfish_after_keenable_page_error():
    provider = KeenableTinyFishProvider("k", "t")
    calls = []

    def request(name, url, method, body=None):
        calls.append(name)
        if name == "keenable":
            return {"results": [{"url": "https://example.org", "error": {"code": "unavailable"}}]}
        return {
            "results": [{"url": "https://example.org", "final_url": "https://example.org/page", "title": "Page", "text": "Exact page text"}],
            "errors": [],
        }

    provider._request = request
    result = provider.extract("https://example.org")

    assert calls == ["keenable", "tinyfish"]
    assert result[0]["content"] == "Exact page text"
    assert result[0]["final_url"] == "https://example.org/page"
