import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from web import stages

TZ = ZoneInfo("Europe/Paris")
TODAY = date(2026, 12, 2)
NOW = datetime(2026, 12, 2, 10, tzinfo=TZ)


def contact(nom, statut, relance=None, reponse=None, url="https://notion.so/x"):
    return {"nom": nom, "statut": statut, "canal": "Mail", "priorite": "Haute", "entreprise": "Thales",
            "poste": "RSSI", "dernier_envoi": "2026-11-30", "prochaine_relance": relance,
            "derniere_reponse": reponse, "etape": "", "url": url, "societe_ids": []}


SNAP = {"maj": "2026-12-02T09:31:42+01:00", "donnees": {
    "contacts": [contact("Ana", "Réponse reçue", reponse="2026-12-01"),
                 contact("Bob", "Message envoyé", relance="2026-11-30"),
                 contact("Cid", "Message envoyé", relance="2026-12-02"),
                 contact("Dan", "Message envoyé", relance="2026-12-20"),
                 contact("Eve", "À contacter", url="javascript:alert(1)"),
                 contact("Fay", "Mystère")],
    "entreprises": {"a": {"nom": "Thales"}},
    "echeances": [{"cle": "seance:2026-12-03", "date": "2026-12-03", "statut": "À faire", "notes": "Préparer", "tache": "", "url": ""},
                  {"cle": "cv", "date": "2026-12-10", "statut": "À faire", "notes": "", "tache": "Refaire le CV", "url": "https://n/cv"}],
    "seances": [{"titre": "Séance", "date": "2026-12-02", "attente": "Remercier Romain\n\nRelancer Lyra"}]}}


def test_build_dashboard_parts():
    v = stages.build(SNAP, TODAY, None, NOW, "http://h:8081")
    assert v.seance == date(2026, 12, 3) and not v.seance_late and v.seance_notes == "Préparer"
    assert v.attente == ["Remercier Romain", "Relancer Lyra"]
    assert [c.nom for c in v.reponses] == ["Ana"]
    assert [(r.contact.nom, r.state) for r in v.relances] == [("Bob", "late"), ("Cid", "today")]   # Dan : au-delà de 14 j
    assert dict(v.kpis)["À contacter"] == "1" and dict(v.kpis)["Taux de réponse"] == "20 %"
    assert v.a_preparer == [("Refaire le CV", date(2026, 12, 10), "https://n/cv")]
    assert [c.nom for c in v.contacts][:1] == ["Ana"] and v.contacts[-1].nom == "Fay"   # statut inconnu en dernier
    assert next(c for c in v.contacts if c.nom == "Eve").url is None                    # lien douteux ignoré
    assert not v.stale and v.full_url == "http://h:8081"


def test_filter_and_stale_copy():
    v = stages.build(SNAP, TODAY, "Message envoyé", NOW + timedelta(hours=3))
    assert {c.nom for c in v.contacts} == {"Bob", "Cid", "Dan"} and v.statut == "Message envoyé" and v.stale
    assert stages.build(SNAP, TODAY, "inconnu", NOW).statut is None
    assert ("Mystère", 1) in stages.build(SNAP, TODAY, None, NOW).chips


def test_missing_or_broken_snapshot(tmp_path):
    assert stages.read(tmp_path / "absent.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert stages.read(bad) is None and stages.build(None, TODAY) is None


def test_refresh_reports_a_stopped_service():
    assert "ne répond pas" in stages.refresh("http://127.0.0.1:9/refresh", timeout=1)


def test_page_renders_escaped_and_in_menu(tmp_path):
    from tests.web.test_pages import make
    from tests.web.test_server import login, run
    p = tmp_path / "snapshot.json"
    snap = json.loads(json.dumps(SNAP))
    snap["donnees"]["contacts"][0]["nom"] = "<script>x</script>"
    p.write_text(json.dumps(snap), encoding="utf-8")
    app, _ = make()
    from web import data

    async def scenario(c):
        await login(c)
        orig = data.Views.stages

        def patched(self, statut=None):
            self.stages_path = p
            return orig(self, statut)
        data.Views.stages = patched
        try:
            page = await (await c.get("/stages")).text()
            frag = await (await c.get("/fragment/stages?statut=Message%20envoy%C3%A9")).text()
        finally:
            data.Views.stages = orig
        assert 'href="/stages"' in page and "Relances des 14 prochains jours" in page
        assert "<script>x</script>" not in page and "&lt;script&gt;" in page
        assert "data-stages-refresh" in page and "Page complète" in page
        assert "Bob" in frag and "Ana" not in frag.split("stg-table")[1]
    run(app, scenario)
