# Tableau de bord — plan

**Spec:** docs/superpowers/specs/2026-11-27-tableau-de-bord-design.md
Exécution en ligne (l'utilisateur a demandé de ne pas s'interrompre). Un commit par tâche, tests verts à chaque fois.

1. `web/shorten.py` (raccourcir un message Telegram, balises équilibrées) + branchement dans run.py
   (Telegram reçoit le court, le journal garde le long) ; `WEB_PUBLIC_URL`. Tests.
2. Lu / non lu : colonne `read` + `kind`/titre calculés (`web/feed.py`), `Database.mark_read`, `unread_count`;
   page `/a-voir` (+ redirection `/notifications`), POST `/a-voir/lu` ; pastille menu + barre du bas. Tests.
3. Accueil : alertes santé, carrousel À voir (non lus + notes 48 h), rappel à l'ordre (`coach/nudge.py`),
   bande semaine (charge), priorité 1 + repli, liens directs, compteurs cliquables. Tests.
4. Actus : `web/news.py` (RSS, cache, tâche de fond horaire dans run.py), section accueil. Tests.
5. Revue du soir : `coach/review.py` (carte de l'accueil après 21 h, callbacks `rvok`, `rvpick:`, `rvdone`),
   message court à 21 h (tâche de fond). Tests.
6. Agenda grille : vues jour / 3 jours / semaine sur une plage commune, réfs de déplacement, verrou des cours,
   charge par jour, sélecteur de date. Tests.
7. Déplacement : colonne `pinned`, `Database.set_block_times`, `CoachScheduler.make_room`, `store.move_item`,
   `resolve_conflicts` ignore les blocs épinglés, `POST /agenda/deplacer`. Tests.
8. JS/CSS : appui long + glisser + poignée de durée + annuler, toucher un trou → rendez-vous, glisser pour
   changer de période, tirer pour rafraîchir, bouton « + », transitions, sections repliables retenues, barre du bas.
   Vérification dans l'aperçu local (`.claude/web_preview.py`).
