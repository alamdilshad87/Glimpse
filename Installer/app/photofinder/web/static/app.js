"use strict";
/* Glimpse search page. Talks only to this PC (127.0.0.1). */

const $ = (id) => document.getElementById(id);
const qsa = (sel, root = document) => [...root.querySelectorAll(sel)];
const icon = (name, cls = "") => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtN = (n) => (n || 0).toLocaleString();
const plural = (n, w, ws = w + "s") => `${fmtN(n)} ${n === 1 ? w : ws}`;
const fmtSize = (b) => b == null ? "" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.round(b / 1e3) + " KB";
const fmtDate = (iso, time = false) => {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso.slice(0, 10);
  const o = { day: "numeric", month: "short", year: "numeric" };
  return time ? d.toLocaleString(undefined, { ...o, hour: "2-digit", minute: "2-digit" }) : d.toLocaleDateString(undefined, o);
};
const fmtDist = (m) => m < 1000 ? `${m} m away` : `${(m / 1000).toFixed(m < 10000 ? 1 : 0)} km away`;
const isTyping = (e) => /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable;

const MODES = ["person", "group", "place", "text"];
const CHUNK = 300;
const S = {
  view: "search", mode: "person",
  refs: [], personName: "",                    // person: [{emb, crop}]
  members: [], gmode: "all", pickKeys: new Set(),// group: [{refs:[emb], crop, name, key}]
  placeFile: null, placeBox: null,             // place
  textQ: "",                                   // words
  sure: 0.5, gap: 0.12, floor: 0.25, topN: 100,
  results: [], resultsMode: null, info: "", searching: false, searchSeq: 0, warmed: new Set(),
  order: [], items: new Map(), limit: { A: CHUNK, B: CHUNK },
  selected: new Set(), anchor: null,
  viewerList: [], vIndex: -1,
  status: null, saved: [], lastFaces: null,
};
const ranked = () => S.mode === "place" || S.mode === "text";
const ready = () => ({ person: S.refs.length > 0, group: S.members.length > 0, place: !!S.placeFile, text: !!S.textQ })[S.mode];

// ---------------------------------------------------------------- api
async function api(url, opts = {}) {
  let r;
  try { r = await fetch(url, opts); }
  catch { throw new Error("Glimpse isn't running. Open it again from the Start menu."); }
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    if (typeof msg !== "string") msg = "Something went wrong.";
    throw new Error(msg);
  }
  return r.json();
}
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const friendly = (m) => /model|onnx|download/i.test(m) && /not|missing|found/i.test(m)
  ? "This search type's AI model isn't downloaded yet. Download it on the Folders page." : m;

// ---------------------------------------------------------------- toasts
function toast(msg, { action, onAction, ms = 3200, err = false } = {}) {
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : "");
  t.innerHTML = `<span>${esc(msg)}</span>`;
  if (action) {
    const b = document.createElement("button"); b.textContent = action;
    b.onclick = () => { onAction(); t.remove(); };
    t.appendChild(b); ms = Math.max(ms, 6000);
  }
  $("toasts").appendChild(t);
  setTimeout(() => t.remove(), ms);
  while ($("toasts").children.length > 3) $("toasts").firstChild.remove();
}
const toastErr = (e) => toast(friendly(e.message || String(e)), { err: true, ms: 5000 });

// ---------------------------------------------------------------- dialogs
const openOverlays = () => qsa(".overlay:not(.hidden)");
function showOverlay(id) { $(id).classList.remove("hidden"); }
function hideOverlay(id) { $(id).classList.add("hidden"); }
function confirmDlg(title, text, ok = "Delete") {
  return new Promise(res => {
    $("confirmTitle").textContent = title; $("confirmText").textContent = text; $("confirmYes").textContent = ok;
    showOverlay("confirmDlg"); $("confirmNo").focus();
    const done = (v) => { hideOverlay("confirmDlg"); $("confirmYes").onclick = $("confirmNo").onclick = null; res(v); };
    $("confirmYes").onclick = () => done(true);
    $("confirmNo").onclick = () => done(false);
    $("confirmDlg").onclick = (e) => { if (e.target.id === "confirmDlg") done(false); };
    $("confirmDlg")._cancel = () => done(false);
  });
}
for (const id of ["copyDlg", "helpDlg"]) $(id).addEventListener("click", (e) => { if (e.target.id === id) hideOverlay(id); });
$("helpBtn").onclick = () => showOverlay("helpDlg");
$("helpClose").onclick = () => hideOverlay("helpDlg");

// ---------------------------------------------------------------- status
async function loadStatus() {
  try {
    const s = await api("/api/status");
    S.status = s;
    if (S.sure === 0.5) S.sure = s.sure_default;
    S.gap = s.maybe_gap; S.floor = s.floor;
    const done = s.photos.done || 0;
    const anyOff = s.sources.some(x => !x.connected);
    $("statusText").textContent = `${fmtN(done)} photos`;
    $("statusDot").className = "dot " + (s.sources.length ? (anyOff ? "off" : "ok") : "");
    $("statusBtn").title = anyOff ? "A photo drive is not connected" : "All photo drives connected";
    renderStatusPop();
    if (!ready()) renderEmpty();
  } catch (e) {
    $("statusText").textContent = "Offline"; $("statusDot").className = "dot off";
  }
}
function renderStatusPop(upd) {
  const s = S.status; if (!s) return;
  const p = s.photos, done = p.done || 0, pend = p.pending || 0, skip = (p.skipped || 0) + (p.error || 0);
  const step = (k) => s.steps[k].models ? `${fmtN(s.steps[k].done)} of ${fmtN(done)}` : "model not downloaded";
  const drives = s.sources.map(x => `<div class="drive"><span class="dot ${x.connected ? "ok" : "off"}"></span>${esc(x.label || "Drive")}` +
    `<small>${x.connected ? `connected as ${esc(x.letter)}` : "not connected"}</small></div>`).join("") ||
    `<p class="hint">No photo folder added yet. Add one on the <b>Folders</b> page.</p>`;
  const u = upd || S.upd || {};
  $("statusPop").innerHTML = `
    <h4 class="label">Photo drives</h4>${drives}<hr>
    <h4 class="label">Library</h4>
    <div class="row"><span>Photos searchable</span><b>${fmtN(done)}</b></div>
    ${pend ? `<div class="row"><span>Waiting to be scanned</span><b>${fmtN(pend)}</b></div>` : ""}
    <div class="row"><span>Faces found</span><b>${fmtN(s.faces)}</b></div>
    <div class="row"><span>Ready for place search</span><b>${step("place")}</b></div>
    <div class="row"><span>Ready for word search</span><b>${step("text")}</b></div>
    ${skip ? `<div class="row"><span>Skipped (not photos / unreadable)</span><b>${fmtN(skip)}</b></div>` : ""}
    ${u.last_result ? `<hr><p class="hint">Last update: ${esc(u.last_result)}</p>` : ""}
    <button id="updNow" class="btn" ${u.running ? "disabled" : ""}>${icon("refresh")}${u.running ? "Updating…" : "Check for new photos"}</button>
    <button id="popLib" class="btn ghost">${icon("folder")}Manage folders</button>
    <p class="hint" style="margin-top:8px">New photos are also picked up automatically when you plug a photo drive in while Glimpse is open.</p>`;
  $("popLib").onclick = () => { $("statusPop").classList.add("hidden"); setView("lib"); };
  $("updNow").onclick = async () => {
    try {
      const r = await post("/api/update-now", {});
      toast(r.started ? "Checking for new photos in the background…" : "An update is already running.");
      pollUpdate();
    } catch (e) { toastErr(e); }
  };
}
$("statusBtn").onclick = (e) => {
  e.stopPropagation();
  const open = $("statusPop").classList.toggle("hidden") === false;
  $("statusBtn").setAttribute("aria-expanded", open);
  if (open) loadStatus();
};
document.addEventListener("click", (e) => {
  if (!$("statusPop").classList.contains("hidden") && !e.target.closest(".popwrap")) {
    $("statusPop").classList.add("hidden"); $("statusBtn").setAttribute("aria-expanded", false);
  }
});

let wasBusy = false;
async function pollUpdate() {
  try {
    const st = await api("/api/update-status");
    S.upd = st;
    let txt = "";
    if (st.running) {
      const names = { faces: "Scanning photos", place: "Preparing place search", text: "Preparing word search", scanning: "Looking for new photos",
                      looking: "Looking for new photos", starting: "Starting scan", loading: "Loading AI", checking: "Re-checking a few photos", grouping: "Grouping faces into people", finished: "Finishing" };
      txt = (names[st.step] || (st.step ? st.step[0].toUpperCase() + st.step.slice(1) : "Updating")) +
            (st.total && st.step !== "looking" ? ` · ${fmtN(st.processed)}/${fmtN(st.total)}` : "…");
      if (st.pausing) txt = "Pausing…";
    } else if (st.grouping?.running) txt = "Grouping faces into people…";
    $("updText").textContent = txt;
    $("upd").classList.toggle("hidden", !txt);
    if (wasBusy && !txt) { loadStatus(); if (S.view === "people") loadClusters(); toast(st.last_result || "Scan finished"); }
    wasBusy = !!txt;
    if (!$("statusPop").classList.contains("hidden")) renderStatusPop(st);
  } catch {}
}
setInterval(pollUpdate, 8000);
setInterval(loadStatus, 60000);

// ---------------------------------------------------------------- views
function setView(v) {
  S.view = v;
  for (const [k, id] of [["search", "navSearch"], ["people", "navPeople"], ["dups", "navDups"], ["lib", "navLib"]]) {
    $(id).classList.toggle("on", v === k); $(id).setAttribute("aria-selected", v === k);
  }
  $("searchView").classList.toggle("hidden", v !== "search");
  $("peopleView").classList.toggle("hidden", v !== "people");
  $("dupView").classList.toggle("hidden", v !== "dups");
  $("libView").classList.toggle("hidden", v !== "lib");
  if (v === "lib") window.loadLib?.();
  if (v === "people") loadClusters();
  if (v === "dups") loadDups();
  updateSelbar();
  window.scrollTo(0, 0);
}
$("navSearch").onclick = () => setView("search");
$("navPeople").onclick = () => setView("people");
$("navDups").onclick = () => setView("dups");
$("navLib").onclick = () => setView("lib");

// ---------------------------------------------------------------- modes
const MODE_INFO = {
  person: { hint: "Find every photo of one person.", drop: "Drop a photo of the person", dropMore: "Add another photo of them" },
  group:  { hint: "Find photos where certain people appear.", drop: "Drop a group photo", dropMore: "Add another photo" },
  place:  { hint: "Find photos of the same building or place.", drop: "Drop a photo of the place", dropMore: "" },
  text:   { hint: "Describe what's in the photo.", drop: "", dropMore: "" },
};
function setMode(m, { focus = false } = {}) {
  S.mode = m;
  qsa(".modes button").forEach(b => { const on = b.dataset.mode === m; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); });
  $("modeHint").textContent = MODE_INFO[m].hint;
  $("pickCard").classList.add("hidden");
  renderSide();
  clearSelection(true);
  if (ready()) search(); else { S.results = []; render(); }
  if (focus && m === "text") setTimeout(() => $("textQ").focus(), 0);
}
qsa(".modes button").forEach(b => b.onclick = () => setMode(b.dataset.mode, { focus: true }));

function renderSide() {
  const m = S.mode;
  // drop zone
  const showDrop = m === "person" || m === "group" || (m === "place" && !S.placeFile);
  const compact = (m === "person" && S.refs.length) || (m === "group" && S.members.length);
  $("drop").classList.toggle("hidden", !showDrop);
  $("drop").classList.toggle("big", showDrop && !compact);
  $("dropTitle").textContent = compact ? MODE_INFO[m].dropMore : MODE_INFO[m].drop;
  $("dropSub").textContent = compact ? "Click, drop or paste" : "or click to choose · paste works too";
  // cards
  $("textCard").classList.toggle("hidden", m !== "text");
  $("placeCard").classList.toggle("hidden", m !== "place" || !S.placeFile);
  $("refsCard").classList.toggle("hidden", m !== "person" || !S.refs.length);
  $("groupCard").classList.toggle("hidden", m !== "group" || !S.members.length);
  $("savedCard").classList.toggle("hidden", !(m === "person" || m === "group") || !S.saved.length);
  $("refineCard").classList.toggle("hidden", !ready());
  if (m === "person") renderRefs();
  if (m === "group") renderMembers();
  renderSaved();
  setSlider();
}

// ---------------------------------------------------------------- photo input
const drop = $("drop");
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("file").click(); } });
$("file").addEventListener("change", (e) => { if (e.target.files[0]) handleFile(e.target.files[0]); e.target.value = ""; });
document.addEventListener("paste", (e) => {
  if (isTyping(e)) return;
  const f = [...(e.clipboardData?.files || [])].find(x => x.type.startsWith("image/"));
  if (f) { e.preventDefault(); handleFile(f); }
});
// whole-window drag & drop
let dragDepth = 0;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => {
  if (!hasFiles(e) || openOverlays().length) return;
  dragDepth++;
  const m = S.view === "search" && S.mode !== "text" ? S.mode : "person";
  $("dropOverlayText").textContent = { person: "Drop to find this person", group: "Drop a group photo", place: "Drop to find this place" }[m];
  $("dropOverlay").classList.remove("hidden");
});
window.addEventListener("dragleave", (e) => { if (hasFiles(e) && --dragDepth <= 0) { dragDepth = 0; $("dropOverlay").classList.add("hidden"); } });
window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault(); dragDepth = 0; $("dropOverlay").classList.add("hidden");
  const f = [...e.dataTransfer.files].find(x => x.type.startsWith("image/") || /\.(heic|heif)$/i.test(x.name));
  if (!f) { toast("That isn't a photo. Drop a JPG, PNG or HEIC file.", { err: true }); return; }
  handleFile(f);
});

async function handleFile(file) {
  if (openOverlays().length) return;
  if (S.view !== "search") setView("search");
  if (S.mode === "text") setMode("person");
  if (S.mode === "place") { placeUpload(file); return; }
  drop.classList.add("busy"); $("dropTitle").textContent = "Looking for faces…"; $("dropSub").textContent = S.warmed.has("faces") ? "" : "The first time takes a few seconds";
  try {
    const fd = new FormData(); fd.append("file", file);
    const r = await api("/api/query-faces", { method: "POST", body: fd });
    S.warmed.add("faces");
    if (!r.faces.length) { toast("No face found in that photo. Try one where the face is clear and not too small.", { err: true, ms: 5000 }); return; }
    if (S.mode === "group") { showGroupPicker(r.faces); return; }
    if (r.faces.length === 1) { addRef(r.faces[0]); return; }
    showPersonPicker(r.faces);
  } catch (e) { toastErr(e); }
  finally { drop.classList.remove("busy"); renderSide(); }
}

function faceBtn(crop, { title = "", cls = "", inner = "" } = {}) {
  const b = document.createElement("button");
  b.className = "face " + cls; b.title = title; b.setAttribute("aria-label", title);
  b.innerHTML = `<img src="${crop || ""}" alt="">${inner}`;
  return b;
}

// ---- person
function showPersonPicker(faces) {
  $("pickTitle").textContent = `${faces.length} faces found`;
  $("pickHint").textContent = "Click the person you're looking for.";
  const row = $("pickFaces"); row.innerHTML = "";
  faces.forEach((f, i) => {
    const b = faceBtn(f.crop, { title: `Face ${i + 1}` });
    b.onclick = () => { $("pickCard").classList.add("hidden"); addRef(f); };
    row.appendChild(b);
  });
  $("pickCard").classList.remove("hidden");
  row.firstChild?.focus();
}
function addRef(f) {
  S.refs.push({ emb: f.emb, crop: f.crop });
  renderSide(); search();
}
function renderRefs() {
  const row = $("refs"); row.innerHTML = "";
  S.refs.forEach((r, i) => {
    const b = faceBtn(r.crop, { title: "Remove this photo", inner: `<span class="rm">${icon("x")}</span>` });
    b.onclick = () => {
      const removed = S.refs.splice(i, 1)[0];
      renderSide(); if (ready()) search(); else { S.results = []; render(); }
      toast("Photo removed", { action: "Undo", onAction: () => { S.refs.splice(i, 0, removed); renderSide(); search(); } });
    };
    row.appendChild(b);
  });
  const add = document.createElement("button");
  add.className = "face add"; add.title = "Add another photo of them"; add.setAttribute("aria-label", add.title);
  add.innerHTML = icon("plus"); add.onclick = () => $("file").click();
  row.appendChild(add);
  if (document.activeElement !== $("personName")) $("personName").value = S.personName;
}
$("refsClear").onclick = () => {
  const old = { refs: S.refs, name: S.personName };
  S.refs = []; S.personName = ""; renderSide(); S.results = []; render();
  toast("Search cleared", { action: "Undo", onAction: () => { S.refs = old.refs; S.personName = old.name; renderSide(); search(); } });
};
$("personName").addEventListener("input", (e) => S.personName = e.target.value);
$("saveForm").onsubmit = async (e) => {
  e.preventDefault();
  const name = $("personName").value.trim();
  if (!name) { $("personName").focus(); toast("Type a name first."); return; }
  const exists = S.saved.some(p => p.name.toLowerCase() === name.toLowerCase());
  try {
    await post("/api/people", { name, refs: S.refs });
    S.personName = name;
    toast(exists ? `Updated "${name}"` : `Saved "${name}" — find them under Saved people`);
    loadSaved();
  } catch (err) { toastErr(err); }
};

// ---- group
let uploadNo = 0;
function showGroupPicker(faces) {
  uploadNo++;
  $("pickTitle").textContent = faces.length === 1 ? "1 face found" : `${faces.length} faces found`;
  $("pickHint").textContent = "Tick everyone you want in the photos.";
  const row = $("pickFaces"); row.innerHTML = "";
  faces.forEach((f, i) => {
    const key = `u${uploadNo}f${f.idx}`;
    const b = faceBtn(f.crop, { title: `Face ${i + 1}`, inner: `<span class="tick">${icon("check")}</span>` });
    b.dataset.key = key;
    b.classList.toggle("on", S.members.some(m => m.key === key));
    b.setAttribute("aria-pressed", b.classList.contains("on"));
    b.onclick = () => {
      const j = S.members.findIndex(m => m.key === key);
      if (j >= 0) S.members.splice(j, 1); else S.members.push({ refs: [f.emb], crop: f.crop, name: "", key });
      b.classList.toggle("on", j < 0); b.setAttribute("aria-pressed", j < 0);
      renderSide(); if (ready()) search(); else { S.results = []; render(); }
    };
    row.appendChild(b);
  });
  $("pickCard").classList.remove("hidden");
}
function renderMembers() {
  const row = $("members"); row.innerHTML = "";
  S.members.forEach((m, i) => {
    const w = document.createElement("div"); w.className = "member";
    const b = faceBtn(m.crop, { title: "Remove from search", inner: `<span class="rm">${icon("x")}</span>` });
    b.onclick = () => {
      S.members.splice(i, 1);
      qsa(`#pickFaces .face[data-key="${m.key}"]`).forEach(el => el.classList.remove("on"));
      renderSide(); if (ready()) search(); else { S.results = []; render(); }
    };
    w.appendChild(b);
    w.appendChild(Object.assign(document.createElement("span"), { textContent: m.name || `Person ${i + 1}` }));
    row.appendChild(w);
  });
  const many = S.members.length > 1;
  $("gAll").parentElement.classList.toggle("hidden", !many);
  $("gHint").classList.toggle("hidden", !many);
  $("gHint").textContent = S.gmode === "all" ? "Photos where everyone appears together." : "Photos with at least one of them.";
}
function setGmode(g) {
  S.gmode = g;
  $("gAll").classList.toggle("on", g === "all"); $("gAny").classList.toggle("on", g === "any");
  $("gAll").setAttribute("aria-checked", g === "all"); $("gAny").setAttribute("aria-checked", g === "any");
  renderMembers(); search();
}
$("gAll").onclick = () => setGmode("all");
$("gAny").onclick = () => setGmode("any");
$("membersClear").onclick = () => { S.members = []; $("pickCard").classList.add("hidden"); renderSide(); S.results = []; render(); };
$("pickClose").onclick = () => $("pickCard").classList.add("hidden");

// ---- saved people
async function loadSaved() {
  try { S.saved = await api("/api/people"); } catch { S.saved = []; }
  renderSide();
}
function renderSaved() {
  const box = $("saved"); box.innerHTML = "";
  for (const p of S.saved) {
    const on = S.mode === "group" ? S.members.some(m => m.key === `saved${p.id}`) : S.personName === p.name && S.refs.length > 0;
    const a = document.createElement("div");
    a.className = "avatar" + (on ? " on" : "");
    a.innerHTML = `<button class="ph" title="${S.mode === "group" ? "Add to / remove from this search" : "Search for " + esc(p.name)}">` +
      (p.crop ? `<img src="${p.crop}" alt="">` : esc(p.name.slice(0, 1).toUpperCase())) + `</button>` +
      `<span class="nm" title="${esc(p.name)}">${esc(p.name)}</span>` +
      `<button class="del" title="Forget ${esc(p.name)}" aria-label="Forget ${esc(p.name)}">${icon("x")}</button>`;
    a.querySelector(".ph").onclick = () => useSaved(p);
    a.querySelector(".del").onclick = async () => {
      if (!await confirmDlg(`Forget "${p.name}"?`, "Removes this saved person from Glimpse. Your photos are not touched.", "Forget")) return;
      try { await api(`/api/people/${p.id}`, { method: "DELETE" }); toast(`Forgot "${p.name}"`); loadSaved(); } catch (e) { toastErr(e); }
    };
    box.appendChild(a);
  }
}
async function useSaved(p) {
  try {
    const r = await api(`/api/people/${p.id}/refs`);
    if (S.mode === "group") {
      const key = `saved${p.id}`, j = S.members.findIndex(m => m.key === key);
      if (j >= 0) S.members.splice(j, 1);
      else S.members.push({ refs: r.refs.map(x => x.emb), crop: r.refs[0]?.crop || p.crop, name: p.name, key });
      renderSide(); if (ready()) search(); else { S.results = []; render(); }
      return;
    }
    const old = { refs: S.refs, name: S.personName };
    S.refs = r.refs; S.personName = p.name; $("pickCard").classList.add("hidden");
    renderSide(); search();
    if (old.refs.length && old.name !== p.name)
      toast(`Now searching for ${p.name}`, { action: "Undo", onAction: () => { S.refs = old.refs; S.personName = old.name; renderSide(); search(); } });
  } catch (e) { toastErr(e); }
}

// ---- words
const EXAMPLES = ["beach", "sunset", "birthday cake", "stage", "mountains", "snow", "food", "temple", "night city", "dog"];
$("textChips").innerHTML = EXAMPLES.map(x => `<button type="button">${x}</button>`).join("");
qsa("#textChips button").forEach(b => b.onclick = () => { $("textQ").value = b.textContent; textSearch(); });
function textSearch() {
  S.textQ = $("textQ").value.trim();
  renderSide();
  if (S.textQ) search(); else { S.results = []; render(); }
}
$("textForm").onsubmit = (e) => { e.preventDefault(); textSearch(); };
$("textQ").addEventListener("search", () => { if (!$("textQ").value) textSearch(); });

// ---- place
function placeUpload(file) {
  S.placeFile = file; S.placeBox = null;
  if ($("placeImg").src.startsWith("blob:")) URL.revokeObjectURL($("placeImg").src);
  $("placeImg").src = URL.createObjectURL(file);
  $("placeBox").classList.add("hidden"); $("placeWhole").classList.add("hidden"); $("placeInfo").classList.add("hidden");
  renderSide(); search();
}
$("placeChange").onclick = () => $("file").click();
(() => {
  const q = $("placeQuery"), box = $("placeBox");
  let start = null;
  const frac = (e) => { const r = q.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  const draw = (a, b) => {
    const [x1, x2] = [a[0], b[0]].sort((u, v) => u - v), [y1, y2] = [a[1], b[1]].sort((u, v) => u - v);
    Object.assign(box.style, { left: x1 * 100 + "%", top: y1 * 100 + "%", width: (x2 - x1) * 100 + "%", height: (y2 - y1) * 100 + "%" });
    box.classList.remove("hidden"); return [x1, y1, x2, y2];
  };
  q.addEventListener("pointerdown", (e) => { e.preventDefault(); start = frac(e); });
  window.addEventListener("pointermove", (e) => { if (start) draw(start, frac(e)); });
  window.addEventListener("pointerup", (e) => {
    if (!start) return;
    const b = draw(start, frac(e)); start = null;
    if (b[2] - b[0] < 0.05 || b[3] - b[1] < 0.05) { if (!S.placeBox) box.classList.add("hidden"); else draw([S.placeBox[0], S.placeBox[1]], [S.placeBox[2], S.placeBox[3]]); return; }
    S.placeBox = b; $("placeWhole").classList.remove("hidden"); search();
  });
  $("placeWhole").onclick = () => { S.placeBox = null; box.classList.add("hidden"); $("placeWhole").classList.add("hidden"); search(); };
})();

// ---------------------------------------------------------------- refine slider
function setSlider() {
  const st = $("strict");
  if (ranked()) {
    st.min = 10; st.max = 500; st.step = 10; st.value = S.topN;
    $("refineTitle").textContent = "How many to show"; $("scaleL").textContent = "Fewer"; $("scaleR").textContent = "More";
  } else {
    st.min = 0.30; st.max = 0.70; st.step = 0.01; st.value = S.sure;
    $("refineTitle").textContent = "Strictness"; $("scaleL").textContent = "More results"; $("scaleR").textContent = "Only sure ones";
  }
  refineLabel();
}
function refineLabel() {
  if (ranked()) { $("refineVal").textContent = `Top ${S.topN}`; return; }
  const d = S.sure - (S.status?.sure_default ?? 0.5);
  $("refineVal").textContent = Math.abs(d) < 0.025 ? "Balanced (recommended)" : d < 0 ? "Looser" : "Stricter";
  $("refineVal").title = `Strong ≥ ${S.sure.toFixed(2)} · Possible ≥ ${Math.max(S.floor, S.sure - S.gap).toFixed(2)}`;
}
$("strict").addEventListener("input", () => {
  if (ranked()) S.topN = +$("strict").value; else S.sure = +$("strict").value;
  refineLabel(); S.limit = { A: CHUNK, B: CHUNK }; render();
});

// ---------------------------------------------------------------- filters
const F = () => ({ from: $("fFrom").value, to: $("fTo").value, folder: $("fFolder").value.trim().toLowerCase(), gps: $("fGps").checked });
function filtersOn() { const f = F(); return !!(f.from || f.to || f.folder || f.gps); }
function passFilters(r, f) {
  const d = (r.taken_at || "").slice(0, 10);
  if (f.from && (!d || d < f.from)) return false;
  if (f.to && (!d || d > f.to)) return false;
  if (f.folder && !r.path.toLowerCase().includes(f.folder)) return false;
  if (f.gps && !r.has_gps) return false;
  return true;
}
for (const id of ["fFrom", "fTo", "fFolder", "fGps"]) $(id).addEventListener("input", () => { S.limit = { A: CHUNK, B: CHUNK }; render(); });
function clearFilters() { $("fFrom").value = $("fTo").value = $("fFolder").value = ""; $("fGps").checked = false; render(); }
$("fClear").onclick = clearFilters;

// ---------------------------------------------------------------- search
async function search() {
  if (!ready()) return;
  const seq = ++S.searchSeq, mode = S.mode;
  S.searching = true;
  showLoading(mode);
  try {
    let r;
    if (mode === "person") r = await post("/api/search/person", { refs: S.refs.map(x => x.emb) });
    else if (mode === "group") r = await post("/api/search/group", { people: S.members.map(m => m.refs), mode: S.gmode });
    else if (mode === "text") r = await post("/api/search/text", { q: S.textQ });
    else {
      const fd = new FormData(); fd.append("file", S.placeFile);
      if (S.placeBox) fd.append("box", S.placeBox.join(","));
      r = await api("/api/search/place", { method: "POST", body: fd });
      $("placeInfo").textContent = r.query_has_gps
        ? "This photo has a GPS location, so photos taken nearby rank higher."
        : "No GPS location in this photo — matching on looks only.";
      $("placeInfo").classList.remove("hidden");
    }
    if (seq !== S.searchSeq) return;               // a newer search started
    S.warmed.add(mode === "group" ? "person" : mode);
    S.results = r.results; S.resultsMode = mode;
    S.searched = ranked() ? r.searched : r.searched_faces;
    S.info = `${ranked() ? plural(r.searched, "photo") : plural(r.searched_faces, "face")} compared in ${r.took_ms < 1000 ? r.took_ms + " ms" : (r.took_ms / 1000).toFixed(1) + " s"}`;
    S.selected = new Set([...S.selected].filter(id => r.results.some(x => x.id === id)));
    S.limit = { A: CHUNK, B: CHUNK };
    S.error = null;
  } catch (e) {
    if (seq !== S.searchSeq) return;
    S.results = []; S.error = friendly(e.message);
  } finally {
    if (seq === S.searchSeq) { S.searching = false; hideLoading(); render(); }
  }
}

let loadTimer = null;
function showLoading(mode) {
  $("loading").classList.remove("hidden");
  $("empty").classList.add("hidden"); $("bandA").classList.add("hidden"); $("bandB").classList.add("hidden");
  $("loadText").textContent = "Searching…";
  const key = mode === "group" ? "person" : mode;
  clearTimeout(loadTimer);
  if (!S.warmed.has(key) && (mode === "text" || mode === "place"))
    loadTimer = setTimeout(() => { $("loadText").textContent = "Searching… The first search loads the AI model, which takes a few seconds."; }, 1200);
  const sk = $("loading").querySelector(".skel");
  if (!sk.children.length) sk.innerHTML = "<div></div>".repeat(18);
}
function hideLoading() { clearTimeout(loadTimer); $("loading").classList.add("hidden"); }

// ---------------------------------------------------------------- results
function bands() {
  const f = F(), on = filtersOn();
  const all = on ? S.results.filter(r => passFilters(r, f)) : S.results;
  if (ranked()) return { all, A: all.slice(0, S.topN), B: [] };
  const maybeT = Math.max(S.floor, S.sure - S.gap);
  return { all, A: all.filter(r => r.score >= S.sure), B: all.filter(r => r.score < S.sure && r.score >= maybeT) };
}

function render() {
  if (S.searching) return;
  const has = ready() && S.resultsMode === S.mode && !S.error;
  const { all, A, B } = has ? bands() : { all: [], A: [], B: [] };
  S.items = new Map(S.results.map(r => [r.id, r]));
  S.order = [...A, ...B].map(r => r.id);
  S.allOff = S.results.length > 0 && !S.results.some(r => r.connected);

  const fOn = filtersOn();
  $("fCount").textContent = fOn ? "On" : ""; $("fCount").classList.toggle("hidden", !fOn);

  $("bandATitle").textContent = S.mode === "place" ? "Most similar places" : S.mode === "text" ? "Best matches" : "Strong matches";
  $("bandAN").textContent = fmtN(A.length); $("bandBN").textContent = fmtN(B.length);
  fillBand("A", A); fillBand("B", B);
  $("bandA").classList.toggle("hidden", !A.length);
  $("bandB").classList.toggle("hidden", !B.length);

  $("rbar").classList.toggle("hidden", !has || !S.results.length);
  $("selStrong").classList.toggle("hidden", ranked() || !A.length || !B.length);
  const shown = A.length + B.length;
  $("summary").innerHTML = `<b>${plural(shown, "photo")}</b>` +
    (fOn ? ` <span class="muted">(filters hide ${fmtN(S.results.length - all.length)})</span>` : "") +
    ` <span class="muted">· ${esc(S.info)}</span>` +
    (S.allOff ? `<br><span class="offnote">Photo drive not connected — you can browse previews; plug it in to open or copy the originals.</span>` : "");

  if (!has || !shown) renderEmpty({ all, fOn }); else $("empty").classList.add("hidden");
  $("refineCard").classList.toggle("hidden", !ready());
  updateSelbar();
}

function emptyHTML(ill, title, text, btn = "", warn = false) {
  return `<div class="ill ${warn ? "warn" : ""}">${icon(ill)}</div><h3>${title}</h3><p>${text}</p>${btn}`;
}
function renderEmpty({ all = [], fOn = false } = {}) {
  const e = $("empty"); e.classList.remove("hidden");
  const st = S.status, done = st?.photos?.done || 0;
  if (S.error) { e.innerHTML = emptyHTML("alert", "Search didn't work", esc(S.error), `<button class="btn" id="eRetry">Try again</button>`, true); $("eRetry").onclick = search; return; }
  if (st && !done) {
    e.innerHTML = emptyHTML("image", "No photos scanned yet",
      `Add a photo folder and scan it first. You can search while the scan runs.`, `<button class="btn primary" id="eLib">Go to Folders</button>`); $("eLib").onclick = () => setView("lib"); return;
  }
  if (!ready()) {
    const T = {
      person: ["user", "Find every photo of someone", "Drop a clear photo of their face on the left — or anywhere on this page. You can also paste one."],
      group: ["users", "Find people together", "Drop a group photo and tick the people you want, or click saved people."],
      place: ["place", "Find the same place", "Drop a photo of a building or place. Photos taken nearby rank higher when GPS is available."],
      text: ["text", "Search by words", "Type what's in the photo, like <i>birthday cake</i> or <i>snowy mountains</i>."],
    }[S.mode];
    e.innerHTML = emptyHTML(...T);
    if (ranked() && st && !st.steps[S.mode].models)
      e.innerHTML += `<p class="note warn">This search type's AI model isn't downloaded yet.</p>`;
    else if (ranked() && st && st.steps[S.mode].done < done)
      e.innerHTML += `<p class="note">${fmtN(st.steps[S.mode].done)} of ${fmtN(done)} photos are ready for this search. The rest are prepared during the scan.</p>`;
    return;
  }
  if (ranked() && !S.searched) {
    e.innerHTML = emptyHTML("alert", "Not ready yet", "No photos are prepared for this search type yet. They are prepared during the scan (Folders page) — about a minute per thousand photos.", "", true); return;
  }
  if (fOn && S.results.length && !all.length) {
    e.innerHTML = emptyHTML("filter", "Filters hide every result", `${plural(S.results.length, "photo")} matched, but none pass your filters.`,
      `<button class="btn" id="eClearF">Clear filters</button>`);
    $("eClearF").onclick = clearFilters; return;
  }
  if (!ranked() && S.results.length) {
    e.innerHTML = emptyHTML("search", "No matches at this strictness", "Try a looser setting, or add another photo of the person.",
      `<button class="btn" id="eLoosen">Show more results</button>`);
    $("eLoosen").onclick = () => { S.sure = Math.max(0.3, S.sure - 0.1); setSlider(); render(); }; return;
  }
  e.innerHTML = emptyHTML("search", "No matches found",
    S.mode === "group" && S.gmode === "all" && S.members.length > 1 ? "No photos show all of them together. Try <b>Any of them</b>." :
    S.mode === "text" ? "Try different or simpler words." : "Try another photo.");
}

function fillBand(k, items) {
  const grid = $("grid" + k), lim = S.limit[k];
  grid.innerHTML = "";
  const frag = document.createDocumentFragment();
  for (const r of items.slice(0, lim)) frag.appendChild(tile(r, k));
  grid.appendChild(frag);
  const more = $("more" + k), left = items.length - lim;
  more.classList.toggle("hidden", left <= 0);
  if (left > 0) { more.textContent = `Show ${fmtN(Math.min(CHUNK, left))} more (${fmtN(left)} left)`;
    more.onclick = () => { S.limit[k] += CHUNK; render(); }; }
}

function matchWord(r, band) {
  if (S.resultsMode === "place") return r.distance_m != null ? fmtDist(r.distance_m) : "";
  if (S.resultsMode === "text") return "";
  return band === "A" ? "Strong match" : "Possible match";
}
function tile(r, band) {
  const t = document.createElement("div");
  t.className = "tile" + (S.selected.has(r.id) ? " sel" : ""); t.dataset.id = r.id;
  const lines = [r.path, fmtDate(r.taken_at)];
  const mw = matchWord(r, band); if (mw) lines.push(mw);
  if (r.per_person) lines.push(r.per_person.map((s, i) => `${S.members[i]?.name || "Person " + (i + 1)}: ${s == null ? "not in photo" : "found"}`).join(", "));
  t.title = lines.filter(Boolean).join("\n");
  t.innerHTML = `<img loading="lazy" decoding="async" src="/thumb/${r.id}?v=${r.v || ""}" alt="">` +
    `<button class="chk" aria-label="Select">${icon("check")}</button>` +
    (ranked() ? "" : `<span class="score">${(r.score * 100).toFixed(0)}%</span>`) +
    (r.connected || S.allOff ? "" : `<span class="tag" title="Plug in the photo drive to open or copy this photo">Drive off</span>`);
  t.querySelector(".chk").onclick = (e) => { e.stopPropagation(); clickSelect(r.id, e.shiftKey); };
  t.onclick = (e) => {
    if (e.shiftKey || e.ctrlKey || e.metaKey || S.selected.size) clickSelect(r.id, e.shiftKey);
    else openViewer(r.id, S.order, S.items);
  };
  return t;
}

// ---------------------------------------------------------------- selection
function clickSelect(id, range) {
  if (range && S.anchor != null && S.order.includes(S.anchor)) {
    const a = S.order.indexOf(S.anchor), b = S.order.indexOf(id);
    const [lo, hi] = a < b ? [a, b] : [b, a];
    for (const x of S.order.slice(lo, hi + 1)) S.selected.add(x);
  } else {
    S.selected.has(id) ? S.selected.delete(id) : S.selected.add(id);
  }
  S.anchor = id;
  syncTiles(); updateSelbar();
}
function syncTiles() { qsa("#results .tile").forEach(t => t.classList.toggle("sel", S.selected.has(+t.dataset.id))); }
function setSel(ids) { S.selected = new Set(ids); syncTiles(); updateSelbar(); }
function clearSelection(silent) { S.selected.clear(); S.anchor = null; if (!silent) syncTiles(); updateSelbar(); }
function updateSelbar() {
  const n = S.selected.size, show = n > 0 && S.view === "search";
  $("selbar").classList.toggle("hidden", !show);
  $("results").classList.toggle("selecting", n > 0);
  if (!show) return;
  const shown = S.order.length;
  $("selText").innerHTML = `${plural(n, "photo")} selected` +
    (n < shown ? ` <button class="link" id="selAllBar">Select all ${fmtN(shown)}</button>` : "");
  $("selAllBar")?.addEventListener("click", () => setSel(S.order));
}
$("selClear").onclick = () => clearSelection();
$("selAll").onclick = () => setSel(S.order);
$("selStrong").onclick = () => setSel(bands().A.map(r => r.id));

// ---------------------------------------------------------------- viewer
async function openViewer(id, list, items) {
  S.viewerList = list; S.viewerItems = items; S.vIndex = list.indexOf(id);
  showOverlay("viewer");
  const r = items.get(id) || {};
  const img = $("vImg");
  img.src = `/thumb/${id}?v=${r.v || ""}`;
  $("vPrev").disabled = S.vIndex <= 0; $("vNext").disabled = S.vIndex >= list.length - 1;
  $("vCount").textContent = list.length > 1 ? `${S.vIndex + 1} of ${fmtN(list.length)}` : "";
  const inSearch = S.view === "search";
  const band = inSearch && !ranked() ? (r.score >= S.sure ? "A" : "B") : null;
  $("vBadge").className = "badge " + (band === "A" ? "strong" : band === "B" ? "possible" : "");
  $("vBadge").textContent = band ? matchWord(r, band) : "";
  $("vYes").classList.toggle("hidden", !(inSearch && S.mode === "person" && S.resultsMode === "person"));
  $("vSel").classList.toggle("hidden", !inSearch);
  syncViewerSel();
  $("vDate").textContent = fmtDate(r.taken_at, true) || "Unknown date";
  $("vMeta").innerHTML = ""; $("vWarn").classList.add("hidden");
  let info;
  try { info = await api(`/api/photo/${id}`); } catch (e) { toastErr(e); return; }
  if (S.viewerList[S.vIndex] !== id) return;
  S.vInfo = info;
  const parts = info.rel_path.split(/[\\/]/), file = parts.pop();
  const rows = [
    ["File", esc(file)],
    ["Folder", esc(parts.join("\\") || "\\")],
    info.camera && ["Camera", esc(info.camera)],
    info.width && ["Size", `${info.width} × ${info.height}${r.size_bytes ? " · " + fmtSize(r.size_bytes) : ""}`],
    ["Faces", fmtN(info.n_faces)],
    info.gps && ["Location", `${info.gps[0].toFixed(5)}, ${info.gps[1].toFixed(5)}`],
    r.distance_m != null && ["Distance", fmtDist(r.distance_m)],
    r.per_person && ["People", r.per_person.map((s, i) => `${esc(S.members[i]?.name || "Person " + (i + 1))}: ${s == null ? "not found" : "found"}`).join("<br>")],
  ].filter(Boolean);
  $("vMeta").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
  $("vFolder").disabled = !info.connected;
  $("vCopyPath").disabled = !info.full_path;
  if (!info.connected) {
    $("vWarn").textContent = "The photo drive isn't connected, so you're seeing a small preview. Plug it in to see the full photo, open its folder or copy it.";
    $("vWarn").classList.remove("hidden");
  } else {
    const full = new Image();
    full.onload = () => { if (S.viewerList[S.vIndex] === id) img.src = full.src; };
    full.onerror = () => { if (S.viewerList[S.vIndex] === id) { $("vWarn").textContent = "Couldn't open the original file (it may have been moved)."; $("vWarn").classList.remove("hidden"); } };
    full.src = `/photo/${id}`;
  }
}
function syncViewerSel() {
  const id = S.viewerList[S.vIndex], on = S.selected.has(id);
  $("vSel").classList.toggle("on", on);
  $("vSel").querySelector("span").textContent = on ? "Selected" : "Select";
}
function closeViewer() { hideOverlay("viewer"); $("vImg").src = ""; }
function stepViewer(d) { const i = S.vIndex + d; if (i >= 0 && i < S.viewerList.length) openViewer(S.viewerList[i], S.viewerList, S.viewerItems); }
$("vClose").onclick = closeViewer;
$("viewer").addEventListener("click", (e) => { if (e.target.classList.contains("vstage")) closeViewer(); });
$("vPrev").onclick = () => stepViewer(-1);
$("vNext").onclick = () => stepViewer(1);
$("vSel").onclick = () => { const id = S.viewerList[S.vIndex]; S.selected.has(id) ? S.selected.delete(id) : S.selected.add(id); S.anchor = id; syncViewerSel(); syncTiles(); updateSelbar(); };
$("vFolder").onclick = () => post(`/api/open-folder/${S.viewerList[S.vIndex]}`, {}).then(() => toast("Opened in File Explorer")).catch(toastErr);
$("vCopyPath").onclick = async () => {
  try { await navigator.clipboard.writeText(S.vInfo.full_path); toast("File path copied"); }
  catch { toast(S.vInfo.full_path, { ms: 8000 }); }
};
$("vYes").onclick = async () => {
  const id = S.viewerList[S.vIndex];
  try {
    const f = await post("/api/face-of", { photo_id: id, refs: S.refs.map(x => x.emb) });
    S.refs.push({ emb: f.emb, crop: f.crop });
    renderSide(); search();
    toast("Added — results will include more photos like this one", { action: "Undo", onAction: () => { S.refs.pop(); renderSide(); search(); } });
    stepViewer(1);
  } catch (e) { toastErr(e); }
};

// ---------------------------------------------------------------- copy
$("copyBtn").onclick = () => {
  const ids = [...S.selected];
  $("copyN").textContent = fmtN(ids.length);
  $("copyForm").classList.remove("hidden"); $("copyDone").classList.add("hidden");
  $("copyErr").classList.add("hidden");
  $("copyDest").value = localStorage.getItem("pf_dest") || "";
  $("keepStruct").checked = localStorage.getItem("pf_keep") === "1";
  const off = ids.filter(id => S.items.get(id) && !S.items.get(id).connected).length;
  $("copyWarn").textContent = off ? `${plural(off, "photo")} ${off === 1 ? "is" : "are"} on a drive that isn't connected and will be skipped. Plug it in first to copy everything.` : "";
  $("copyWarn").classList.toggle("hidden", !off);
  $("copyGo").disabled = false; $("copyGo").textContent = `Copy ${plural(ids.length, "photo")}`;
  showOverlay("copyDlg");
  ($("copyDest").value ? $("copyGo") : $("copyDest")).focus();
};
$("copyCancel").onclick = () => hideOverlay("copyDlg");
$("copyClose").onclick = () => { hideOverlay("copyDlg"); };
$("browse").onclick = async () => {
  $("browse").disabled = true;
  try { const r = await post("/api/pick-folder", {}); if (r.folder) $("copyDest").value = r.folder; }
  catch (e) { toastErr(e); }
  finally { $("browse").disabled = false; }
};
$("copyDest").addEventListener("keydown", (e) => { if (e.key === "Enter") $("copyGo").click(); });
$("copyGo").onclick = async () => {
  const dest = $("copyDest").value.trim();
  if (!dest) { $("copyErr").textContent = "Choose a destination folder first."; $("copyErr").classList.remove("hidden"); $("copyDest").focus(); return; }
  $("copyErr").classList.add("hidden");
  $("copyGo").disabled = true; $("copyGo").innerHTML = `<span class="spin"></span>Copying…`;
  try {
    const r = await post("/api/copy", { ids: [...S.selected], dest, keep_structure: $("keepStruct").checked });
    localStorage.setItem("pf_dest", dest); localStorage.setItem("pf_keep", $("keepStruct").checked ? "1" : "0");
    const ok = r.copied.length, bad = r.failed.length;
    $("copyDone").querySelector(".okicon").classList.toggle("warn", !ok);
    $("copyDoneTitle").textContent = ok ? `Copied ${plural(ok, "photo")}` : "Nothing was copied";
    $("copyDoneSub").textContent = `To ${r.dest}`;
    $("copyFails").classList.toggle("hidden", !bad);
    if (bad) {
      $("copyFails").querySelector("summary").textContent = `${plural(bad, "photo")} could not be copied`;
      $("copyFails").querySelector("ul").innerHTML = r.failed.map(f => `<li>${esc(S.items.get(f.id)?.path || "#" + f.id)} — ${esc(f.error)}</li>`).join("");
    }
    $("copyOpen").onclick = () => post("/api/open-path", { path: r.dest }).catch(toastErr);
    $("copyForm").classList.add("hidden"); $("copyDone").classList.remove("hidden");
    $("copyClose").focus();
    if (ok) clearSelection();
  } catch (e) {
    $("copyErr").textContent = e.message; $("copyErr").classList.remove("hidden");
  } finally {
    $("copyGo").disabled = false; $("copyGo").textContent = `Copy ${plural(S.selected.size, "photo")}`;
  }
};

// ---------------------------------------------------------------- People view
let clusterCache = null;
async function loadClusters() {
  const grid = $("peopleGrid");
  if (!clusterCache) grid.innerHTML = `<p class="loadnote"><span class="spin"></span>Loading people…</p>`;
  try { clusterCache = await api("/api/clusters"); } catch (e) { toastErr(e); return; }
  renderClusters();
}
function renderClusters() {
  const r = clusterCache; if (!r) return;
  const byName = new Map(), unnamed = [];
  for (const c of r.clusters) {
    if (c.name) {
      const g = byName.get(c.name) || { name: c.name, ids: [], n_photos: 0, size: 0, cover: c.cover_face_id };
      g.ids.push(c.id); g.n_photos += c.n_photos; g.size += c.size; byName.set(c.name, g);
    } else unnamed.push({ name: "", ids: [c.id], n_photos: c.n_photos, size: c.size, cover: c.cover_face_id });
  }
  const small = $("pSmall").checked, q = $("pFind").value.trim().toLowerCase();
  let cards = [...byName.values(), ...unnamed.filter(c => small || c.n_photos >= 3)];
  if (q) cards = cards.filter(c => c.name.toLowerCase().includes(q));
  const grouped = r.clusters.reduce((a, c) => a + c.size, 0);
  $("peopleSummary").innerHTML = r.clusters.length
    ? `${plural(byName.size, "named person", "named people")} · ${plural(unnamed.length, "unnamed group")} · ${fmtN(grouped)} of ${fmtN(r.faces_total)} faces grouped.` +
      ` Click a face to see all their photos; type a name to save them for searches.`
    : "Faces grouped automatically. Give a group a name to find them by name later.";
  if (r.grouping?.running) $("peopleSummary").innerHTML += ` <b>Grouping…</b>`;
  const grid = $("peopleGrid"); grid.innerHTML = "";
  const empty = $("peopleEmpty");
  empty.classList.toggle("hidden", cards.length > 0);
  if (!cards.length) {
    empty.innerHTML = q ? emptyHTML("search", "No one by that name", "Names come from the People page or from saved people.")
      : r.faces_total ? emptyHTML("users", "Faces aren't grouped yet", "Press Update groups to sort faces into people. It takes a minute or two for many photos.",
          `<button class="btn primary" id="eGroup">${icon("refresh")}Update groups</button>`)
      : emptyHTML("users", "No faces yet", "Faces appear here after you scan your photos (Folders page).");
    $("eGroup")?.addEventListener("click", regroup);
    return;
  }
  const frag = document.createDocumentFragment();
  for (const c of cards) {
    const d = document.createElement("div"); d.className = "pcard";
    d.innerHTML = `<button class="ph" title="Show all photos of ${esc(c.name || "this person")}"><img loading="lazy" src="/facethumb/${c.cover}" alt=""></button>` +
      `<input placeholder="Add a name" value="${esc(c.name)}" aria-label="Name"><small>${plural(c.n_photos, "photo")}</small>`;
    d.querySelector(".ph").onclick = () => openCluster(c.ids[0], c.name);
    const inp = d.querySelector("input");
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") inp.blur(); if (e.key === "Escape") { inp.value = c.name; inp.blur(); } });
    inp.addEventListener("change", async () => {
      const name = inp.value.trim() || null;
      try {
        for (const id of c.ids) await post(`/api/clusters/${id}/name`, { name });
        toast(name ? (byName.has(name) && name !== c.name ? `Merged into "${name}"` : `Named "${name}" — also saved for searches`) : "Name removed");
        loadClusters(); loadSaved();
      } catch (e) { toastErr(e); }
    });
    frag.appendChild(d);
  }
  grid.appendChild(frag);
}
$("pSmall").onchange = renderClusters;
$("pFind").addEventListener("input", renderClusters);
async function regroup() {
  const b = $("pRegroup");
  try {
    const r = await post("/api/group-faces", {});
    toast(r.started ? "Grouping faces… this can take a few minutes with many photos." : "Already grouping.");
    b.disabled = true; b.innerHTML = `<span class="spin"></span>Grouping…`;
    const poll = setInterval(async () => {
      const st = await api("/api/update-status").catch(() => null);
      if (!st || st.grouping.running) return;
      clearInterval(poll);
      b.disabled = false; b.innerHTML = `${icon("refresh")}Update groups`;
      if (S.view === "people") loadClusters();
      const l = st.grouping.last;
      if (l) toast(l.error ? "Grouping failed: " + l.error : `Found ${plural(l.people, "person", "people")}`, { err: !!l.error });
    }, 2000);
  } catch (e) { toastErr(e); }
}
$("pRegroup").onclick = regroup;
async function openCluster(id, name) {
  try {
    const r = await api(`/api/clusters/${id}/refs`);
    setView("search"); S.refs = r.refs; S.personName = name || ""; setMode("person");
  } catch (e) { toastErr(e); }
}

// ---------------------------------------------------------------- Duplicates view
let dupTimer = null;
const dupLabel = () => +$("dupNear").value >= 1 ? "Exact copies only" : +$("dupNear").value >= 0.97 ? "Nearly identical" : +$("dupNear").value >= 0.92 ? "Very similar" : "Similar";
$("dupNear").addEventListener("input", () => { $("dupNearVal").textContent = dupLabel(); clearTimeout(dupTimer); dupTimer = setTimeout(loadDups, 350); });
async function loadDups() {
  $("dupNearVal").textContent = dupLabel();
  $("dupSummary").innerHTML = `<span class="loadnote"><span class="spin"></span>Looking for duplicates…</span>`;
  let r;
  try { r = await api(`/api/duplicates?near=${$("dupNear").value}`); } catch (e) { $("dupSummary").textContent = ""; toastErr(e); return; }
  const nEx = r.groups.filter(g => g.kind === "exact").length;
  const extra = r.groups.reduce((a, g) => a + g.photos.length - 1, 0);
  $("dupSummary").innerHTML = r.groups.length
    ? `<b>${plural(r.groups.length, "group")}</b> · ${fmtN(nEx)} exact, ${fmtN(r.groups.length - nEx)} similar · ${plural(extra, "extra copy", "extra copies")}`
    : "";
  const list = $("dupList"); list.innerHTML = "";
  if (!r.groups.length) {
    list.innerHTML = `<div class="empty">${emptyHTML("dup", "No duplicates at this setting", "Move the slider left to include more loosely similar photos.")}</div>`;
    return;
  }
  const anyOn = r.groups.some(g => g.photos.some(p => p.connected));
  if (!anyOn) $("dupSummary").innerHTML += `<br><span class="offnote">Photo drive not connected — previews only.</span>`;
  const frag = document.createDocumentFragment();
  for (const g of r.groups) {
    const box = document.createElement("div"); box.className = "dgroup";
    box.innerHTML = `<h3><span class="badge ${g.kind === "exact" ? "exact" : "similar"}">${g.kind === "exact" ? "Exact copies" : "Similar"}</span>${plural(g.photos.length, "photo")}</h3><div class="dphotos"></div>`;
    const row = box.querySelector(".dphotos");
    const ids = g.photos.map(x => x.id), items = new Map(g.photos.map(x => [x.id, x]));
    for (const p of g.photos) {
      const d = document.createElement("div"); d.className = "dphoto";
      d.innerHTML = `<div class="tile"><img loading="lazy" src="/thumb/${p.id}?v=${p.v || ""}" alt="">${p.connected || !anyOn ? "" : `<span class="tag">Drive off</span>`}</div>` +
        `<div class="p" title="${esc(p.path)}">${esc(p.path)}</div>` +
        `<div>${[fmtSize(p.size_bytes), p.width ? p.width + "×" + p.height : "", fmtDate(p.taken_at)].filter(Boolean).join(" · ")}</div>`;
      d.querySelector(".tile").onclick = () => openViewer(p.id, ids, items);
      row.appendChild(d);
    }
    frag.appendChild(box);
  }
  list.appendChild(frag);
}

// ---------------------------------------------------------------- keyboard
document.addEventListener("keydown", (e) => {
  // Esc closes the topmost thing
  if (e.key === "Escape") {
    if (!$("confirmDlg").classList.contains("hidden")) { $("confirmDlg")._cancel?.(); return; }
    if (!$("copyDlg").classList.contains("hidden")) { hideOverlay("copyDlg"); return; }
    if (!$("helpDlg").classList.contains("hidden")) { hideOverlay("helpDlg"); return; }
    if (!$("viewer").classList.contains("hidden")) { closeViewer(); return; }
    if (!$("statusPop").classList.contains("hidden")) { $("statusPop").classList.add("hidden"); return; }
    if (isTyping(e)) { e.target.blur(); return; }
    if (S.selected.size) { clearSelection(); return; }
    if (!$("pickCard").classList.contains("hidden")) $("pickCard").classList.add("hidden");
    return;
  }
  if (!$("viewer").classList.contains("hidden")) {
    if (e.key === "ArrowRight") stepViewer(1);
    else if (e.key === "ArrowLeft") stepViewer(-1);
    else if (e.key === " " && !$("vSel").classList.contains("hidden")) { e.preventDefault(); $("vSel").click(); }
    return;
  }
  if (openOverlays().length || isTyping(e) || e.altKey) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && S.view === "search" && S.order.length) { e.preventDefault(); setSel(S.order); return; }
  if (e.ctrlKey || e.metaKey) return;
  if (e.key === "?") { showOverlay("helpDlg"); return; }
  if (e.key === "/") { e.preventDefault(); if (S.view !== "search") setView("search"); setMode("text", { focus: true }); return; }
  if (S.view === "search" && /^[1-4]$/.test(e.key)) setMode(MODES[+e.key - 1], { focus: true });
});

// ---------------------------------------------------------------- start
setMode("person");
loadStatus().then(() => render());
loadSaved();
pollUpdate();
