from web import shorten

URL = "http://site:8080"


def test_short_message_is_untouched():
    assert shorten.shorten("⏰ <b>Dans 10 min</b>\nRéseaux", URL) == "⏰ <b>Dans 10 min</b>\nRéseaux"


def test_long_message_keeps_three_lines_and_links_the_site():
    text = "☀️ <b>Ta journée</b>\n\n9h Réseaux\n10h <i>Maths</i>\n14h Sport\n16h Projet"
    out = shorten.shorten(text, URL)
    assert out.startswith("☀️ <b>Ta journée</b>\n9h Réseaux\n10h <i>Maths</i>")
    assert "14h Sport" not in out
    assert out.endswith('… <a href="http://site:8080/a-voir">Voir sur le site</a>')


def test_unbalanced_tags_fall_back_to_plain_text():
    text = "<b>Titre\nligne 2\nligne 3\nligne 4</b>\nligne 5"
    out = shorten.shorten(text, URL)
    assert "<b>" not in out and out.startswith("Titre ligne 2 ligne 3")
    assert shorten.balanced(out)


def test_very_long_line_is_cut_and_escaped():
    text = "a < b " + "x" * 600
    out = shorten.shorten(text, None)
    first = out.split("\n")[0]
    assert len(first) <= shorten.MAX_CHARS + 10 and "&lt;" in first and first.endswith("…")
    assert out.endswith("(la suite sur le site)")


def test_title_of_is_first_plain_line():
    assert shorten.title_of("\n⚠️ <b>Mail INSA : problème</b>\nDétail") == "⚠️ Mail INSA : problème"


def test_site_url_prefers_public_url():
    assert shorten.site_url({"WEB_PUBLIC_URL": "http://x/"}) == "http://x"
    assert shorten.site_url({"WEB_HOST": "100.1.2.3", "WEB_PORT": "8080"}) == "http://100.1.2.3:8080"


def test_shortened_only_changes_what_telegram_gets():
    sent = []
    send = shorten.shortened(lambda t, b=None: sent.append((t, b)) or True, URL)
    assert send("1\n2\n3\n4", [("ok", "ok:1")]) is True
    assert sent[0][0].startswith("1\n2\n3\n…") and sent[0][1] == [("ok", "ok:1")]
