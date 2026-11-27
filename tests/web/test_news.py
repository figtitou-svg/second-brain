from datetime import datetime, timezone

import pytest

from web import news

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>  Un   titre </title><link>https://ex.fr/a</link><pubDate>Fri, 27 Nov 2026 10:00:00 +0000</pubDate></item>
<item><title>Piege</title><link>javascript:alert(1)</link></item>
<item><title>Deux</title><link>https://ex.fr/b</link></item>
<item><title>Trois</title><link>https://ex.fr/c</link></item>
<item><title>Quatre</title><link>https://ex.fr/d</link></item>
</channel></rss>"""
ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>
<entry><title>Alerte</title><link href="https://cert.fr/1"/><updated>2026-11-27T08:00:00Z</updated></entry></feed>"""
NOW = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)


def test_parse_rss_keeps_three_safe_items():
    items = news.parse(RSS)
    assert [i.title for i in items] == ["Un titre", "Deux", "Trois"]
    assert items[0].at == datetime(2026, 11, 27, 10, tzinfo=timezone.utc)


def test_parse_atom():
    (i,) = news.parse(ATOM)
    assert i.url == "https://cert.fr/1" and news.age(i.at, NOW) == "il y a 4 h"


def test_cache_keeps_old_titles_when_a_source_fails():
    calls = {"n": 0}

    def fetcher(url):
        calls["n"] += 1
        if url == "b" and calls["n"] > 2:
            raise OSError("réseau")
        return RSS if url == "a" else ATOM
    c = news.NewsCache([("Tech", "a"), ("Monde", "b")], fetcher, clock=lambda: NOW)
    assert c.get() == []
    assert c.refresh() == 5                    # tous les titres lisibles (jusqu'à 10 par flux) pour le résumé
    c.refresh()
    feeds = c.get()
    assert [f.name for f in feeds] == ["Tech", "Monde"] and feeds[1].items[0].title == "Alerte"
    assert feeds[0].items[0].age == "il y a 2 h"


def test_all_sources_down_is_reported():
    c = news.NewsCache([("Tech", "a")], lambda u: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(RuntimeError):
        c.refresh()


def test_feeds_from_env():
    assert news.feeds_from_env({}) == list(news.DEFAULT_FEEDS)
    assert news.feeds_from_env({"NEWS_FEEDS": "off"}) == []
    assert news.feeds_from_env({"NEWS_FEEDS": "Cyber|https://x/f, Bad|ftp://y"}) == [("Cyber", "https://x/f")]


def test_daily_brief_is_written_once_and_survives_restart(tmp_path):
    c = news.NewsCache([("Tech", "a"), ("Monde", "b")], lambda u: RSS if u == "a" else ATOM, clock=lambda: NOW)
    c.load_brief(tmp_path / "brief.json")
    c.refresh()
    prompts = []

    def llm(prompt):
        prompts.append(prompt)
        return "1. 🔐 Une faille corrigée.\n- 🌍 Accord européen sur la défense.\n**🤖 Un processeur RISC-V.**\n"
    morning = datetime(2026, 11, 27, 5, tzinfo=timezone.utc)
    assert not c.update_brief(llm, morning) and prompts == []                 # avant 6 h : rien
    assert c.update_brief(llm, NOW)
    assert "Un titre" in prompts[0] and "Quatre" in prompts[0] and "[Monde]" in prompts[0]
    b = c.brief("2026-11-27")
    assert b.lines == ["🔐 Une faille corrigée.", "🌍 Accord européen sur la défense.", "🤖 Un processeur RISC-V."]
    assert not c.update_brief(llm, NOW) and len(prompts) == 1                # une fois par jour
    again = news.NewsCache([("Tech", "a")])
    again.load_brief(tmp_path / "brief.json")
    assert again.brief("2026-11-27").lines == b.lines and again.brief("2026-11-28") is None


def test_oldest_first_feeds_are_sorted_and_old_titles_skipped():
    xml = b"""<rss><channel>
<item><title>Vieille faille</title><link>https://c/1</link><pubDate>Mon, 17 Nov 2026 10:00:00 +0000</pubDate></item>
<item><title>Faille Postfix</title><link>https://c/2</link><pubDate>Thu, 26 Nov 2026 10:00:00 +0000</pubDate></item>
<item><title>Faille Laravel</title><link>https://c/3</link><pubDate>Fri, 27 Nov 2026 09:00:00 +0000</pubDate></item>
</channel></rss>"""
    items = news.parse(xml, 10)
    assert [i.title for i in items] == ["Faille Laravel", "Faille Postfix", "Vieille faille"]
    assert [i.title for i in news.parse(xml, 1)] == ["Faille Laravel"]
    prompts = []
    news.write_brief([news.Feed("Cyber", items)], lambda p: prompts.append(p) or "🔐 Faille Laravel corrigée.",
                     "2026-11-27", NOW)
    assert "Laravel" in prompts[0] and "Postfix" in prompts[0] and "Vieille" not in prompts[0]


def test_cert_fr_is_a_default_source():
    assert ("Cyber", "https://www.cert.ssi.gouv.fr/feed/") in news.DEFAULT_FEEDS


def test_promos_never_reach_the_brief():
    for t in ("Black Friday : les meilleures offres", "Bon plan : la PS5 à prix cassé", "iPhone 16 à -30 %",
              "Les soldes d'hiver commencent", "Code promo Fnac", "Des centaines de deals chez Amazon"):
        assert news.is_promo(t), t
    for t in ("Une faille dans OpenSSH", "Sommet européen sur la défense", "Le prix Nobel de physique"):
        assert not news.is_promo(t), t
    feeds = [news.Feed("Tech", [news.Item("Black Friday : -50 % sur les SSD", "https://x/1"),
                                news.Item("Faille critique dans Chrome", "https://x/2")])]
    prompts = []

    def llm(p):
        prompts.append(p)
        return "🔐 Faille critique dans Chrome.\n🛍️ Des promos Black Friday partout.\n🌍 Accord à Bruxelles."
    b = news.write_brief(feeds, llm, "2026-11-27")
    assert "SSD" not in prompts[0] and "Chrome" in prompts[0]
    assert b.lines == ["🔐 Faille critique dans Chrome.", "🌍 Accord à Bruxelles."]


def test_brief_unusable_answer_keeps_nothing():
    c = news.NewsCache([("Tech", "a")], lambda u: RSS, clock=lambda: NOW)
    c.refresh()
    assert not c.update_brief(lambda p: "ok", NOW) and c.brief() is None
