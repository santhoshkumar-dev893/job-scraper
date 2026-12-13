from ingest.locations import cities_in, is_in_country, primary_city
from ingest.text import content_hash, dedup_key, html_to_markdown


def test_india_detection():
    for loc in ["Bangalore, Karnataka", "Remote - India", "Gurgaon", "Pune, IN", "Hyderabad; London"]:
        assert is_in_country(loc, ["India"]), loc
    for loc in ["San Francisco, CA", "London, UK", "Remote - US", "Indianapolis, IN", "Austin, TX", ""]:
        assert not is_in_country(loc, ["India"]), loc


def test_city_normalisation():
    assert cities_in("Bangalore / Gurgaon / bengaluru") == ["Bengaluru", "Gurugram"]
    assert primary_city("Remote") is None


def test_html_to_markdown_unescapes_greenhouse_content():
    escaped = "&lt;h2&gt;Requirements&lt;/h2&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;"
    out = html_to_markdown(escaped)
    assert "## Requirements" in out and "- Python" in out


def test_html_to_markdown_drops_scripts():
    assert "alert" not in html_to_markdown("<p>Hi</p><script>alert(1)</script>")


def test_content_hash_ignores_whitespace_and_case():
    assert content_hash("Hello   World\n") == content_hash("hello world")


def test_dedup_key_ignores_company_suffix_but_keeps_city():
    a = dedup_key("Acme Technologies Pvt Ltd", "Senior Backend Engineer", "Bengaluru")
    b = dedup_key("Acme", "Senior Backend Engineer", "Bengaluru")
    c = dedup_key("Acme", "Senior Backend Engineer", "Pune")
    assert a == b and a != c


def test_south_india_cities():
    assert cities_in("Madurai, Tamil Nadu") == ["Madurai"]
    assert cities_in("Kovai") == ["Coimbatore"]
    assert cities_in("Infopark, Ernakulam") == ["Kochi"]
    assert cities_in("Chennai / Hyderabad") == ["Chennai", "Hyderabad"]
