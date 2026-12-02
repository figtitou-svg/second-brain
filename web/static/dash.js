// web/static/dash.js — agenda au doigt (rester appuyé puis glisser, poignée de durée, Annuler), toucher un trou
// pour ajouter un rendez-vous, glisser pour changer de période, bouton « + », tirer pour rafraîchir.
// S'appuie sur window.SB (app.js) : post, show, refresh. Aucune dépendance.
(() => {
  const SB = window.SB;
  if (!SB) return;
  const SNAP = 15, HOLD = 350, SLOP = 8;
  const pad = (n) => String(n).padStart(2, "0");
  const hm = (m) => `${pad(Math.floor(m / 60))}:${pad(m % 60)}`;
  const hmFr = (m) => `${pad(Math.floor(m / 60))}h${pad(m % 60)}`;

  // minutes depuis minuit de l'heure locale écrite dans une date ISO (« 2026-11-27T08:00:00+01:00 » -> 480)
  function isoMinutes(iso) {
    const m = /T(\d{2}):(\d{2})/.exec(iso || "");
    return m ? parseInt(m[1], 10) * 60 + parseInt(m[2], 10) : 0;
  }
  function colSpan(col) {
    const ws = isoMinutes(col.dataset.ws);
    let we = isoMinutes(col.dataset.we);
    if (we <= ws) we += 24 * 60;                  // plage qui finit à minuit
    return {ws, we, len: we - ws};
  }
  const at = (day, minutes) => `${day}T${hm(minutes)}`;

  function toastWithUndo(html, undo) {
    SB.show(html);
    const t = document.getElementById("toast");
    if (!t || !undo) return;
    const b = document.createElement("button");
    b.type = "button"; b.textContent = "↩ Annuler"; b.className = "undo-move";
    b.addEventListener("click", async () => {
      b.disabled = true;
      const r = await SB.post("/agenda/deplacer", undo);
      if (r !== null) { SB.show(r); SB.refresh(true); }
    });
    t.append(b);
    SB.holdToast?.(12000);                            // le temps de changer d'avis
  }

  // --- glisser un créneau ------------------------------------------------------------------------------------
  let drag = null, swallowClick = 0;

  function begin(slot, x, y, resize, touch) {
    const col = slot.closest(".gcol");
    if (!col) return;
    const start = isoMinutes(slot.dataset.start), end = isoMinutes(slot.dataset.end);
    const span = colSpan(col);
    const r = col.getBoundingClientRect();
    const grabAt = span.ws + ((y - r.top) / r.height) * span.len;
    drag = {slot, col, home: col, x, y, touch, resize, lifted: false, timer: 0,
            start, end: end > start ? end : end + 24 * 60, grab: grabAt - start,
            style: slot.getAttribute("style"), next: null, tag: null};
    if (touch) drag.timer = setTimeout(lift, HOLD);
  }

  function lift() {
    if (!drag || drag.lifted) return;
    drag.lifted = true;
    document.body.classList.add("dragging");
    drag.slot.classList.add("lifted");
    drag.slot.style.setProperty("--lane", "0");
    drag.slot.style.setProperty("--lanes", "1");
    drag.tag = document.createElement("div");
    drag.tag.className = "dragtag";
    document.body.append(drag.tag);
    try { navigator.vibrate?.(12); } catch (e) { /* pas de vibration */ }
    move(drag.x, drag.y);
  }

  function move(x, y) {
    const d = drag;
    if (!d) return;
    if (!d.lifted) {
      const far = Math.abs(x - d.x) > SLOP || Math.abs(y - d.y) > SLOP;
      if (d.touch) { if (far) cancel(); return; }       // le doigt bouge avant l'appui long : c'est un défilement
      if (!far) return;
      lift();                                          // souris : on glisse tout de suite
    }
    d.x = x; d.y = y;
    let col = d.col;
    if (!d.resize) {
      const under = document.elementFromPoint(x, y)?.closest?.(".gcol");
      if (under && under !== d.col && under.closest("[data-grid]") === d.home.closest("[data-grid]")) {
        d.col.classList.remove("droptarget");
        d.col = col = under;
        col.append(d.slot);
      }
      col.classList.add("droptarget");
    }
    const span = colSpan(col), r = col.getBoundingClientRect();
    const pointer = span.ws + ((y - r.top) / r.height) * span.len;
    let s = d.start, e = d.end;
    if (d.resize) {
      e = Math.round(pointer / SNAP) * SNAP;
      e = Math.max(s + SNAP, Math.min(e, span.we));
    } else {
      const dur = d.end - d.start;
      s = Math.round((pointer - d.grab) / SNAP) * SNAP;
      s = Math.max(span.ws, Math.min(s, span.we - dur));
      e = s + dur;
    }
    d.next = {s, e};
    d.slot.style.top = `${((s - span.ws) * 100 / span.len).toFixed(2)}%`;
    d.slot.style.height = `${((e - s) * 100 / span.len).toFixed(2)}%`;
    d.tag.textContent = `${hmFr(s)} – ${hmFr(e)}`;
    d.tag.style.left = `${x}px`; d.tag.style.top = `${y}px`;
    autoScroll(y);
  }

  function autoScroll(y) {
    const edge = 70, h = window.innerHeight;
    if (y < edge) window.scrollBy(0, -12);
    else if (y > h - edge - 60) window.scrollBy(0, 12);
  }

  function cleanup() {
    const d = drag;
    drag = null;
    if (!d) return;
    clearTimeout(d.timer);
    document.body.classList.remove("dragging");
    d.slot.classList.remove("lifted");
    d.col.classList.remove("droptarget");
    d.tag?.remove();
    return d;
  }

  function cancel() {
    const d = cleanup();
    if (!d || !d.lifted) return;
    d.home.append(d.slot);
    if (d.style !== null) d.slot.setAttribute("style", d.style);
  }

  async function drop() {
    const d = cleanup();
    if (!d || !d.lifted) return;
    swallowClick = Date.now() + 500;                  // le relâcher n'ouvre pas la fiche du créneau
    const n = d.next;
    const sameDay = d.col === d.home;
    if (!n || (sameDay && n.s === d.start && n.e === d.end)) { cancel_(d); return; }
    const day = d.col.dataset.day, oldDay = d.home.dataset.day;
    const fields = {ref: d.slot.dataset.move, start: at(day, n.s)};
    if (d.resize) fields.end = at(day, n.e);
    d.slot.setAttribute("aria-busy", "true");
    const html = await SB.post("/agenda/deplacer", fields);
    d.slot.removeAttribute("aria-busy");
    if (html === null) { cancel_(d); return; }
    toastWithUndo(html, {ref: fields.ref, start: at(oldDay, d.start), end: at(oldDay, d.end)});
    SB.refresh(true);
  }
  function cancel_(d) {
    d.home.append(d.slot);
    if (d.style !== null) d.slot.setAttribute("style", d.style);
  }

  // souris et stylet : événements pointeur ; doigt : événements tactiles (seuls à pouvoir bloquer le défilement)
  document.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "touch" || ev.button !== 0) return;
    const slot = ev.target.closest?.(".gcol .slot[data-move]");
    if (!slot || drag) return;
    begin(slot, ev.clientX, ev.clientY, !!ev.target.closest(".grip"), false);
  });
  document.addEventListener("pointermove", (ev) => { if (drag && !drag.touch) move(ev.clientX, ev.clientY); });
  document.addEventListener("pointerup", () => { if (drag && !drag.touch) drop(); });
  document.addEventListener("touchstart", (ev) => {
    if (ev.touches.length !== 1 || drag) return;
    const slot = ev.target.closest?.(".gcol .slot[data-move]");
    if (!slot) return;
    const t = ev.touches[0];
    begin(slot, t.clientX, t.clientY, !!ev.target.closest(".grip"), true);
  }, {passive: true});
  document.addEventListener("touchmove", (ev) => {
    if (!drag || !drag.touch) return;
    const t = ev.touches[0];
    if (drag.lifted) ev.preventDefault();             // créneau soulevé : la page ne défile plus
    move(t.clientX, t.clientY);
  }, {passive: false});
  document.addEventListener("touchend", () => { if (drag?.touch) { if (drag.lifted) drop(); else cleanup(); } });
  document.addEventListener("touchcancel", () => { if (drag?.touch) cancel(); });
  document.addEventListener("contextmenu", (ev) => { if (ev.target.closest?.(".gcol .slot")) ev.preventDefault(); });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && drag) cancel(); });
  document.addEventListener("click", (ev) => {
    if (Date.now() < swallowClick) { ev.preventDefault(); ev.stopPropagation(); swallowClick = 0; }
  }, true);

  // --- toucher un trou de la grille : ajouter un rendez-vous ----------------------------------------------------
  let addDlg = null;
  function openAdd(day, minutes) {
    if (!addDlg) {
      addDlg = document.createElement("dialog");
      addDlg.className = "sheet quick";
      addDlg.setAttribute("aria-labelledby", "add-h");
      addDlg.innerHTML = '<span class="sheet-bar"></span><h2 id="add-h"></h2>'
        + '<label class="sr-only" for="add-what">Quoi ?</label>'
        + '<textarea id="add-what" rows="2" placeholder="Quoi ? (ex. Dentiste à Villeurbanne)"></textarea>'
        + '<button type="button" class="go">Ajouter le rendez-vous</button>'
        + '<button type="button" class="sheet-close">Fermer</button>';
      document.body.append(addDlg);
      addDlg.addEventListener("click", async (ev) => {
        if (ev.target === addDlg || ev.target.closest(".sheet-close")) { addDlg.close(); return; }
        const go = ev.target.closest(".go");
        if (!go) return;
        const what = addDlg.querySelector("textarea").value.trim();
        if (!what) { addDlg.querySelector("textarea").focus(); return; }
        go.disabled = true;
        const [y, m, d] = addDlg.dataset.day.split("-");
        const html = await SB.post("/say", {text: `/rdv ${what} le ${d}/${m}/${y} à ${addDlg.dataset.time}`});
        go.disabled = false;
        if (html === null) return;
        addDlg.close();
        SB.show(html);
        SB.refresh(true);
      });
    }
    const [y, mo, d] = day.split("-");
    addDlg.dataset.day = day;
    addDlg.dataset.time = hmFr(minutes);
    addDlg.querySelector("h2").textContent = `Nouveau rendez-vous · ${d}/${mo} à ${hmFr(minutes)}`;
    addDlg.querySelector("textarea").value = "";
    addDlg.showModal();
    addDlg.querySelector("textarea").focus();
  }
  document.addEventListener("click", (ev) => {
    const col = ev.target.closest?.(".gcol");
    if (!col || ev.defaultPrevented || ev.target.closest(".slot, a, button")) return;
    const span = colSpan(col), r = col.getBoundingClientRect();
    const m = Math.floor((span.ws + ((ev.clientY - r.top) / r.height) * span.len) / 30) * 30;
    openAdd(col.dataset.day, Math.max(span.ws, Math.min(m, span.we - 30)));
  });

  // --- glisser à gauche / à droite sur la grille : période précédente / suivante ---------------------------------
  let sw = null;
  document.addEventListener("touchstart", (ev) => {
    const grid = ev.target.closest?.("[data-grid]");
    if (!grid || grid.classList.contains("n7") || ev.touches.length !== 1) { sw = null; return; }
    sw = {grid, x: ev.touches[0].clientX, y: ev.touches[0].clientY};
  }, {passive: true});
  document.addEventListener("touchend", (ev) => {
    const s = sw;
    sw = null;
    if (!s || drag || document.body.classList.contains("dragging")) return;
    const t = ev.changedTouches[0], dx = t.clientX - s.x, dy = t.clientY - s.y;
    if (Math.abs(dx) < 80 || Math.abs(dy) > 50) return;
    const url = dx < 0 ? s.grid.dataset.next : s.grid.dataset.prev;
    if (url && url.startsWith("/")) location.href = url;
  });

  // --- agenda : écran large sans vue demandée -> la semaine ; sélecteur de date -> on y va -----------------------
  if (document.getElementById("agenda") && !new URLSearchParams(location.search).has("vue") && window.innerWidth >= 1000) {
    const q = new URLSearchParams(location.search);
    q.set("vue", "semaine");
    location.replace(`/agenda?${q}`);
  }
  // semaine sur un écran étroit (elle défile de côté) : on arrive sur aujourd'hui
  function centerToday() {
    const g = document.querySelector("[data-grid].n7");
    const col = g?.querySelector(".gcol.today");
    if (g && col && g.scrollWidth > g.clientWidth) g.scrollLeft = Math.max(0, col.offsetLeft - 56);
  }
  centerToday();
  new MutationObserver(centerToday).observe(document.getElementById("agenda") || document.createElement("i"), {childList: true});
  document.addEventListener("change", (ev) => {
    const inp = ev.target;
    if (inp.matches?.("input[data-jump]") && inp.value) inp.form?.submit();
  });

  // --- bouton « + » : une phrase, puis note / tâche / rendez-vous ------------------------------------------------
  const KINDS = [["note", "🗒️ Note", "/note "], ["task", "☑️ Tâche", "/task "], ["rdv", "📅 Rendez-vous", "/rdv "]];
  let quick = null;
  function openQuick() {
    if (!quick) {
      quick = document.createElement("dialog");
      quick.className = "sheet quick";
      quick.setAttribute("aria-labelledby", "quick-h");
      quick.innerHTML = '<span class="sheet-bar"></span><h2 id="quick-h">Ajouter</h2>'
        + '<label class="sr-only" for="quick-text">Ton texte</label>'
        + '<textarea id="quick-text" rows="3" placeholder="Écris en une phrase : « revoir le chapitre 3 jeudi », « dentiste lundi 14h »…"></textarea>'
        + '<div class="kinds" role="group" aria-label="Type">'
        + KINDS.map(([k, label], i) => `<button type="button" data-kind="${k}" aria-pressed="${i === 1}">${label}</button>`).join("")
        + '</div><button type="button" class="go">Envoyer</button>'
        + '<a class="alt" href="/discussion">💬 Ouvrir la discussion</a>'
        + '<button type="button" class="sheet-close">Fermer</button>';
      document.body.append(quick);
      quick.addEventListener("click", async (ev) => {
        if (ev.target === quick || ev.target.closest(".sheet-close")) { quick.close(); return; }
        const k = ev.target.closest("[data-kind]");
        if (k) { for (const b of quick.querySelectorAll("[data-kind]")) b.setAttribute("aria-pressed", String(b === k)); return; }
        const go = ev.target.closest(".go");
        if (!go) return;
        const box = quick.querySelector("textarea"), text = box.value.trim();
        if (!text) { box.focus(); return; }
        const kind = quick.querySelector('[data-kind][aria-pressed="true"]')?.dataset.kind || "task";
        const prefix = KINDS.find(([key]) => key === kind)[2];
        go.disabled = true;
        const html = await SB.post("/say", {text: prefix + text});
        go.disabled = false;
        if (html === null) return;
        box.value = "";
        quick.close();
        SB.show(html);
        SB.refresh(true);
      });
    }
    quick.showModal();
    quick.querySelector("textarea").focus();
  }
  document.addEventListener("click", (ev) => { if (ev.target.closest?.("[data-fab]")) openQuick(); });

  // --- barre « Dis-moi » : une phrase, Jarvis s'en occupe (mode Auto, Note, Tâche, RDV) ---------------------------
  const jbar = document.querySelector("[data-jbar]");
  const jinput = jbar?.querySelector("input");
  if (jbar && jinput) {
    let mode = "";
    jbar.addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-mode]");
      if (!b) return;
      mode = b.dataset.mode;
      for (const x of jbar.querySelectorAll("[data-mode]")) x.setAttribute("aria-pressed", String(x === b));
      jinput.focus();
    });
    jbar.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const text = jinput.value.trim();
      if (!text || jbar.classList.contains("thinking")) return;
      jbar.classList.add("thinking");
      const html = await SB.post("/say", {text: text.startsWith("/") ? text : mode + text});
      jbar.classList.remove("thinking");
      if (html === null) return;                    // rien n'est parti : le texte reste dans la barre
      jinput.value = "";
      SB.show(html, false, jinput, true);
      SB.refresh(true);
    });
  }

  // --- raccourcis clavier : / ou Ctrl+K = parler à Jarvis ; H accueil, A agenda, T tâches, V à voir, D discussion ---
  const GO = {h: "/", a: "/agenda", t: "/taches", v: "/a-voir", d: "/discussion"};
  document.addEventListener("keydown", (ev) => {
    const typing = ev.target.closest?.("input, textarea, select, [contenteditable]");
    if (jinput && ((ev.key.toLowerCase() === "k" && (ev.ctrlKey || ev.metaKey)) || (ev.key === "/" && !typing))) {
      ev.preventDefault();
      jinput.focus();
      return;
    }
    if (typing) { if (ev.key === "Escape" && ev.target === jinput) jinput.blur(); return; }
    if (ev.ctrlKey || ev.metaKey || ev.altKey || document.querySelector("dialog[open]")) return;
    const go = GO[ev.key.toLowerCase()];
    if (go && location.pathname !== go) location.href = go;
  });

  // --- allumage : une seule fois par session, jamais si les animations sont réduites -----------------------------
  try {
    if (!sessionStorage.getItem("sb-boot") && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      sessionStorage.setItem("sb-boot", "1");
      document.body.classList.add("boot");
      setTimeout(() => document.body.classList.remove("boot"), 1600);
    }
  } catch (e) { /* stockage indisponible : pas d'allumage */ }

  // --- tirer vers le bas en haut de page : rafraîchir -------------------------------------------------------------
  let pull = null, ptr = null;
  document.addEventListener("touchstart", (ev) => {
    if (window.scrollY > 0 || ev.touches.length !== 1 || ev.target.closest?.("dialog, .gcol .slot, input, textarea, .vstrip")) return;
    pull = {y: ev.touches[0].clientY, d: 0};
  }, {passive: true});
  document.addEventListener("touchmove", (ev) => {
    if (!pull || drag) return;
    pull.d = ev.touches[0].clientY - pull.y;
    if (pull.d <= 0 || window.scrollY > 0) { if (ptr) ptr.classList.remove("on"); return; }
    if (!ptr) {
      ptr = document.createElement("div");
      ptr.className = "ptr"; ptr.setAttribute("aria-hidden", "true"); ptr.textContent = "↻";
      document.body.append(ptr);
    }
    ptr.classList.add("on");
    ptr.style.setProperty("--pull", `${Math.min(pull.d / 2, 70)}px`);
  }, {passive: true});
  document.addEventListener("touchend", async () => {
    const p = pull;
    pull = null;
    if (!p || !ptr) return;
    if (p.d > 120) {
      ptr.classList.add("spin");
      await SB.refresh(true);
      ptr.classList.remove("spin");
    }
    ptr.classList.remove("on");
  });

  // --- page Système : « Relancer maintenant » -----------------------------------------------------------------------
  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest?.("[data-run]");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const html = await SB.post("/systeme/relancer", {component: btn.dataset.run});
    if (html !== null) SB.show(html);
    setTimeout(() => SB.refresh(true), 8000);   // le temps que la tâche se termine
    setTimeout(() => { btn.disabled = false; }, 8000);
  });

  // --- page Stages : « Relire Notion » -------------------------------------------------------------------------------
  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest?.("[data-stages-refresh]");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    const html = await SB.post("/stages/relire", {});
    btn.disabled = false;
    btn.removeAttribute("aria-busy");
    if (html !== null) { SB.show(html); SB.refresh(true); }
  });
})();
