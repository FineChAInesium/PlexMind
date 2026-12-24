"""How the dashboard's files are served.

After an upgrade a browser showed the new page with the stylesheet it had kept
from the version before: the page changes with every release, the stylesheet
rarely, and a browser may reuse a file for a share of its age without asking.
"""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import main


ROOT = Path(__file__).resolve().parents[1]


def test_browser_asks_before_reusing_the_page_or_its_stylesheet():
    client = TestClient(main.app)
    for path in ("/", "/static/css/styles.css", "/static/icon.png"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache", path


def test_unchanged_stylesheet_is_not_sent_again():
    client = TestClient(main.app)
    first = client.get("/static/css/styles.css")
    again = client.get("/static/css/styles.css", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["cache-control"] == "no-cache"


def test_demo_page_is_published_with_the_files_it_asks_for():
    # The public demo is served from /PlexMind/, where "/static/..." is another
    # site's address: the workflow has to copy each file and make its address
    # relative, or the demo shows without styles.
    page = (ROOT / "plexmind" / "app" / "static" / "index.html").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    asked_for = set(re.findall(r'="/static/([^"?]+)"', page))
    assert "css/styles.css" in asked_for
    assert """-e 's|="/static/|="static/|g'""" in workflow
    for name in asked_for:
        assert f"cp plexmind/app/static/{name} _site/static/" in workflow, name
    # A stylesheet rebuilt on its own has to publish the demo again too.
    assert "- 'plexmind/app/static/css/styles.css'" in workflow
