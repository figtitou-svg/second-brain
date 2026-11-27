# Tableau de bord, fil « À voir », agenda glissable — conception

## Pourquoi
Les messages du bot sont de gros pavés que l'utilisateur ne lit pas ; sur le site, rien ne dit ce qui est
nouveau ou déjà lu. L'accueil empile des sections statiques, certaines choses ne se touchent pas alors qu'on
s'y attend, et l'agenda ne montre bien qu'un jour à la fois, sans possibilité de déplacer un créneau.

Objectif : un site qui montre d'abord ce qui demande l'attention, fluide sur téléphone, et un agenda où l'on
déplace un créneau en restant appuyé dessus.

## Décisions de l'utilisateur
- Toutes les idées du brainstorming sont acceptées, dans l'ordre : fil « À voir » + messages courts, accueil
  tableau de bord, agenda, fluidité et bouton « + ».
- Telegram : **tout continue d'arriver, mais en version courte** (≤ 3 lignes + lien vers le site).
- Glisser un créneau : **le créneau déplacé est fixé, le bot range les autres autour** (comme un rendez-vous manuel).
- Actus : « géopo ou tech » — à ma main.
- Revue du soir : **21 h, sur le site** (carte en haut de l'accueil + message court Telegram avec le lien).

## Approches envisagées
1. **Garder le site actuel (pages rendues par le serveur, fragments, petit JS sans dépendance) et l'enrichir** — retenue :
   rien ne casse, tests existants conservés, livrable par morceaux.
2. Réécrire le front avec un framework (React/Svelte) : plus « appli », mais des semaines de travail, un outillage de
   build en plus sur la VM, et tout le comportement actuel à refaire.
3. htmx en plus : apporterait peu face au mécanisme de fragments déjà en place.

## Ce qui est construit

### 1. Fil « À voir » et messages courts
- Le journal des messages (`notifications_log`) gagne une colonne `read`. La page « Notifications » devient
  **« À voir »** (`/a-voir`, l'ancienne adresse y renvoie) : une carte par message = icône du type, titre (première
  ligne, sans HTML), heure, point « non lu » ; le texte complet et les boutons s'ouvrent au toucher.
  Ouvrir une carte ou la glisser vers la droite la marque lue ; « Tout marquer lu » en haut.
- Type déduit du texte : alerte (⚠️ 🔴 🟠), rappel (⏰), rendez-vous (📅 🔀), info (📌 ℹ️ 📧), bilan (☀️ 📊 🗓 🌙), autre.
- Pastille du nombre de non lus dans le menu et la barre du bas.
- Telegram : chaque message part **raccourci** (titre + 2 lignes, ≤ 350 caractères, balises HTML toujours
  équilibrées, sinon texte brut), avec « Voir sur le site » (lien vers `/a-voir`) quand quelque chose a été coupé.
  Les boutons restent. Le journal garde le texte complet. Adresse du site : `WEB_PUBLIC_URL` (sinon
  `http://WEB_HOST:WEB_PORT`).

### 2. Accueil tableau de bord (de haut en bas)
1. **Bandeau d'alerte** seulement si un composant est en panne (santé) → page Système.
2. Carte « Maintenant » (existante).
3. **Revue du soir** à partir de 21 h tant qu'elle n'est pas faite : blocs du jour passés sans réponse
   (✅ / ⏭), puis « Priorité de demain » (3 propositions, ⭐ = la mettre en tête), « Terminé ».
   Le bot envoie à 21 h un message court avec le lien (une fois par jour).
4. **À voir** : cartes qui défilent horizontalement (messages non lus + notes des dernières 48 h), lien vers le fil.
5. **Rappel à l'ordre** : une phrase du coach choisie selon la situation (projet à relancer, tâche repoussée
   plusieurs fois ou en retard, série en danger le soir, plus de blocs repoussés que tenus), avec deux boutons.
6. **Priorité n°1** visible, les suivantes repliées.
7. **Semaine** : 7 jours à partir d'aujourd'hui, jauge de charge par jour ; toucher = l'agenda ce jour-là.
8. Projets (les cercles ouvrent la page du projet), score.
9. **Actus** : 3 titres « Tech » (Numerama) et 3 « Monde » (Le Monde International), flux RSS publics relus
   toutes les heures par une tâche de fond (`NEWS_FEEDS` pour changer) ; jamais de lecture réseau pendant l'affichage.
10. Compteurs cliquables (tâches, en retard, suggestions).
- Les sections (sauf Maintenant/alerte) se replient ; le choix est retenu sur l'appareil.

### 3. Agenda
- Vues **Jour / 3 jours / Semaine**, toutes en grille horaire (colonnes alignées sur une même plage d'heures).
  3 jours par défaut ; un écran large passe en Semaine si aucune vue n'est demandée. Glisser horizontalement
  change de période. Saut à une date avec un sélecteur de date. Jauge de charge sous chaque jour.
- **Rester appuyé (~0,35 s) puis glisser** un créneau : il suit le doigt, se cale par quarts d'heure, change de
  jour en passant sur une autre colonne ; relâcher l'enregistre. Poignée en bas d'un créneau = changer la durée.
  Bandeau « Déplacé · Annuler ».
- Déplaçables : tâches planifiées, heures de job (Franck), rendez-vous ajoutés par le bot. Cours et événements
  des agendas importés (dont rugby) : **🔒 verrouillés** (masquables seulement).
- Côté serveur, `POST /agenda/deplacer` (`ref` = `b:<bloc>` ou `e:<rendez-vous>`, `start`, `end` facultatif,
  heure locale). Un bloc déplacé est **épinglé** (colonne `pinned`) : le bot ne le bouge plus de lui-même. Les
  autres blocs non épinglés qui le chevauchent sont replacés ailleurs (même mécanique que pour un rendez-vous
  manuel). Un rendez-vous déplacé suit Google Agenda puis `resolve_conflicts`. Bloc de job déplacé sur un jour
  qui dépasse 3 h : accepté, avec un avertissement.
- Toucher un trou de la grille : petite fiche « Ajouter un rendez-vous ici » (titre) → `/rdv titre date heure`.

### 4. Fluidité et bouton « + »
- Transitions animées entre pages (View Transitions CSS, sans effet si le navigateur ne les gère pas).
- Tirer vers le bas en haut de page = rafraîchir les sections.
- Bouton « + » flottant : une phrase, puis Note / Tâche / Rendez-vous (→ `/note`, `/task`, `/rdv`), et un lien
  vers la Discussion. Barre du bas : Accueil, Agenda, Tâches, À voir (pastille).

## Non-objectifs
- Pas de réécriture du front, pas de framework, pas d'appli native.
- Ne pas déplacer les cours INSA ni écrire dans les agendas importés.
- Pas de nouvelle source qui envoie des données personnelles à l'extérieur (les flux RSS sont seulement lus).

## Contraintes
- Python/aiohttp/Jinja actuels, JS sans dépendance, CSP `script-src 'self'` (aucun script en ligne).
- Ne jamais lancer `run.py` en local ; déployer seulement sur demande explicite.
- Notion reste en lecture seule.
- Tests : `python -m pytest tests -q -p no:cacheprovider` doivent rester verts ; nouveaux tests pour le
  raccourcissement, le lu/non lu, le déplacement (bloc, rendez-vous, épinglage, rangement autour), les actus,
  le rappel à l'ordre, la revue du soir et la grille multi-jours.

## Laissé au constructeur
- Seuils exacts (durée d'appui, nombre de lignes), libellés, couleurs, mise en page fine.
