from __future__ import annotations

import re

from tests.web.test_pages import make
from tests.web.test_server import login, run
from web import server


def test_asset_version_follows_file_content(tmp_path):
    (tmp_path / "a.css").write_text("body{}", encoding="utf-8")
    (tmp_path / "b.js").write_text("1", encoding="utf-8")
    a = server.asset_version(tmp_path)
    assert len(a) == 10 and int(a, 16) >= 0
    (tmp_path / "b.js").write_text("2", encoding="utf-8")
    b = server.asset_version(tmp_path)
    assert b != a
    (tmp_path / "b.js").write_text("2", encoding="utf-8")   # même contenu réécrit
    assert server.asset_version(tmp_path) == b


def test_pages_carry_version_and_header():
    app, _db = make()
    version = server.asset_version()

    async def scenario(client):
        await login(client)
        page = await client.get("/")
        page_text = await page.text()
        frag = await client.get("/fragment/home")
        static = await client.get("/static/app.css")
        return page, page_text, frag, static

    page, text, frag, static = run(app, scenario)
    assert f'<meta name="app-version" content="{version}">' in text
    found = re.findall(r'/static/[\w./-]+\.(?:css|js)(\?v=\w+)?"', text)
    assert len(found) == 6 and set(found) == {f"?v={version}"}
    assert page.headers["X-App-Version"] == version
    assert frag.headers["X-App-Version"] == version
    assert "X-App-Version" not in static.headers
