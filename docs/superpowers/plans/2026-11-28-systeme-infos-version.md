# Système, Infos et mise à jour fiable du site — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers-extended-cc:subagent-driven-development (recommended) or superpowers-extended-cc:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Que le site se mette vraiment à jour après chaque déploiement (l'accueil sur ordinateur restait à l'ancienne apparence), refaire la page Système pour qu'elle dise ce qui s'est passé et permette d'agir, et revoir l'onglet Infos pour qu'il soit rangé par urgence.

**Architecture:** Serveur aiohttp + gabarits Jinja + JS sans dépendance (existant). Un nouveau module `runlog.py` garde dans `data/runs.sqlite` l'historique des passages des tâches de fond (enregistré par `health.guard`). `web/system.py` assemble une vue de la page Système à partir de ce journal, de l'état de santé, des erreurs et du planificateur. Les infos gagnent un état « rangée » (colonne `archived`).

**Tech Stack:** Python 3.14, aiohttp, Jinja2, SQLite, APScheduler (BackgroundScheduler), JS natif, CSS (`web/static/jarvis.css`).

**Spec:** aucun document séparé ; la demande de l'utilisateur (28/11) et les décisions ci-dessous font foi.

## Global Constraints

- Textes de l'interface en français simple, sans emoji dans l'interface web : icônes via `{% from "_icons.html" import ic %}` puis `{{ ic("nom") }}` (ajouter les symboles manquants dans `web/templates/_icons.html`).
- Couleurs du thème Jarvis et leur sens (voir l'en-tête de `web/static/jarvis.css`) : holo `#5BDCFF` = information ; ambre `#FFB547` = action attendue ; signal `#FF5468` = panne / retard. Nouveau CSS dans `web/static/jarvis.css`.
- CSP `script-src 'self'` : aucun script en ligne, aucun attribut `on*=` ; styles en ligne limités à `--c: #RRGGBB` et aux pourcentages de position déjà utilisés (les tests le vérifient).
- Tout texte venant d'une erreur, d'un mail ou du journal est échappé (autoescape Jinja) et tronqué.
- Une panne du journal des passages ne doit jamais empêcher une tâche de fond de tourner.
- Tests : `python -m pytest tests -q -p no:cacheprovider` doit rester vert (899 passent aujourd'hui). Fichiers source parfois en CRLF : conserver les fins de ligne.
- Ne jamais lancer `run.py` en local ; aperçu visuel avec `.claude/web_preview.py` (configuration « web-apercu »). Déployer seulement quand l'utilisateur le demande.

**User decisions (already made):**
- « c'est bon sur TEL mais l'affichage de l'accueil n'a pas changé » → sur téléphone, ne rien changer ; sur ordinateur, l'apparence doit suivre le déploiement.
- « je veux que tu revoies l'onglet Infos » → le contenu de la refonte est laissé au constructeur (décisions ci-dessous).
- « la page Système ne sert pas à grand-chose, je n'ai pas vraiment de détail sur ce qu'il s'est passé, c'est à revoir entièrement ».

**Décisions du constructeur (relisibles par l'utilisateur) :**
- Cause probable de l'accueil inchangé sur ordinateur : un onglet resté ouvert ne recharge que le contenu (fragment) toutes les 60 s, jamais la feuille de style. Correctif : fichiers statiques versionnés (`?v=`) et rechargement automatique de la page quand le serveur annonce une nouvelle version.
- Système : en tête, un verdict en une phrase ; une ligne par service avec l'historique des 24 derniers passages, le dernier résultat, la prochaine exécution, la raison en clair, le détail technique dépliable et un bouton « Relancer maintenant » ; une chronologie des incidents des 7 derniers jours (début, fin, durée, raison) ; les erreurs récentes avec leur trace ; la machine et les quotas en bref.
- Infos : rangées par urgence (« À venir » avec compte à rebours, « Nouvelles », « Plus tôt », « Passées » repliées), filtre par catégorie en pastilles, détail dépliable, actions « C'est noté » (range l'info sans rien apprendre, annulable), « Pas utile » (existant), « Voir le mail ».

## Review Focus

1. Le dossier `data/` illisible ou la base `runs.sqlite` verrouillée : la tâche de fond tourne quand même et la santé est mise à jour → test `test_guard_survives_broken_runlog` (Task 2).
2. Un service qui n'a encore aucun passage (bot qui vient de démarrer) : ligne « en attente », historique vide, aucune erreur → test `test_service_without_runs_is_waiting` (Task 3).
3. Une trace d'erreur très longue contenant `<script>` : affichée échappée et tronquée → test `test_system_page_escapes_and_truncates_traces` (Task 5).
4. « Relancer » avec un nom de service inconnu ou forgé : refusé, le planificateur n'est pas appelé → test `test_run_now_refuses_unknown_component` (Task 4).
5. Une info datée d'hier mais reçue aujourd'hui, et une info rangée : la première va dans « Passées », la seconde n'apparaît plus et ne compte plus dans la pastille du menu → test `test_infos_grouping_and_archived_hidden` (Task 6).

---

### Task 1: Version des fichiers et rechargement automatique

**Goal:** Après un déploiement, toute page ouverte (ordinateur compris) charge la nouvelle apparence sans geste de l'utilisateur.

**Files:**
- Modify: `web/server.py` (fonction `asset_version`, `env.globals["v"]`, en-tête `X-App-Version` dans `security_headers`)
- Modify: `web/templates/base.html` (meta `app-version`, `?v={{ v }}` sur les 4 feuilles de style et les 2 scripts)
- Modify: `web/static/app.js` (`refreshOnce` : rechargement si version différente)
- Modify: tests qui listent les balises `<script>` exactes (`tests/web/test_pages.py`, `tests/web/test_pages_step3.py`)
- Test: `tests/web/test_version.py`

**Acceptance Criteria:**
- [ ] Chaque page contient `<meta name="app-version" content="…">` et chaque `href`/`src` vers `/static/*.css|js` se termine par `?v=<la même version>`.
- [ ] Toute réponse hors `/static/` porte l'en-tête `X-App-Version` égal à cette version.
- [ ] `asset_version` change quand le contenu d'un fichier de `web/static/` change, et pas autrement.
- [ ] `app.js` recharge la page (`location.reload()`) quand un rafraîchissement de section reçoit une version différente de la meta.

**Verify:** `python -m pytest tests/web/test_version.py tests/web/test_pages.py tests/web/test_pages_step3.py -q -p no:cacheprovider` → tous passent

**Steps:**

- [ ] **Step 1: Tests** — `test_asset_version_follows_file_content(tmp_path)` : deux fichiers, version A ; contenu modifié → version B ≠ A ; même contenu réécrit → B inchangée ; longueur 10, hexadécimale. `test_pages_carry_version_and_header` : sur `/` et `/fragment/home`, la meta est présente sur la page, `re.findall(r'/static/[\w./-]+\.(?:css|js)(\?v=\w+)?"', page)` ne contient que des `?v=<version>`, et `r.headers["X-App-Version"] == version` pour les deux réponses ; `/static/app.css` n'a pas l'en-tête.
- [ ] **Step 2:** Lancer les tests → échec (fonction absente).
- [ ] **Step 3: Implémenter** `asset_version(static_dir: Path = HERE / "static") -> str` : sha1 sur (chemin relatif POSIX + octets) de tous les fichiers triés, 10 premiers caractères hexadécimaux ; calculée une fois dans `create_app`. Dans `app.js`, lire `document.querySelector('meta[name="app-version"]')?.content` une fois ; dans `refreshOnce`, après une réponse OK, si l'en-tête existe et diffère → `location.reload()` puis `return`.
- [ ] **Step 4:** Mettre à jour les assertions des tests existants sur les balises `<script>` (elles portent maintenant `?v=`). Lancer toute la suite → vert.
- [ ] **Step 5: Commit** `Site : fichiers versionnés et rechargement automatique après un déploiement`

---

### Task 2: Journal des passages des tâches de fond

**Goal:** Chaque passage d'une tâche de fond (Gmail, mail INSA, agenda…) est gardé 7 jours avec sa durée, son résultat ou son erreur détaillée.

**Files:**
- Create: `runlog.py`
- Modify: `health.py` (`guard(health, component, fn, runlog=None)`)
- Modify: `run.py` (créer `RunLog()` au démarrage ; `add()` passe `runlog=runlog` à `health.guard`)
- Test: `tests/test_runlog.py`

**Interfaces:**
```python
@dataclass(frozen=True)
class Run:
    component: str; started: datetime; seconds: float; ok: bool
    result: str = ""      # résumé du retour : int -> "3", str -> 80 premiers caractères, sinon ""
    error: str = ""       # raison en clair (health.describe(exc)[1])
    trace: str = ""       # traceback.format_exc(), 4 000 derniers caractères

@dataclass(frozen=True)
class Incident:
    component: str; start: datetime; end: datetime | None; fails: int; reason: str   # end None = en cours

class RunLog:
    def __init__(self, path: Path = Path("data") / "runs.sqlite", keep_days: int = 7) -> None
    def record(self, run: Run) -> None                 # n'élève jamais ; purge > keep_days au plus une fois par heure
    def recent(self, component: str | None = None, limit: int = 50) -> list[Run]   # le plus récent d'abord
    def last(self) -> dict[str, Run]                   # dernier passage par service

def incidents(runs: list[Run]) -> list[Incident]      # échecs consécutifs d'un même service = un incident
```

**Acceptance Criteria:**
- [ ] `guard` enregistre un `Run(ok=True, result="3")` quand la tâche renvoie 3, et un `Run(ok=False, error=…, trace=…)` contenant le nom de l'exception quand elle lève.
- [ ] Une `RunLog` dont `record` lève n'empêche ni la tâche ni `health.ok/fail`.
- [ ] `incidents` regroupe 3 échecs consécutifs suivis d'un succès en un incident (`fails=3`, `end` = heure du succès) et laisse `end=None` pour une panne en cours.
- [ ] Les passages de plus de `keep_days` jours sont purgés.

**Verify:** `python -m pytest tests/test_runlog.py -q -p no:cacheprovider` → tous passent

**Steps:**

- [ ] **Step 1: Tests** — `test_guard_records_success_and_failure(tmp_path)`, `test_guard_survives_broken_runlog` (une RunLog factice dont `record` lève `OSError` ; la tâche est appelée et `health.ok` est atteint), `test_incidents_group_consecutive_failures` (horodatages fixes : échec 15:00, 15:15, 15:30, succès 15:45 → un incident 15:00–15:45, fails 3 ; puis échec 16:00 seul → incident en cours), `test_old_runs_are_purged(tmp_path)` (un passage daté de 8 jours disparaît au `record` suivant).
- [ ] **Step 2:** Lancer → échec (module absent).
- [ ] **Step 3: Implémenter** `runlog.py` (une table `runs(component, started UTC ISO, seconds, ok, result, error, trace)`, verrou `threading.Lock`, `check_same_thread=False`), puis `guard` : mesure avec `time.monotonic()`, enregistre dans `try/except Exception` séparé de l'appel à la tâche.
- [ ] **Step 4:** Brancher dans `run.py` (`runlog = RunLog()` avant les `add(...)`). Lancer toute la suite → vert.
- [ ] **Step 5: Commit** `Journal des passages des tâches de fond (7 jours, erreurs détaillées)`

---

### Task 3: Données de la page Système

**Goal:** Une fonction assemble tout ce que la page Système affiche, sans accès réseau.

**Files:**
- Modify: `web/system.py` (`ErrorEntry.trace`, capture de la trace dans `ErrorLog.emit`, `ServiceRow`, `SystemView`, `system_view`)
- Test: `tests/web/test_system_view.py`

**Interfaces:**
```python
@dataclass(frozen=True)
class ServiceRow:
    key: str; label: str
    state: str                      # "ko" | "ok" | "idle" (aucun passage encore)
    reason: str                     # raison en clair de la panne, "" si ok
    since: datetime | None          # début de la panne en cours
    fails: int
    last_run: Run | None; last_ok: datetime | None; next_run: datetime | None
    history: list[bool]             # 24 derniers passages, du plus ancien au plus récent
    trace: str                      # trace du dernier échec, "" sinon
    can_run: bool                   # le planificateur connaît ce service (bouton « Relancer »)

@dataclass(frozen=True)
class SystemView:
    headline: str                   # « Tout fonctionne. » | « 1 service en panne : Mail INSA. » | « 2 services en panne : … »
    services: list[ServiceRow]      # en panne d'abord, puis par libellé
    incidents: list[Incident]       # 7 derniers jours, le plus récent d'abord, 20 au plus
    errors: list[ErrorEntry]        # 20 au plus
    machine: Machine
    quota: str

def system_view(components: list, runlog: RunLog | None, next_runs: dict[str, datetime | None],
                errors: ErrorLog, machine: Machine, quota: str, now: datetime) -> SystemView
```

**Acceptance Criteria:**
- [ ] Un service en panne apparaît en premier avec `state="ko"`, sa raison, `since` = début de l'incident en cours et la trace du dernier échec.
- [ ] Un service sans aucun passage a `state="idle"`, `history=[]`, et ne lève pas.
- [ ] `history` a au plus 24 éléments, dans l'ordre chronologique.
- [ ] `ErrorLog` garde la trace d'un `log.exception(...)` (dernière ligne de la trace présente dans `entries()[0].trace`).
- [ ] `headline` suit exactement les trois formes ci-dessus.

**Verify:** `python -m pytest tests/web/test_system_view.py -q -p no:cacheprovider` → tous passent

**Steps:**
- [ ] **Step 1: Tests** — `test_failing_service_comes_first_with_details`, `test_service_without_runs_is_waiting`, `test_history_is_last_24_in_order`, `test_errorlog_keeps_traceback`, `test_headline_forms`.
- [ ] **Step 2:** Lancer → échec.
- [ ] **Step 3: Implémenter** dans `web/system.py` ; la trace d'`ErrorLog` vient de `record.exc_text` ou de `logging.Formatter().formatException(record.exc_info)`, 3 000 derniers caractères.
- [ ] **Step 4:** Lancer toute la suite → vert.
- [ ] **Step 5: Commit** `Page Système : données (services, historique, incidents, traces)`

---

### Task 4: « Relancer maintenant »

**Goal:** Depuis la page Système, relancer tout de suite une tâche de fond (par exemple le mail INSA).

**Files:**
- Modify: `web/server.py` (`Deps.runlog`, `Deps.next_runs`, `Deps.run_now`, route `POST /systeme/relancer`)
- Modify: `run.py` (`web_deps(...)` reçoit `runlog`, `next_runs=lambda: {j.id: j.next_run_time for j in bg.get_jobs()}`, `run_now=lambda c: bg.modify_job(c, next_run_time=datetime.now(sched.tz))`)
- Test: `tests/web/test_system_page.py`

**Acceptance Criteria:**
- [ ] `POST /systeme/relancer` avec `component` connu de `next_runs()` appelle `run_now(component)` une fois et répond (fragment `_exchange.html`) « Relancé : <libellé>. Le résultat s'affiche ici dans quelques secondes. ».
- [ ] Un nom inconnu, vide ou forgé répond « Ce service ne peut pas être relancé. » sans appeler `run_now`.
- [ ] Sans jeton CSRF : 403 (protection existante).

**Verify:** `python -m pytest tests/web/test_system_page.py -q -p no:cacheprovider` → tous passent

**Steps:**
- [ ] **Step 1: Tests** — `test_run_now_calls_scheduler_once`, `test_run_now_refuses_unknown_component`, `test_run_now_needs_csrf`.
- [ ] **Step 2:** Lancer → échec.
- [ ] **Step 3: Implémenter** la route ; les nouveaux champs de `Deps` ont `None` par défaut (les applis de test existantes restent valides).
- [ ] **Step 4:** Brancher dans `run.py`. Lancer toute la suite → vert.
- [ ] **Step 5: Commit** `Page Système : relancer une tâche de fond`

---

### Task 5: Gabarit de la page Système

**Goal:** La page Système dit en un coup d'œil si tout va bien, et sinon ce qui s'est passé, depuis quand, pourquoi, et quoi faire.

**Files:**
- Modify: `web/templates/system.html` (réécriture ; section `id="systeme" data-refresh="/fragment/systeme"`)
- Create: `web/templates/_systeme_body.html`
- Modify: `web/server.py` (`system_page` utilise `system_view` ; route `GET /fragment/systeme`)
- Modify: `web/static/jarvis.css`
- Test: `tests/web/test_system_page.py`

**Acceptance Criteria:**
- [ ] En tête : le verdict (`headline`), depuis quand le bot tourne, mémoire / disque / charge sur une ligne.
- [ ] Une ligne par service : voyant (couleur selon l'état), libellé, dernier passage (heure + résultat), prochaine exécution, barre des 24 derniers passages (une case verte ou rouge par passage, avec l'heure en `title`), bouton « Relancer maintenant » (`data-run="<clé>"`) si `can_run`.
- [ ] Service en panne : raison en clair, « depuis HHhMM (N échecs) », et un `<details>` « Détail technique » avec la trace dans un `<pre>`.
- [ ] « Ce qui s'est passé » : chronologie des incidents (date, début–fin ou « en cours », durée, service, raison) ; « Rien à signaler ces 7 derniers jours. » si vide.
- [ ] Erreurs récentes : message, nombre, première et dernière fois, trace dépliable.
- [ ] Quotas IA du jour conservés (filtre `tg` existant).
- [ ] `dash.js` : clic sur `[data-run]` → `SB.post("/systeme/relancer", {component})`, affiche la réponse, rafraîchit la section après 8 s.
- [ ] Aucun emoji dans la page ; textes échappés ; une trace de 10 000 caractères est tronquée.

**Verify:** `python -m pytest tests/web/test_system_page.py tests/web/test_pages.py -q -p no:cacheprovider` → tous passent, puis aperçu à 1440 × 860 et 375 × 812 sans débordement horizontal

**Steps:**
- [ ] **Step 1: Tests** — `test_system_page_shows_failure_story` (une RunLog avec 3 échecs `TimeoutError` puis un succès, plus un échec en cours sur un autre service : la page contient le verdict, « en cours », la durée, « Détail technique », `data-run=`), `test_system_page_escapes_and_truncates_traces` (trace contenant `<script>` → `&lt;script&gt;` présent, pas de `<script>` brut dans `<main>`, trace ≤ 4 000 caractères affichés), `test_system_fragment_refreshes`.
- [ ] **Step 2:** Lancer → échec.
- [ ] **Step 3: Implémenter** gabarits, route et CSS (voyants : holo = ok, signal = ko, brume = en attente ; cases d'historique 8 × 14 px).
- [ ] **Step 4:** Lancer toute la suite → vert ; vérifier dans l'aperçu (ajouter dans `.claude/web_preview.py` une RunLog en mémoire avec un incident).
- [ ] **Step 5: Commit** `Page Système refaite : verdict, services, ce qui s'est passé, traces, relance`

---

### Task 6: Infos — données (urgence, filtre, ranger)

**Goal:** L'onglet Infos range les infos par urgence, filtre par catégorie et permet de ranger une info lue.

**Files:**
- Modify: `coach/db.py` (colonne `archived INTEGER NOT NULL DEFAULT 0` par migration ; `archive_info(id, on=True) -> Info | None` ; `list_infos` et `unseen_infos` ignorent les infos rangées)
- Modify: `coach/infos.py` (`plain_label(cat) -> str` : libellé sans emoji ; `ICONS: dict[str, str]` vers les noms d'icônes)
- Modify: `coach/store.py` (`archive_info(info_id) -> str`, `unarchive_info(info_id) -> str`)
- Modify: `bot/ports.py`, `bot/fakes.py`, `bot/handlers.py` (rappels `inok:<id>` → ranger avec bouton « Annuler » `inunok:<id>`)
- Modify: `web/data.py` (`Views.infos(n, cat=None)`), `web/server.py` (paramètre `cat` de la requête)
- Test: `tests/web/test_infos_v2.py`, `tests/coach/test_info_archive.py`

**Interfaces:** `Views.infos(n, cat)` renvoie `{"groups": [{"key", "label", "items", "open"}], "chips": [(cat, label, count)], "cat", "n", "more", "next", "total"}` ; groupes dans cet ordre et omis s'ils sont vides : `avenir` « À venir » (datées d'aujourd'hui ou plus tard, par date croissante), `nouvelles` « Nouvelles » (non vues, sans date à venir), `recentes` « Plus tôt », `passees` « Passées » (date dépassée, `open=False`) ; chaque élément ajoute `days_left: int | None`, `cat_label`, `icon`.

**Acceptance Criteria:**
- [ ] `inok:<id>` range l'info (elle disparaît de l'onglet et de la pastille) sans compter comme « pas utile » ; `inunok:<id>` la remet.
- [ ] `?cat=stages` ne montre que cette catégorie ; une valeur inconnue montre tout.
- [ ] Les pastilles de filtre donnent le nombre d'infos visibles par catégorie.

**Verify:** `python -m pytest tests/web/test_infos_v2.py tests/coach/test_info_archive.py tests/web/test_infos.py -q -p no:cacheprovider` → tous passent

**Steps:**
- [ ] **Step 1: Tests** — `test_infos_grouping_and_archived_hidden`, `test_category_filter_and_chips`, `test_archive_and_undo_callbacks` (via `BotService.on_callback` et `FakeCoach`), `test_archive_does_not_teach_dismissal` (`dismissed_count` inchangé).
- [ ] **Step 2:** Lancer → échec.
- [ ] **Step 3: Implémenter** dans les fichiers listés.
- [ ] **Step 4:** Adapter `tests/web/test_infos.py` si la forme du dictionnaire change. Lancer toute la suite → vert.
- [ ] **Step 5: Commit** `Infos : rangées par urgence, filtre par catégorie, « C'est noté » pour ranger`

---

### Task 7: Infos — gabarit et apparence

**Goal:** L'onglet Infos se lit vite : ce qui arrive bientôt en haut, une ligne par info, le détail au toucher.

**Files:**
- Modify: `web/templates/_infos_body.html`, `web/templates/infos.html`
- Modify: `web/static/jarvis.css`
- Test: `tests/web/test_infos_v2.py`

**Acceptance Criteria:**
- [ ] Pastilles de filtre en haut (`Tout` + une par catégorie présente, lien `/infos?cat=…`, la pastille active a `aria-current="true"`).
- [ ] Groupes dans l'ordre de la Task 6 ; « Passées » replié.
- [ ] Une info = une ligne : badge de date (« Aujourd'hui », « Demain », « J-3 », ou la date courte si passée ; badge ambre pour J-0 et J-1), icône de catégorie, titre, point « nouvelle » ; le détail et les actions dans un `<details>`.
- [ ] Actions : « C'est noté » (`data-cb="inok:<id>"`), « Pas utile » (`data-cb="inon:<id>"`), « Voir le mail » (lien, si la source est connue).
- [ ] « Afficher plus » conservé ; état vide : « Aucune info pour l'instant. Les mails qui annoncent un changement sans rien demander arrivent ici. »
- [ ] Aucun emoji dans l'onglet.

**Verify:** `python -m pytest tests/web -q -p no:cacheprovider` → tous passent, puis aperçu à 1440 × 860 et 375 × 812

**Steps:**
- [ ] **Step 1: Tests** — `test_infos_page_rows_badges_and_actions` (une info J-1 a le badge « Demain » et la classe ambre, une info passée est dans un `<details>` fermé, chaque info a `inok:` et `inon:` une seule fois, pas d'emoji : `not re.search(r"[\U0001F300-\U0001FAFF]", body)`).
- [ ] **Step 2:** Lancer → échec.
- [ ] **Step 3: Implémenter** gabarit et CSS.
- [ ] **Step 4:** Lancer toute la suite → vert ; vérifier dans l'aperçu.
- [ ] **Step 5: Commit** `Onglet Infos refait : par urgence, une ligne par info, détail au toucher`
