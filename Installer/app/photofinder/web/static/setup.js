"use strict";
/* Installed app: first-run welcome (download AI, choose folders, start) and the Folders page. */
(() => {
  const L = { s: null, step: 1, welcome: false, busy: false, places: null };
  const del = (url) => api(url, { method: "DELETE" });
  const mb = (b) => Math.round((b || 0) / 1e6).toLocaleString();
  const fmtDur = (sec) => {
    if (sec == null || !isFinite(sec)) return "";
    sec = Math.max(60, Math.round(sec));
    const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
    return h ? `about ${h} h ${m ? m + " min" : ""}`.trim() : `about ${m} min`;
  };
  const bar = (frac) => `<div class="pbar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(frac * 100)}"><span style="width:${(Math.max(0, Math.min(1, frac)) * 100).toFixed(1)}%"></span></div>`;
  const MODEL_NAMES = { faces: "Face recognition", place: "Place search", text: "Word search" };
  const STEP_NAMES = { starting: "Starting…", loading: "Loading the AI (first time can take a minute)…", looking: "Looking for new photos…", faces: "Finding faces", checking: "Re-checking a few photos after a hiccup",
                       place: "Preparing place search", text: "Preparing word search", grouping: "Grouping faces into people", finished: "Finishing…" };

  async function refresh() {
    try { L.s = await api("/api/setup"); } catch { return null; }
    trackSpeed(L.s.models);
    if (L.welcome) renderWelcome();
    if (S.view === "lib") renderLib();
    return L.s;
  }

  async function addFolder(fromInput) {
    if (L.busy) return;
    L.busy = true;
    try {
      let path = fromInput;
      if (!path) {
        const r = await post("/api/sources/pick", {});
        path = r.folder;
      }
      if (!path) return;
      await post("/api/sources", { path });
      if (fromInput && $("wPath")) $("wPath").value = "";
      toast("Folder added");
      await refresh();
      if (L.welcome && L.step === 3) $("wBody").scrollTo({ top: $("wBody").scrollHeight, behavior: "smooth" });
      loadStatus();
    } catch (e) { toastErr(e); }
    finally { L.busy = false; }
  }

  async function startScan() {
    try {
      const r = await post("/api/scan/start", {});
      toast(r.started ? "Scanning started. You can search while it runs." : "A scan is already running.");
      setTimeout(pollUpdate, 800);
      await refresh();
    } catch (e) { toastErr(e); }
  }

  async function download() {
    try { await post("/api/setup/download", {}); await refresh(); } catch (e) { toastErr(e); }
  }

  // ------------------------------------------------------------ download block (shared)
  function downloadHTML(m, compact) {
    const missing = Object.keys(MODEL_NAMES).filter(k => !m.groups[k]);
    if (m.running) {
      const frac = m.total_bytes ? m.done_bytes / m.total_bytes : 0;
      return `<p class="dlrow"><span>Downloading <b>${esc(m.label || "")}</b>…</span><span class="num">${mb(m.done_bytes)} of ${mb(m.total_bytes)} MB</span></p>
        ${bar(frac)}<div class="rowbtns"><button class="btn ghost sm" data-act="cancel-dl">Cancel</button></div>`;
    }
    const err = m.error ? `<p class="note warn">${esc(m.error)}</p>` : "";
    if (!missing.length) return err;
    const what = compact ? `Not downloaded yet: <b>${missing.map(k => MODEL_NAMES[k]).join(", ")}</b>.` : "";
    return `${what ? `<p>${what}</p>` : ""}${err}<div class="rowbtns"><button class="btn primary" data-act="download">${icon("download")}${m.error ? "Try again" : "Download"} (${mb(m.need_mb * 1e6)} MB)</button></div>`;
  }

  function folderRows(sources, { compact = false, scanning = false } = {}) {
    if (!sources.length) return compact ? "" : `<div class="libempty"><p>No folders yet. Add the folder where your photos are — or a whole drive.</p></div>`;
    return sources.map(f => {
      const bits = [];
      if (!compact) {
        bits.push(esc(f.label));
        if (f.done) bits.push(`${fmtN(f.done)} ready`);
        if (f.pending) bits.push(`${fmtN(f.pending)} waiting`);
        if (f.skipped) bits.push(`${fmtN(f.skipped)} skipped`);
      }
      const off = !f.connected ? `<span class="offtag">Not connected</span>` : "";
      return `<div class="frow ${f.connected ? "" : "off"}">
        <span class="ficon">${icon(f.connected ? "folder" : "drive")}</span>
        <div class="ftext"><div class="fpath" title="${esc(f.path)}">${esc(f.path)} ${off}</div>
          ${bits.length ? `<div class="fsub">${bits.join(" · ")}</div>` : ""}
          ${!f.connected && !compact ? `<div class="fsub">Plug the drive in to scan or open these photos. What's already scanned stays searchable.</div>` : ""}</div>
        <button class="iconbtn" data-act="remove" data-id="${f.id}" data-path="${esc(f.path)}" data-n="${f.done + f.pending + f.skipped}"
          ${scanning ? "disabled title=\"Pause the scan to remove a folder\"" : `title="Remove this folder from Glimpse"`} aria-label="Remove ${esc(f.path)}">${icon(compact ? "x" : "trash")}</button>
      </div>`;
    }).join("");
  }

  async function removeFolder(btn) {
    const n = +btn.dataset.n || 0;
    const ok = await confirmDlg(`Remove ${btn.dataset.path}?`,
      (n ? `Glimpse forgets the ${fmtN(n)} photos it found there (faces, previews, search data). ` : "") +
      "Your photos themselves are not touched. You can add the folder again later.", "Remove");
    if (!ok) return;
    try {
      const r = await del(`/api/sources/${btn.dataset.id}`);
      toast(r.removed_photos ? `Folder removed · ${plural(r.removed_photos, "photo")} forgotten` : "Folder removed");
      await refresh(); loadStatus();
    } catch (e) { toastErr(e); }
  }

  function wire(root) {
    root.onclick = (e) => {
      const b = e.target.closest("[data-act]"); if (!b || b.disabled) return;
      const a = b.dataset.act;
      if (a === "download") download();
      else if (a === "cancel-dl") post("/api/setup/download/cancel", {}).then(refresh);
      else if (a === "add") addFolder();
      else if (a === "remove") removeFolder(b);
      else if (a === "scan") startScan();
      else if (a === "pause") post("/api/scan/pause", {}).then(() => { toast("Pausing — progress is saved."); refresh(); pollUpdate(); });
      else if (a === "next") goStep(L.step + 1);
      else if (a === "pick") addFolder(b.dataset.path);
      else if (a === "back") goStep(L.step - 1);
      else if (a === "finish") finishWelcome(true);
      else if (a === "skip") finishWelcome(false);
    };
  }

  // ------------------------------------------------------------ first-run setup assistant
  const gb = (b) => b >= 1e12 ? (b / 1e12).toFixed(1) + " TB" : Math.round(b / 1e9) + " GB";
  const MODEL_INFO = {
    faces: { icon: "users", name: "Face recognition", desc: "Finds faces and groups them into people", req: true },
    place: { icon: "place", name: "Place & scene search", desc: "Finds other photos taken at the same spot", req: false },
    text: { icon: "text", name: "Word search", desc: "Search with words like “beach at sunset”", req: false },
  };
  const speed = { t: 0, b: 0, bps: 0 };
  function trackSpeed(m) {
    const now = Date.now();
    if (!m.running) { speed.t = 0; speed.bps = 0; return; }
    if (speed.t && m.done_bytes >= speed.b && now - speed.t > 400) {
      const inst = (m.done_bytes - speed.b) / ((now - speed.t) / 1000);
      speed.bps = speed.bps ? speed.bps * 0.6 + inst * 0.4 : inst;
    }
    speed.t = now; speed.b = m.done_bytes;
  }

  async function loadPlaces() {
    try { L.places = (await api("/api/setup/suggest")).places; } catch { L.places = []; }
    if (L.welcome) renderWelcome();
  }
  function goStep(n) {
    L.step = Math.max(1, Math.min(4, n));
    if (L.step === 3 && !L.places) loadPlaces();
    renderWelcome();
    $("wBody").scrollTop = 0;
    $("wTitle")?.focus({ preventScroll: true });
  }

  const head = (kick, title, sub) =>
    `<header class="shead"><span class="skick">${kick}</span><h1 id="wTitle" tabindex="-1">${title}</h1>${sub ? `<p>${sub}</p>` : ""}</header>`;
  const feat = (ic, t, d) => `<div class="sfeatc"><span class="sic">${icon(ic)}</span><b>${t}</b><p>${d}</p></div>`;
  const trust = (ic, t, d) => `<div class="strustc">${icon(ic)}<div><b>${t}</b><span>${d}</span></div></div>`;

  function stepWelcome() {
    return `<div class="shero">
        <span class="skick">Welcome</span>
        <h1 id="wTitle" tabindex="-1">Find any photo in seconds.</h1>
        <p class="slead">Glimpse goes through your photo folders once. After that you can search them by person, place or plain words, entirely on this computer.</p>
      </div>
      <div class="sfeat">
        ${feat("users", "Search by person", "Pick a face to see every photo of that person, or of several people together.")}
        ${feat("place", "Search by place", "Start from one photo of a place and find the others taken there.")}
        ${feat("text", "Search by words", "Type “cake”, “beach” or “group photo on stage” and get matching photos.")}
      </div>
      <div class="strust">
        ${trust("lock", "Offline and private", "No account, no cloud, no tracking.")}
        ${trust("shield", "Read-only", "Never changes, moves or deletes a photo.")}
        ${trust("zap", "Uses your graphics chip", "Fast scans you can pause any time.")}
      </div>`;
  }

  function stepModels(m) {
    const ready = !Object.values(m.groups).includes(false);
    const rows = Object.keys(MODEL_INFO).map(k => {
      const i = MODEL_INFO[k], ok = m.groups[k];
      const st = ok ? `<span class="chip ok">${icon("check")}Installed</span>`
        : m.running ? (m.group === k ? `<span class="chip busy"><span class="spin"></span>Downloading</span>` : `<span class="chip">Waiting</span>`)
        : `<span class="chip">Not installed</span>`;
      return `<div class="smod ${ok ? "ok" : ""}"><span class="sic">${icon(i.icon)}</span>
        <div class="grow"><b>${i.name}${i.req ? ` <em>Required</em>` : ""}</b><span>${i.desc}</span></div>
        <span class="smb">${fmtN(m.group_mb?.[k] || 0)} MB</span>${st}</div>`;
    }).join("");
    let panel;
    if (m.running) {
      const total = m.total_bytes || 0, done = m.done_bytes || 0, frac = total ? done / total : 0;
      const left = speed.bps > 1e4 ? (total - done) / speed.bps : null;
      panel = `<div class="sdl run">
          <div class="sdlhead"><span class="spct">${Math.floor(frac * 100)}<small>%</small></span>
            <div class="grow"><b>Downloading ${esc(m.label || "AI models")}…</b>
              <span>${mb(done)} of ${mb(total)} MB${speed.bps > 1e4 ? ` · ${(speed.bps / 1e6).toFixed(1)} MB/s` : ""}${left ? ` · ${fmtDur(left)} left` : ""}</span></div>
            <button class="btn" data-act="cancel-dl">Cancel</button></div>
          ${bar(frac)}
          <p class="hint">You can keep using your computer meanwhile. If the download is interrupted, just press Download again.</p></div>`;
    } else if (ready) {
      panel = `<div class="sdl done"><span class="sbig ok">${icon("check")}</span><div><b>The AI engine is installed</b><span>Everything Glimpse needs is on this computer now. Nothing else is downloaded.</span></div></div>`;
    } else {
      panel = `<div class="sdl">
          <div class="sdlhead"><span class="sbig">${icon("download")}</span>
            <div class="grow"><b>${fmtN(m.need_mb)} MB to download, once</b><span>A few minutes on a typical home connection.</span></div>
            <button class="btn primary lg" data-act="download">${icon("download")}${m.error ? "Try again" : "Download now"}</button></div>
          ${m.error ? `<p class="note warn">${esc(m.error)}</p>` : ""}</div>`;
    }
    return head("Step 2 of 4", "Install the AI engine",
        "Glimpse recognises faces, places and words with AI models that run on your own computer. They are downloaded once and then work offline.")
      + `<div class="smods">${rows}</div>${panel}
      <p class="sfine">${icon("lock", "inl")}The files come from the models' official pages on GitHub and Hugging Face and are checked against fixed checksums before use.</p>`;
  }

  function stepFolders(s) {
    const have = new Set(s.sources.map(f => f.path.toLowerCase().replace(/\\+$/, "")));
    const isAdded = (p) => have.has(p.toLowerCase().replace(/\\+$/, ""));
    const places = L.places;
    const tiles = places == null ? `<div class="sloc ghost"><span class="spin"></span></div>`
      : places.map(p => {
        const on = isAdded(p.path);
        const ic = p.kind === "cloud" ? "cloud" : p.kind === "usb" ? "usb" : p.kind === "drive" ? "drive" : "folder";
        const use = p.total ? `<span class="sloc-use"><i style="width:${(100 * (1 - p.free / p.total)).toFixed(0)}%"></i></span><span class="sloc-sub">${gb(p.free)} free of ${gb(p.total)}</span>`
          : `<span class="sloc-sub" title="${esc(p.path)}">${esc(p.path)}</span>`;
        return `<button class="sloc ${on ? "on" : ""}" data-act="pick" data-path="${esc(p.path)}" ${on ? "disabled" : ""} aria-pressed="${on}">
          <span class="sic">${icon(ic)}</span><span class="sloc-t">${esc(p.name)}${p.total ? ` <small>(${esc(p.path.replace(/\\$/, ""))})</small>` : ""}</span>${use}
          <span class="sloc-tick">${icon(on ? "check" : "plus")}</span></button>`;
      }).join("");
    const list = s.sources.length
      ? `<div class="liblist compact">${folderRows(s.sources, { compact: true })}</div>`
      : `<div class="sempty">${icon("folder")}<span>No locations yet. Pick one above or browse to a folder.</span></div>`;
    return head("Step 3 of 4", "Where are your photos?",
        "Choose the folders or whole drives that hold your photos. Glimpse only <b>reads</b> them. Nothing is changed, moved or uploaded.")
      + `<h2 class="slabel">Suggested locations</h2>
      <div class="slocs">${tiles}
        <button class="sloc add" data-act="add"><span class="sic">${icon("plus")}</span><span class="sloc-t">Browse for a folder…</span><span class="sloc-sub">Any folder or drive</span></button></div>
      <form id="wPathForm" class="pathform"><input id="wPath" type="text" placeholder="Or paste a folder path, for example D:\\Photos" aria-label="Folder path" autocomplete="off"><button class="btn" type="submit">Add path</button></form>
      <h2 class="slabel">Selected <span class="cnt">${s.sources.length}</span></h2>${list}`;
  }

  function stepReady(s) {
    const n = (s.photos.pending || 0) + (s.photos.done || 0);
    const feats = Object.keys(MODEL_INFO).filter(k => s.models.groups[k]).map(k => MODEL_INFO[k].name);
    const tile = (ic, v, l) => `<div class="ssum">${icon(ic)}<b>${v}</b><span>${l}</span></div>`;
    const step = (t, d) => `<li><b>${t}</b><span>${d}</span></li>`;
    return head("Step 4 of 4", "Ready to scan", "Here is what Glimpse will do. You can start searching as soon as the first photos are ready.")
      + `<div class="ssums">
          ${tile("folder", fmtN(s.sources.length), s.sources.length === 1 ? "location" : "locations")}
          ${tile("image", n ? fmtN(n) : "—", n ? "photos found so far" : "photos counted during the scan")}
          ${tile("cpu", fmtN(feats.length), feats.length === 1 ? "AI feature" : "AI features")}
        </div>
        <h2 class="slabel">What happens next</h2>
        <ol class="stimeline">
          ${step("Looks for photos", "Goes through the locations you chose and lists every photo.")}
          ${step("Finds the faces", "Roughly half a second per photo, so a big collection takes a few hours.")}
          ${step("Groups people", "Puts faces of the same person together so you can name them.")}
        </ol>
        <div class="stips">
          <div>${icon("pause")}<span><b>Pause any time.</b> Resume later from the Folders page. Nothing is lost.</span></div>
          <div>${icon("clock")}<span><b>Keeps going in the background.</b> Closing the window leaves Glimpse next to the clock until the scan ends.</span></div>
          <div>${icon("alert")}<span><b>Laptop?</b> Keep it plugged in for a long first scan.</span></div>
        </div>`;
  }

  function navHTML(s) {
    const m = s.models;
    const back = L.step > 1 ? `<button class="btn ghost" data-act="back">${icon("left")}Back</button>` : "";
    let right = "";
    if (L.step === 1) right = `<button class="btn primary lg" data-act="next">Get started${icon("right")}</button>`;
    else if (L.step === 2) right = `<button class="btn primary lg" data-act="next" ${m.groups.faces && !m.running ? "" : "disabled"}>Next${icon("right")}</button>`;
    else if (L.step === 3) right = `<button class="btn primary lg" data-act="next" ${s.sources.length ? "" : "disabled"}>Next${icon("right")}</button>`;
    else right = `<button class="btn ghost" data-act="skip">Skip for now</button><button class="btn primary lg" data-act="finish">${icon("play")}Start scanning</button>`;
    const dots = [1, 2, 3, 4].map(i => `<i class="${i === L.step ? "on" : i < L.step ? "done" : ""}"></i>`).join("");
    return `<div class="sdots" aria-hidden="true">${dots}</div><span class="grow"></span>${back}${right}`;
  }

  function renderWelcome() {
    const s = L.s; if (!s) return;
    for (let i = 1; i <= 4; i++) {
      const li = $("ws" + i);
      li.className = i < L.step ? "done" : i === L.step ? "on" : "";
      li.setAttribute("aria-current", i === L.step ? "step" : "false");
    }
    const h = L.step === 1 ? stepWelcome() : L.step === 2 ? stepModels(s.models) : L.step === 3 ? stepFolders(s) : stepReady(s);
    const body = `<div class="sinner" data-step="${L.step}">${h}</div>`, nav = navHTML(s);
    if (body === L.lastBody && nav === L.lastNav) return;  // unchanged: don't swap buttons under the mouse
    const keep = document.activeElement?.id, typed = $("wPath")?.value;
    const top = $("wBody").scrollTop;
    if (body !== L.lastBody) {
      const same = L.lastBody && L.lastBody.slice(0, 40) === body.slice(0, 40);
      $("wBody").innerHTML = body;
      $("wBody").firstElementChild.classList.toggle("noanim", !!same);
      $("wBody").scrollTop = top;
    }
    if (nav !== L.lastNav) $("wNav").innerHTML = nav;
    L.lastBody = body; L.lastNav = nav;
    if (typed && $("wPath")) $("wPath").value = typed;
    const f = $("wPathForm");
    if (f) f.onsubmit = (e) => { e.preventDefault(); const v = $("wPath").value.trim(); if (v) addFolder(v); };
    if (keep && keep !== "wTitle" && $(keep)) $(keep).focus();
  }

  function showWelcome() {
    L.welcome = true;
    showOverlay("welcome");
    goStep(L.step);
  }
  async function finishWelcome(scan) {
    L.welcome = false;
    hideOverlay("welcome");
    localStorage.setItem("pf.welcomed", "1");
    if (scan) await startScan();
    loadStatus().then(() => render());
  }
  wire($("wBody")); wire($("wNav"));

  // ------------------------------------------------------------ Folders page
  function renderLib() {
    const s = L.s; if (!s) return;
    const sc = s.scan, m = s.models, p = s.photos;
    const pending = p.pending || 0, done = p.done || 0;
    let h;
    if (sc.running) {
      const frac = sc.total ? sc.processed / sc.total : 0;
      const name = sc.pausing ? "Pausing — saving progress…" : (STEP_NAMES[sc.step] || "Scanning…");
      const bits = [];
      if (sc.total && sc.step !== "looking") bits.push(`<b>${fmtN(sc.processed)}</b> of ${fmtN(sc.total)}`);
      if (sc.step === "faces" && sc.faces) bits.push(`${fmtN(sc.faces)} faces found`);
      if (sc.eta_s && sc.step !== "looking") bits.push(`${fmtDur(sc.eta_s)} left`);
      h = `<div class="schead"><span class="spin"></span><h3>${esc(name)}</h3><span class="grow"></span>
          <button class="btn" data-act="pause" ${sc.pausing ? "disabled" : ""}>${icon("pause")}Pause</button></div>
        ${sc.total && sc.step !== "looking" && sc.step !== "grouping" ? bar(frac) : `<div class="pbar indet"><span></span></div>`}
        <p class="scline">${bits.join(" · ")}</p>
        <p class="hint">Runs at low priority so your computer stays usable. You can search while it runs.</p>`;
    } else {
      const canScan = s.sources.length && m.groups.faces;
      const head = pending ? `${fmtN(pending)} photos waiting to be scanned` : done ? "All photos are scanned" : "Nothing scanned yet";
      h = `<div class="schead">${pending || !done ? icon("image", "big") : icon("check", "big ok")}<h3>${head}</h3><span class="grow"></span>
          <button class="btn ${pending || !done ? "primary" : ""}" data-act="scan" ${canScan ? "" : "disabled"}>${icon(pending || !done ? "play" : "refresh")}${!done ? "Start scan" : pending ? "Resume scan" : "Check for new photos"}</button></div>
        ${sc.last_result ? `<p class="hint">Last scan: ${esc(sc.last_result)}</p>` : ""}
        ${!m.groups.faces ? `<p class="note warn">Download the face model below before scanning.</p>` : ""}
        ${!s.sources.length ? `<p class="hint">Add a folder to start.</p>` : ""}`;
    }
    const stat = (ic, v, l, cls = "") => `<div class="lstat ${cls}"><span class="sic">${icon(ic)}</span><div><b>${v}</b><span>${l}</span></div></div>`;
    $("libStats").innerHTML = stat("check", fmtN(done), "photos ready to search", "ok")
      + stat("clock", fmtN(pending), "waiting to be scanned")
      + stat("alert", fmtN((p.skipped || 0) + (p.error || 0)), "skipped (not photos or unreadable)", "muted")
      + stat("folder", fmtN(s.sources.length), s.sources.length === 1 ? "location" : "locations");
    $("libScan").innerHTML = h;
    const needModels = m.running || Object.values(m.groups).includes(false);
    $("libModels").classList.toggle("hidden", !needModels);
    if (needModels) $("libModels").innerHTML = `<div class="schead">${icon("download", "big")}<h3>AI models</h3></div>${downloadHTML(m, true)}`;
    $("libList").innerHTML = folderRows(s.sources, { scanning: sc.running });
    $("libData").textContent = s.data_dir;
  }
  wire($("libScan")); wire($("libModels")); wire($("libList"));
  $("libAdd").onclick = () => addFolder();

  window.loadLib = () => { renderLib(); refresh(); };

  // keep the live screens fresh: fast while something is happening, slow otherwise
  let tick = 0;
  setInterval(() => {
    tick++;
    const live = L.welcome || S.view === "lib";
    if (!live) return;
    const active = L.s && (L.s.scan.running || L.s.models.running);
    if (active || tick % 4 === 0) refresh();
  }, 1500);

  // ------------------------------------------------------------ start
  async function boot(tries = 0) {
    const s = await refresh();
    if (!s) { if (tries < 20) setTimeout(() => boot(tries + 1), 1000); return; }  // server still starting
    const firstRun = !s.models.groups.faces || (!s.sources.length && !(s.photos.done));
    if (firstRun) {
      L.step = s.models.running ? 2 : !s.models.groups.faces ? 1 : !s.sources.length ? 3 : 4;
      showWelcome();
    }
  }
  boot();
})();
