"""
HubDrive must not be findable without its link (GT Hub, 8 Dec 2026, before
hosting it on a public server): no search engine may index any of it.
"""
from fastapi.testclient import TestClient


def test_every_answer_says_noindex_and_robots_txt_keeps_crawlers_out():
    from api.main import app
    c = TestClient(app, base_url="http://localhost")
    r = c.get("/robots.txt")
    assert r.status_code == 200 and r.text == "User-agent: *\nDisallow: /\n"
    for path in ("/robots.txt", "/health", "/dashboard/signin.html", "/auth/status", "/scout/list"):
        tag = c.get(path, follow_redirects=False).headers.get("x-robots-tag", "")
        assert "noindex" in tag and "nofollow" in tag, path


def test_the_pages_themselves_say_noindex_and_send_no_referrer():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "ui" / "static"
    for page in ("index.html", "signin.html", "setup.html"):
        html = (root / page).read_text()
        assert '<meta name="robots" content="noindex, nofollow, noarchive">' in html, page
        assert '<meta name="referrer" content="no-referrer">' in html, page
