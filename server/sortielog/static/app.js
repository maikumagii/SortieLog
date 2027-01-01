"use strict";
// SortieLog site: your runs first, the monster data behind them second.
const $ = (id) => document.getElementById(id);
const view = $("view");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v, digits = 0) => (v == null ? "?" : Number(v).toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits }));
const store = {
  get(key) { try { return JSON.parse(localStorage.getItem(key)); } catch (e) { return null; } },
  set(key, value) { try { value == null ? localStorage.removeItem(key) : localStorage.setItem(key, JSON.stringify(value)); } catch (e) {} },
};
async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail = "";
    try { detail = (await response.json()).detail || ""; } catch (e) {}
    throw Object.assign(new Error(detail || `${response.status}`), { status: response.status, detail });
  }
  return response.json();
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

// Who is signed in. With accounts off on the server this stays empty and the site works as before.
let account = { loaded: false, accounts: false, account: null, characters: [], sees_all: false, has_key: false, signup: "closed" };
let freshKey = null;   // a key just made: shown once, on the account page
async function loadAccount() {
  try { account = Object.assign({ loaded: true }, await api("api/me")); } catch (e) { account.loaded = true; }
  return account;
}

// ---------------------------------------------------------------- shell
let me = store.get("slog-player");       // { uploader, player }
let timers = [];
let renderToken = 0;
function every(ms, fn) { timers.push(setInterval(fn, ms)); }

function setTheme(light) {
  if (light) document.documentElement.dataset.theme = "light"; else delete document.documentElement.dataset.theme;
  themeLabel(light);
  try { localStorage.setItem("slog-theme", light ? "light" : "dark"); } catch (e) {}
}
// The button names the theme it switches to, with its icon.
function themeLabel(light) { $("theme-icon").textContent = light ? "☾" : "☀"; $("theme-word").textContent = light ? "Dark" : "Light"; }
$("theme").onclick = () => setTheme(document.documentElement.dataset.theme !== "light");
themeLabel(document.documentElement.dataset.theme === "light");

// The bar has one place for you: a menu button with your character (or your account name until you
// pick one). It opens a dropdown to switch characters, reach your key and password, or sign out.
// A plain "Sign In" link stands in for it when accounts are on and nobody is signed in.
function showAccount() {
  const link = $("acct");
  link.hidden = !account.accounts || !!account.account;
  link.textContent = "Sign In";
}
function showWho() {
  const button = $("who");
  const label = me ? me.player : account.account;
  button.hidden = !label || (account.accounts && !account.account);
  if (label) button.innerHTML = `<span class="avatar small">${esc(label[0] || "?")}</span>${esc(label)} <span class="small caret" aria-hidden="true">▾</span>`;
  button.title = account.account ? `Signed in as ${account.account}` : "Switch character";
  if (button.hidden) closeMenu();
}
function closeMenu() {
  $("menu").hidden = true;
  $("who").setAttribute("aria-expanded", "false");
}
// The character list the menu last saw, so it opens at once; it's refreshed each time it opens.
// (The list can take seconds while new hits are arriving on a small server.)
let knownPlayers = null;
function drawMenu(players) {
  const menu = $("menu");
  const at = [...menu.querySelectorAll(".menu-item")].indexOf(document.activeElement);
  const current = (p) => me && p.uploader === me.uploader && p.player === me.player;
  const runs = (p) => (p.runs == null ? "" : `<span class="muted small"> · ${p.runs} run${p.runs === 1 ? "" : "s"}</span>`);
  menu.innerHTML = `${account.account ? `<div class="menu-head"><span class="muted small">Signed in as</span><strong>${esc(account.account)}</strong></div>` : ""}
    ${players.length ? `<div class="menu-label">${account.account && !account.sees_all ? "Your Characters" : "Characters"}</div>` : ""}
    ${players.map((p, i) => `<button class="menu-item" role="menuitemradio" aria-checked="${current(p)}" data-i="${i}">
      <span class="avatar small">${esc(p.player[0] || "?")}</span><span class="grow">${esc(p.player)}${runs(p)}</span>
      ${current(p) ? '<span class="tick-mark" aria-hidden="true">✓</span>' : ""}</button>`).join("")}
    <a class="menu-item" role="menuitem" href="#/setup"><span class="avatar small plus">+</span><span class="grow">Add a Character</span></a>
    ${account.account ? `<div class="menu-sep"></div>
    <a class="menu-item" role="menuitem" href="#/account"><span class="grow">Account, Key &amp; Characters</span></a>
    <button class="menu-item" role="menuitem" data-out><span class="grow">Sign Out</span></button>` : ""}`;
  menu.querySelectorAll("button[data-i]").forEach((b) => (b.onclick = () => { closeMenu(); location.hash = "#/"; pick(players[Number(b.dataset.i)]); }));
  menu.querySelectorAll("a.menu-item").forEach((a) => (a.onclick = closeMenu));
  const out = menu.querySelector("[data-out]");
  if (out) out.onclick = () => { closeMenu(); signOut(); };
  const items = [...menu.querySelectorAll(".menu-item")];
  return at >= 0 ? items[at] : null;   // where the keyboard was, after a redraw
}
function openMenu() {
  const menu = $("menu");
  // Until the list comes back: the one from last time, or your account's characters.
  const mine = account.account ? account.characters.map((player) => ({ uploader: account.account, player, runs: null })) : [];
  const meantime = knownPlayers || (mine.length ? mine : me ? [Object.assign({ runs: null }, me)] : []);
  drawMenu(meantime);
  menu.hidden = false;
  $("who").setAttribute("aria-expanded", "true");
  const first = menu.querySelector('[aria-checked="true"]') || menu.querySelector(".menu-item");
  if (first) first.focus();
  api("api/players").then((players) => {
    knownPlayers = players;
    if (!menu.hidden) { const focus = drawMenu(players); if (focus) focus.focus(); }
  }).catch(() => {});
}
$("who").onclick = (e) => { e.stopPropagation(); $("menu").hidden ? openMenu() : closeMenu(); };
document.addEventListener("click", (e) => { if (!$("menu").hidden && !e.target.closest(".menuwrap")) closeMenu(); });
document.addEventListener("keydown", (e) => {
  if ($("menu").hidden) return;
  if (e.key === "Escape") { closeMenu(); $("who").focus(); return; }
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  const items = [...$("menu").querySelectorAll(".menu-item")];
  const at = items.indexOf(document.activeElement);
  items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
  e.preventDefault();
});
// Signing out needs no answer from /api/me: once the cookie is gone you're nobody, so the page
// switches straight to the sign-in form, with a line saying it worked.
async function signOut() {
  const button = $("who"), page = $("a-out");
  button.innerHTML = `<span class="spin" aria-hidden="true"></span>Signing Out…`;
  button.disabled = true;
  if (page) { page.disabled = true; page.innerHTML = `<span class="spin" aria-hidden="true"></span>Signing Out…`; }
  try { await post("api/account/signout"); } catch (e) {}
  freshKey = null; me = null; knownPlayers = null; store.set("slog-player", null);
  account = Object.assign({}, account, { account: null, characters: [], sees_all: false, has_key: false });
  button.disabled = false;
  signedOutNote = true;
  go("#/");
}
let signedOutNote = false;   // shown once on the sign-in page after signing out

// Lock a form while its request is out (null unlocks it). The submit button shows a spinner and what's happening.
function busy(form, label) {
  const on = label != null;
  form.setAttribute("aria-busy", on);
  form.querySelectorAll("input, button, select, textarea").forEach((el) => (el.disabled = on));
  const button = form.querySelector('button[type="submit"]');
  if (!button) return;
  if (on) { button.dataset.label = button.textContent; button.innerHTML = `<span class="spin" aria-hidden="true"></span>${esc(label)}`; }
  else if (button.dataset.label) button.textContent = button.dataset.label;
}
// Go to a page and draw it once (setting the hash alone draws it, unless it's already there).
function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

// The engine's bar under the top bar: what it's working on, how far along, and the time left.
// Asked every 2 s while something's running and every 15 s otherwise; a page that gets news of
// a job (showFit) asks straight away.
let jobsTimer = null;
function etaText(seconds) {
  if (seconds == null) return "";
  if (seconds < 10) return "a few seconds left";
  if (seconds < 90) return `about ${Math.max(Math.round(seconds / 5) * 5, 10)} s left`;
  if (seconds < 5400) return `about ${Math.round(seconds / 60)} min left`;
  return `about ${(seconds / 3600).toFixed(1)} h left`;
}
// One line for a job's progress: a bar, then what it's doing, how far, and the time left.
function progressLine(b, what) {
  const waiting = b.state === "queued" || b.state === "loading";   // loading: the page is still asking
  const words = [what || (b.stage ? b.stage[0].toUpperCase() + b.stage.slice(1) : waiting ? "Waiting its turn" : "Starting"),
    b.state === "loading" ? "" : waiting ? (b.ahead ? `${b.ahead} job${b.ahead === 1 ? "" : "s"} ahead` : "next up") : `${Math.round((b.fraction || 0) * 100)}%`,
    etaText(b.eta)].filter(Boolean).join(" · ");
  return `<div class="jobline" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round((b.fraction || 0) * 100)}">
    <div class="track"><div class="fill${waiting ? " waiting" : ""}" style="width:${Math.round((b.fraction || 0) * 100)}%"></div></div>
    <span class="muted small">${esc(words)}</span></div>`;
}
async function pollJobs() {
  clearTimeout(jobsTimer);
  jobsAsked = Date.now();
  let jobs = [];
  try { jobs = (await api("api/jobs")).jobs; } catch (e) {}
  const running = jobs.filter((j) => j.state === "running");
  // Yours first, then what a page is waiting on, then the monster estimates, then the rest.
  const shown = running.find((j) => j.mine) || running.find((j) => j.lane === "now") || running.find((j) => j.kind === "fit") || running[0];
  $("fitbar").hidden = !shown;
  if (shown) {
    $("fitfill").style.width = `${Math.round((shown.fraction || 0) * 100)}%`;
    const what = shown.mine && shown.target ? `Building your report: ${shown.target}` : shown.label + (shown.stage ? `: ${shown.stage}` : "");
    const more = jobs.length - 1;
    $("fittext").textContent = [what, `${Math.round((shown.fraction || 0) * 100)}%`, etaText(shown.eta),
      more > 0 ? `${more} more job${more === 1 ? "" : "s"}` : "", shown.kind === "fit" ? "Everything below is the last result until it finishes." : ""]
      .filter(Boolean).join(" · ");
  }
  jobsTimer = setTimeout(pollJobs, shown && !document.hidden ? 2000 : 15000);
}
let jobsAsked = 0;
function showFit() { if (Date.now() - jobsAsked > 1500) pollJobs(); }   // several cards may say so at once

function when(t) {
  const d = new Date(t * 1000);
  return { day: d.getDate(), month: d.toLocaleDateString(undefined, { month: "short" }), weekday: d.toLocaleDateString(undefined, { weekday: "short" }),
           time: d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }),
           full: d.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }) };
}
function duration(seconds) {
  const m = Math.max(Math.round(seconds / 60), 1);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
}
function ago(seconds) {
  if (seconds < 90) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} minutes ago`;
  if (seconds < 86400 * 2) { const hours = Math.round(seconds / 3600); return hours === 1 ? "1 hour ago" : `${hours} hours ago`; }
  return `${Math.round(seconds / 86400)} days ago`;
}
async function copy(text, button) {
  try { await navigator.clipboard.writeText(text); }
  catch (e) {
    const area = document.createElement("textarea");
    area.value = text; document.body.appendChild(area); area.select();
    try { document.execCommand("copy"); } catch (err) {}
    area.remove();
  }
  if (button) { const old = button.textContent; button.textContent = "✓ Copied"; setTimeout(() => (button.textContent = old), 1500); }
}
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-copy]");
  if (button) copy(button.dataset.copy, button);
});

// ---------------------------------------------------------------- home
const seenRuns = {};   // runs already listed, so a run page can show its header before its report arrives

async function home(token) {
  if (account.accounts && !account.account) return signInPage(token);
  let players;
  try { players = knownPlayers = await api("api/players"); }
  catch (e) { view.innerHTML = `<div class="empty">Couldn't reach the server. It'll retry when you reload.</div>`; return; }
  if (token !== renderToken) return;
  if (!players.length) return account.account ? noCharactersYet() : welcome();
  if (me && !players.some((p) => p.uploader === me.uploader && p.player === me.player)) me = null;
  if (!me && players.length === 1) pick(players[0], false);
  if (!me) return chooser(players);
  showWho();
  view.innerHTML = `<div id="live"></div><div class="row"><h1>${esc(me.player)}'s Runs</h1><span class="spacer"></span><span class="row" id="runs-tools"></span></div>
    <p class="muted">Each run is checked against what's known about the monsters you fought.</p>
    <div class="list rise" id="runs"><div class="empty">Loading…</div></div>`;
  let runs = (await api(`api/runs?uploader=${encodeURIComponent(me.uploader)}`)).filter((r) => r.player === me.player);
  if (token !== renderToken) return;
  runs.forEach((r) => (seenRuns[r.slug] = r));
  const list = () => {
    $("runs").innerHTML = runs.map((run, i) => runCard(run, i)).join("") || `<div class="empty">No runs yet. Load the addon and fight something.</div>`;
    $("runs-tools").innerHTML = runs.length && ownRuns(me.uploader) ? `<button class="button small" id="runs-pick">Delete Runs…</button>` : "";
    if ($("runs-pick")) $("runs-pick").onclick = () => pickRuns(runs, list);
    if (runs.length) headline(runs[0], token);
  };
  list();
  live(token);
  every(6000, () => live(token));
}

// Deleting runs is for whoever uploaded them. The hits stay in the monster estimates, which don't
// say whose they were to anyone but the server; the runs, their links and answers go.
const ownRuns = (uploader) => !account.accounts || (!!account.account && account.account === uploader);
const DELETE_NOTE = "Links to deleted runs stop working, and this can't be undone here. The hits still count in the monster estimates.";

// The run list with a checkbox on each run. done() puts the ordinary list back.
function pickRuns(runs, done) {
  const many = (n) => `${num(n)} Run${n === 1 ? "" : "s"}`;
  $("runs-tools").innerHTML = `<label class="small row pick-all"><input type="checkbox" id="pick-all"> Select All</label>
    <button class="button small danger" id="pick-go" disabled>Delete</button><button class="button small" id="pick-stop">Cancel</button>`;
  $("runs").innerHTML = `<div class="err small" id="pick-error" role="alert"></div>` + runs.map((run, i) => runCard(run, i, true)).join("");
  const boxes = [...$("runs").querySelectorAll("input[data-slug]")], all = $("pick-all"), go = $("pick-go");
  const chosen = () => boxes.filter((b) => b.checked).map((b) => b.dataset.slug);
  const count = () => {
    const n = chosen().length;
    go.disabled = !n;
    go.textContent = n ? `Delete ${many(n)}` : "Delete";
    all.checked = n === boxes.length;
    all.indeterminate = n > 0 && n < boxes.length;
  };
  boxes.forEach((b) => (b.onchange = count));
  all.onchange = () => { boxes.forEach((b) => (b.checked = all.checked)); count(); };
  $("pick-stop").onclick = done;
  go.onclick = async () => {
    const slugs = chosen();
    if (!confirm(`Delete ${many(slugs.length)}? ${DELETE_NOTE}`)) return;
    go.disabled = true;
    go.innerHTML = `<span class="spin" aria-hidden="true"></span>Deleting…`;
    try { await post("api/runs/delete", { runs: slugs }); }
    catch (problem) { $("pick-error").textContent = problem.detail || "That didn't work. Try again."; count(); return; }
    await loadAccount();
    route();
  };
}

function pick(player, go = true) {
  me = { uploader: player.uploader, player: player.player };
  store.set("slog-player", me);
  showWho();
  if (go) route();
}

function welcome() {
  view.innerHTML = `<div class="banner"><div class="stars"></div><h1>Welcome to SortieLog</h1>
    <p>Find out whether you're hitting the damage cap and the hit cap on each boss, and what to change if you aren't.</p>
    <a class="button primary" href="#/setup">Get set up</a></div>${howItWorks()}`;
}
function howItWorks() {
  return `<div class="hiw rise">
    <div class="card"><span class="n">1</span><h3>The Addon Logs Your Hits</h3><p class="muted small">Damage, your Attack and Accuracy, and the debuffs on the monster. It uploads by itself while you play.</p></div>
    <div class="card"><span class="n">2</span><h3>The Server Learns Each Monster</h3><p class="muted small">From everyone's hits it works out DEF, Evasion and what each debuff really does.</p></div>
    <div class="card"><span class="n">3</span><h3>You Get a Report per Run</h3><p class="muted small">"About 400 Attack under the cap." "Off hand needs 74 Accuracy." And an in-game box that says the same, live.</p></div>
  </div>`;
}

function noCharactersYet() {
  view.innerHTML = `<div class="banner"><div class="stars"></div><h1>Welcome, ${esc(account.account)}</h1>
    <p>Nothing has been uploaded with your key yet. Set the addon up and your characters appear here after your first fight.</p>
    <a class="button primary" href="#/setup">Get Set Up</a></div>${howItWorks()}`;
}
function chooser(players) {
  view.innerHTML = `<p class="question">${account.account && !account.sees_all ? "Which Character?" : "Whose runs do you want to see?"}</p><p class="muted">This browser remembers your pick.</p>
    <div class="tiles rise">${players.map((p, i) => `<button class="tile" data-i="${i}"><span class="avatar">${esc(p.player[0])}</span>
      <span><strong>${esc(p.player)}</strong><span class="muted small">${p.runs} run${p.runs === 1 ? "" : "s"} · last ${esc(ago(Date.now() / 1000 - p.last))}</span></span></button>`).join("")}
      <a class="tile dashed" href="#/setup"><span class="avatar" style="background:var(--surface-2);color:var(--gold)">+</span>
      <span><strong>I'm new here</strong><span class="muted small">Set up the addon</span></span></a></div>`;
  view.querySelectorAll("button.tile").forEach((b) => (b.onclick = () => pick(players[Number(b.dataset.i)])));
}

// choose: a card to tick rather than open (see pickRuns).
function runCard(run, index, choose = false) {
  const w = when(run.start);
  const targets = run.targets.slice(0, 6).map((t) => `<span class="badge">${esc(t)}</span>`).join("");
  const more = run.targets.length > 6 ? `<span class="badge">+${run.targets.length - 6} more</span>` : "";
  const [open, shut] = choose ? [`<label class="card run choose"><input type="checkbox" data-slug="${esc(run.slug)}">`, "</label>"]
    : [`<a class="card run" href="#/run/${encodeURIComponent(run.slug)}">`, "</a>"];
  return `${open}
    <div class="when"><div class="muted small">${esc(w.weekday)}</div><div class="day">${w.day}</div><div class="muted small">${esc(w.month)}</div></div>
    <div class="body"><h3>${esc(run.zones.join(", ") || "Unknown Area")} ${index === 0 ? '<span class="badge info">Latest</span>' : ""}</h3>
      <div class="muted small">${esc(w.time)} · ${esc(duration(run.last - run.start))} · ${esc(run.jobs.join(", ") || "?")}
        ${run.weapon_skills || run.swings ? `· ${num(run.weapon_skills)} Weapon Skills · ${num(run.swings)} Swings` : ""}${run.heals ? " · Healing" : ""}</div>
      <div class="chips" style="margin-top:.5rem">${targets}${more}</div>
      ${index === 0 && !choose ? '<div id="headline" class="list" style="margin-top:.7rem"></div>' : ""}</div>
    ${choose ? "" : '<div class="go">›</div>'}${shut}`;
}

async function headline(run, token) {
  let report;
  try { report = await api(`api/report?run=${encodeURIComponent(run.slug)}`); } catch (e) { return; }
  if (token !== renderToken || !$("headline")) return;
  showFit(report.fitting);
  const tips = report.headline || [];
  $("headline").innerHTML = tips.length
    ? tips.map((t) => `<div class="tip warn"><span class="title">${esc(t.title)}</span> <span class="muted small">on ${esc(t.target)}</span></div>`).join("")
    : (report.targets.some((t) => t.suggestions.some((s) => s.level === "good")) ? `<div class="tip good"><span class="title">Nothing to Change</span> <span class="muted small">you were at the caps</span></div>` : "");
}

async function live(token) {
  let data;
  try { data = await api("api/live?minutes=10"); } catch (e) { return; }
  if (token !== renderToken || !$("live")) return;
  const mine = (data.players || []).find((p) => me && p.uploader === me.uploader && p.player === me.player && p.age < 180);
  if (!mine) { $("live").innerHTML = ""; return; }
  const advice = mine.advice;
  const body = !advice ? `<div class="muted">Still learning this monster. Keep hitting it.</div>`
    : !advice.messages.length ? `<div class="muted">Waiting for your Attack and Accuracy to come through.</div>` : liveTiles(advice);
  $("live").innerHTML = `<div class="card live-card"><div class="row"><span class="live-dot"></span><h3 style="margin:0">Right Now: <a class="link" href="${monsterHref(mine.target)}">${esc(mine.target)}</a></h3>
    <span class="muted small">${esc(mine.context === "none" ? "no debuffs on it" : mine.context.replaceAll(";", ", "))}</span></div>${body}</div>`;
}

// One tile per thing to check: Attack against the pDIF cap, each hand's hit rate, the WS set.
function liveTiles(a) {
  const handName = { main: a.h2h ? "Hand-to-Hand" : "Main Hand", off: "Off Hand" };
  const tile = (label, cls, value, note, extra = "") => `<div class="live-tile ${cls}"><div class="label">${esc(label)}</div>
    <div class="value num">${value}</div><div class="muted small">${note}</div>${extra}</div>`;
  const tiles = [];
  if (a.attack != null) {
    tiles.push(a.attack_short > 0
      ? tile("Attack", "warn", `${num(a.attack_short)} short`, `of the pDIF cap · PDL won't help yet`)
      : tile("Attack", "good", "Capped", `up to ${num(a.pdl_useful)}% PDL useful`));
  }
  for (const hand of ["main", "off"]) {
    const short = a[`acc_short_${hand}`];
    if (short == null) continue;
    const most = a.eva_basis === "upper bound";
    tiles.push(short > 0
      ? tile(handName[hand], "warn", `${num(a[`hit_${hand}`])}%`, `${most ? "up to " : ""}+${num(Math.ceil(short))} ACC to cap`)
      : tile(handName[hand], "good", "Capped", `${num(-short)} ACC spare${most ? " at most" : ""}`));
  }
  if (a.ws_mode) {
    const cmd = `//${a.ws_command}`;
    tiles.push(tile(`WS · ${a.ws_name}`, a.ws_capped ? "good" : "warn", esc(a.ws_mode),
      a.ws_capped ? `capped · up to ${num(a.ws_pdl_useful)}% PDL useful` : `${num(a.ws_attack_short)} ATK short of cap`,
      `<span class="cmd"><code>${esc(cmd)}</code><button class="button small" data-copy="${esc(cmd)}">Copy</button></span>`));
  }
  const unmeasured = a.unmeasured && a.unmeasured.length
    ? `<p class="muted small" style="margin:.6rem 0 0">Not counted yet (no measurement): ${esc(a.unmeasured.join(", "))}. Its DEF is lower than shown.</p>` : "";
  return `<div class="live-tiles">${tiles.join("")}</div>${unmeasured}`;
}

// ---------------------------------------------------------------- run report
const PILL = {
  attack(section) {
    if (!section || section.verdict === "few") return ["", "Too Few Hits"];
    if (section.verdict === "capped") return ["good", "At the Cap"];
    if (section.verdict === "edge") return ["info", "Right at the Cap"];
    if (section.verdict === "below") return ["warn", `${num(section.short)} Attack Short`];
    return ["warn", `Capped on ${section.capped} of ${section.n}`];
  },
  hand(section) {
    if (section.verdict === "few") return ["", "Too Few Swings"];
    if (section.verdict === "capped") return ["good", "Hit Rate Capped"];
    const most = section.basis === "upper bound" ? "≤ " : "";
    return ["warn", `${most}${num(Math.ceil(section.short))} Accuracy Short`];
  },
};
function meter(name, pill, fraction, left, right) {
  const cls = pill[0] === "good" ? "good" : pill[0] === "" ? "none" : "";
  return `<div class="meter"><div class="head"><span class="name">${esc(name)}</span><span class="badge ${pill[0]}">${esc(pill[1])}</span></div>
    <div class="bar"><div class="fill ${cls}" data-w="${Math.round(Math.min(Math.max(fraction || 0, 0), 1) * 100)}"></div></div>
    <div class="foot"><span>${left}</span><span>${right}</span></div></div>`;
}
function attackMeter(name, section, knowsDef) {
  if (!knowsDef) return meter(name, ["", "DEF not known yet"], 0, "Needs more hits on this monster", "");
  if (section && section.verdict === "few" && section.magic) return meter(name, ["info", "Magic damage"], 0, "Attack doesn't decide these", "");
  if (!section || section.verdict === "few") return meter(name, PILL.attack(section), 0, `${section ? section.n : 0} logged`, "");
  return meter(name, PILL.attack(section), section.attack / section.need, `Your Attack ${num(section.attack)}`, `Cap needs ${num(section.need)}`);
}
function handMeter(section) {
  const name = section.both ? "Hand-to-Hand" : section.hand === "main" ? "Main Hand" : "Off Hand";
  const seen = section.swings ? `Hit ${num(section.hits)} of ${num(section.swings)}` : "";
  if (section.verdict === "few") return meter(name, PILL.hand(section), 0, "Accuracy wasn't measured", seen);
  return meter(name, PILL.hand(section), (section.expected - 20) / (section.cap - 20), `Expected ${num(section.expected)}% of a ${num(section.cap)}% cap`, seen);
}
function compact(v) {
  return v >= 1e6 ? `${num(v / 1e6, v >= 1e7 ? 1 : 2)}M` : v >= 1e4 ? `${num(v / 1e3)}k` : num(v);
}
function hpText(k) {
  if (!k || !k.hp) return null;
  const fights = `${num(k.hp_fights)} fight${k.hp_fights === 1 ? "" : "s"}`;
  return k.hp_basis === "estimate"
    ? { value: `≈ ${compact(k.hp)}`, short: `HP ≈ ${compact(k.hp)}`, note: `HP · ${k.hp_fights > 1 ? `${compact(k.hp_low)}–${compact(k.hp_high)} over ` : "from "}${fights}`,
        title: "Damage logged while its HP% fell, divided by the share of HP lost. Damage over time isn't reported by the game, so this can read a little low." }
    : { value: `≥ ${compact(k.hp)}`, short: `HP ≥ ${compact(k.hp)}`, note: `HP (at least) · ${fights}`,
        title: "Only part of the party's damage was logged in these fights, so its real HP is higher. Fights logged with addon 0.6.4 or newer give a proper estimate." };
}
function tip(s) {
  const command = s.command ? `<div><span class="cmd"><code>//${esc(s.command)}</code><button class="button small" data-copy="//${esc(s.command)}">Copy</button></span></div>` : "";
  return `<div class="tip ${s.level}"><div class="title">${esc(s.title)}</div><div class="muted small">${esc(s.text)}</div>
    ${s.fix ? `<div class="fix small">${esc(s.fix)}</div>` : ""}${command}</div>`;
}
function known(k) {
  if (!k) return `<span class="badge">New Monster: Learning</span>`;
  const out = [];
  if (k.def) out.push(`<span class="badge ${k.confident ? "good" : "warn"}" title="${k.confident ? "Pinned Down" : "Rough: Still Moving"}">DEF ${num(k.def)}${k.confident ? "" : " (rough)"}</span>`);
  else out.push(`<span class="badge" title="${esc(k.def_status || "")}">DEF Not Known Yet</span>`);
  if (k.eva) out.push(`<span class="badge good">Evasion ${num(k.eva)}</span>`);
  else if (k.eva_max) out.push(`<span class="badge info" title="You hit so often that only an upper limit is known">Evasion ≤ ${num(k.eva_max)}</span>`);
  else out.push(`<span class="badge">Evasion Not Known Yet</span>`);
  const hp = hpText(k);
  if (hp) out.push(`<span class="badge ${k.hp_basis === "estimate" ? "good" : "info"}" title="${esc(hp.title)}">${esc(hp.short)}</span>`);
  return out.join(" ");
}
function contextTable(title, rows) {
  if (!rows || !rows.length) return "";
  return `<h3 style="margin-top:1rem">${esc(title)}</h3><div class="tablewrap"><table><tr><th>Debuffs on It</th><th class="r">Hits</th><th class="r">Its DEF</th>
    <th class="r">Your Attack</th><th class="r">Cap Needs</th><th class="r">Below Cap</th><th class="r">At Cap</th></tr>
    ${rows.map((c) => `<tr><td>${esc(c.context)}</td><td class="r num">${num(c.n)}</td><td class="r num">${num(c.defense)}</td><td class="r num">${num(c.attack)}</td>
      <td class="r num">${num(c.need)}</td><td class="r num">${num(c.below)}</td><td class="r num">${num(c.capped)}</td></tr>`).join("")}</table></div>`;
}
const ICONS = {
  attack: '<path d="M13 2l1 1-7.5 7.5-1.5-1.5z"/><path d="M4 9l3 3M5.5 10.5L2.5 13.5"/>',
  accuracy: '<circle cx="8" cy="8" r="5.5"/><circle cx="8" cy="8" r="1.5" fill="currentColor"/>',
  speed: '<path d="M3 4l4 4-4 4M9 4l4 4-4 4"/>',
  def: '<path d="M8 2l5 2v4c0 3-2.2 5-5 6-2.8-1-5-3-5-6V4z"/><path d="M6 7l2 2 2-2"/>',
  eva: '<path d="M2 6h8a2 2 0 1 0-2-2M2 10h10a2 2 0 1 1-2 2"/>',
  other: '<circle cx="8" cy="8" r="2" fill="currentColor"/>',
  // DEF-down debuffs share the DEF colour; each of the four groups that stack gets its own shape.
  dia: '<circle cx="8" cy="8" r="2.6"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4"/>',
  frailty: '<path d="M8 2l5 2v4c0 3-2.2 5-5 6-2.8-1-5-3-5-6V4z"/><path d="M8.5 3.5L7 7l2 1.5L7.5 12"/>',
  step: '<path d="M4 13.5c-1.2 0-1.8-1-1.6-2.4.2-1.6.9-3.6 2.1-3.6s1.3 1.6 1.1 3.1c-.2 1.7-.6 2.9-1.6 2.9zM11.5 9c-1.2 0-1.8-1-1.6-2.4.2-1.6.9-3.6 2.1-3.6s1.3 1.6 1.1 3.1c-.2 1.7-.6 2.9-1.6 2.9z"/>',
  defdown: '<path d="M8 2l5 2v4c0 3-2.2 5-5 6-2.8-1-5-3-5-6V4z"/><path d="M6 7l2 2 2-2"/>',
  // Evasion-down debuffs share the Evasion colour: Distract and Quick Step stack; of Torpor and the
  // rest, only the strongest counts.
  distract: '<path d="M2 6h8a2 2 0 1 0-2-2M2 10h10a2 2 0 1 1-2 2"/>',
  qstep: '<path d="M3 12.5l4-4-4-4M8 12.5l4-4-4-4"/><path d="M2 14.5h12"/>',
  torpor: '<path d="M4 2h8M4 14h8M5 2c0 3.5 6 3.5 6 6s-6 2.5-6 6M11 2c0 3.5-6 3.5-6 6s6 2.5 6 6"/>',
  evaother: '<path d="M1.5 8s2.5-4.5 6.5-4.5S14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="1.8"/><path d="M3 13L13 3"/>',
  song: '<path d="M6 12.5V3.5l7-1.5v9"/><circle cx="4.5" cy="12.5" r="1.6"/><circle cx="11.5" cy="11" r="1.6"/>',
};
const GROUP_WORDS = { dia: "Dia (Light Shot upgrades it)", frailty: "Frailty", step: "Box Step", defdown: "Other DEF Down",
  distract: "Distract (stacks with Quick Step)", qstep: "Quick Step (stacks with Distract)",
  torpor: "Torpor (only the strongest of Torpor, Feint and Evasion Down counts)",
  evaother: "only the strongest of Torpor, Feint and Evasion Down counts" };
const EVA_NOTES = {
  Feint: "−150 when applied (−200 with merits and gear), weakening by 10 every 3 seconds to −50, then it wears off (30–45 seconds)",
};
// Extra hover lines for a debuff: what it could be worth, from bg-wiki.
function debuffNote(item) {
  if (item.eva_possible) {
    const [strong, weak] = item.eva_possible;
    return `could be ${num(strong)} to ${num(weak)} Evasion, depending on the Geomancer's gear (bg-wiki: −50 at capped skill; Dunna Bell −25, Bagua Charm −30/−35, Idris −50 more; Bolster doubles it, Blaze of Glory +50%, Ecliptic Attrition +25%; Entrusted gets neither)`;
  }
  return EVA_NOTES[item.name.split("+")[0]] || "";
}
// A song's hover: what it adds, bg-wiki's range, and what it measured on you.
function songNote(parts) {
  return parts.map((s) => {
    const unit = s.stat === "Haste %" ? "%" : "";
    const stat = s.stat === "Haste %" ? "Haste" : s.stat;
    return [`${stat} +${num(s.base, unit ? 2 : 0)}${unit} base, +${num(s.top, unit ? 2 : 0)}${unit} with full Song+ gear`,
      s.measured != null ? `about +${num(s.measured)} on you, from your logged ${stat}` : "", tierText(s.tier)].filter(Boolean).join(", ");
  }).join("\n") + "\n(bg-wiki; merits and job points add more)";
}
// The Song+ a measured song points to, e.g. "fits Song+6 (Song+4–6 possible; merits and job points assumed maxed)".
function tierText(t) {
  if (!t) return "";
  if (t.likely == null) return t.note;
  const more = [t.low !== t.high ? `Song+${t.low}–${t.high} possible` : "", t.note].filter(Boolean);
  return `fits Song+${t.likely}${more.length ? ` (${more.join("; ")})` : ""}`;
}
// A Phantom Roll with every number it came up on: how often each was the one up (adding to 100%),
// lowest first, and what that averages to from bg-wiki's table plus the Corsair's Phantom Roll+.
const ROLL_SHORT = { "Store TP": "STP", "Double Attack": "DA", Accuracy: "Acc", "Critical Hit Rate": "Crit", Regain: "Regain",
                     "Skillchain Damage": "SC Dmg", Attack: "Atk", "Magic Attack Bonus": "MAB", "Magic Accuracy": "M.Acc" };
const rollAmount = (v, unit) => `+${num(v, unit ? 1 : 0)}${unit}`;
function rollNote(item) {
  const e = item.effect;
  const lines = [`When it was up, it was:`].concat(item.rolls.map((r) => `  ${r.name}: ${Math.max(Math.round(r.share * 100), 1)}%`
    + (r.value != null && e ? ` (${rollAmount(r.value, e.unit)} ${e.stat}${r.crooked ? ", with Crooked Cards" : ""})` : "")
    + (r.potency ? `, measured ${r.potency.value > 0 ? "+" : ""}${num(r.potency.value, 1)}%` : "")));
  if (e) {
    lines.push(`Average ${rollAmount(e.average, e.unit)} ${e.stat} from the numbers alone, plus ${rollAmount(e.per_plus_average, e.unit)} for each point of Phantom Roll+`
      + (e.job ? ` (and ${rollAmount(e.job[1], e.unit)} with a ${e.job[0]} in the party)` : "") + " (bg-wiki)");
    if (e.measured) lines.push(`Fits Phantom Roll+${e.measured.plus}${e.measured.job_bonus ? ` with a ${e.job[0]}'s bonus` : ""}: about ${rollAmount(e.measured.average, e.unit)} ${e.stat} on average`);
    else if (e.stated) lines.push(`With the Phantom Roll+${e.stated.plus}${e.stated.job_bonus ? ` and ${e.job[0]} bonus` : ""} you said (${(ANSWER_STATES[e.stated.state] || ANSWER_STATES.unverified)[1].toLowerCase()}): about ${rollAmount(e.stated.average, e.unit)} ${e.stat} on average`);
  }
  return lines.join("\n");
}
const rollExtra = (item) => {
  const e = item.effect;
  if (!e) return `${item.rolls.length} number${item.rolls.length === 1 ? "" : "s"}`;
  if (e.measured) return `avg ${rollAmount(e.measured.average, e.unit)} ${ROLL_SHORT[e.stat] || e.stat}`;
  if (e.stated) return `avg ${rollAmount(e.stated.average, e.unit)} ${ROLL_SHORT[e.stat] || e.stat}${e.stated.state.startsWith("verified") ? "" : " (said)"}`;
  return `avg ${rollAmount(e.average, e.unit)} ${ROLL_SHORT[e.stat] || e.stat} + Roll+`;
};
// A step's levels, or a Dia with and without Light Shot: how often each was the one up, of the
// time it was up (adding to 100%), with what each does to DEF or Evasion.
function partsNote(item) {
  const effect = (p) => [p.def != null ? `${p.def > 0 ? "+" : ""}${num(p.def, 1)}% DEF` : "", p.eva != null ? `${p.eva > 0 ? "+" : ""}${num(p.eva)} Eva` : ""].filter(Boolean).join(", ");
  return ["When it was up, it was:"].concat(item.parts.map((p) => `  ${p.label}: ${Math.max(Math.round(p.share * 100), 1)}%${effect(p) ? ` (${effect(p)})` : ""}`)).join("\n")
    + (item.def != null || item.eva != null ? `\nAverage over that time: ${effect(item)}` : "");
}
// A Chaos Roll or Fury: the percent measured on you and the gear that fits it.
function potencyNote(p) {
  const lines = [`+${num(p.value, 1)}% Attack on you, measured from your logged Attack`];
  if (p.others && p.others.length) lines.push(`at other times in this run it gave ${p.others.map((v) => `+${num(v, 1)}%`).join(" and ")}`);
  if (p.roll) lines.push(p.roll.likely == null ? p.roll.note : `fits Phantom Roll+${p.roll.likely}${p.roll.job_bonus ? " with a Dark Knight's bonus" : ""}`
    + (p.roll.low !== p.roll.high ? ` (Roll+${p.roll.low}–${p.roll.high} possible: a Dark Knight in the party adds about as much as Roll+3)` : ""));
  if (p.fury) lines.push(p.fury.likely == null ? p.fury.note : `fits ${p.fury.likely} (${p.fury.note})`);
  return lines.join("\n");
}
const songMeasured = (parts) => parts.filter((s) => s.measured != null).map((s) => `+${num(s.measured)} ${s.stat === "Attack" ? "Atk" : "Acc"}`).join(", ");
const KIND_WORDS = { multi: "Attack, Accuracy and Speed", attack: "Attack", accuracy: "Accuracy", speed: "Speed", def: "Lowers DEF", eva: "Lowers Evasion", other: "" };
// A debuff with no fixed strength (Frailty): strongest to weakest measured, e.g. "−35% to −15%".
const rangeText = ([strong, weak], unit = "%") => Math.round(strong) === Math.round(weak) ? `${num(weak)}${unit}` : `${num(strong)}${unit} to ${num(weak)}${unit}`;
function statusChip(item, extra) {
  const pct = Math.round(item.share * 100);
  const part = item.share != null && pct < 99 ? `<span class="up">up ${Math.max(pct, 1)}%</span>` : "";
  const what = item.group ? `${item.kind === "eva" ? "Lowers Evasion" : "Lowers DEF"}: ${GROUP_WORDS[item.group]}` : KIND_WORDS[item.kind];
  const title = [what, item.upgraded ? `${item.upgraded[0]} upgraded by ${item.upgraded[1]}` : "", item.song ? songNote(item.song) : "",
    item.aria ? `raises the damage limit (PDL), likely ${num(item.aria.low, 1)}–${num(item.aria.high, 1)}%: Loughnashade +2 to +4 and the Moonbow Whistle, from bg-wiki's table (${item.aria.why})` : "", item.potency ? potencyNote(item.potency) : "", item.rolls ? rollNote(item) : "", item.parts ? partsNote(item) : "", item.group ? debuffNote(item) : "",
    item.share != null ? `up for ${Math.max(pct, 1)}% of your hits` : ""].filter(Boolean).join("\n");
  const icon = ICONS[item.group] || (item.song || item.aria ? ICONS.song : ICONS[item.kind]) || ICONS.other;
  if (!extra && item.song) extra = songMeasured(item.song);
  if (!extra && item.aria) extra = item.aria.low === item.aria.high ? `+${num(item.aria.low, 1)}% PDL` : `+${num(item.aria.low, 1)}–${num(item.aria.high, 1)}% PDL`;
  if (!extra && item.potency) extra = `+${num(item.potency.value, 1)}% Atk`;
  if (!extra && item.rolls) extra = rollExtra(item);
  return `<span class="status k-${item.kind}" title="${esc(title)}"><svg viewBox="0 0 16 16" aria-hidden="true">${icon}</svg>
    <span>${esc(item.name)}</span>${extra ? `<span class="fx">${esc(extra)}</span>` : ""}${part}</span>`;
}
// Tapping a chip shows its hover text, for touch screens where there's no hover.
document.addEventListener("click", (e) => {
  const old = document.querySelector(".status-pop");
  const chip = e.target.closest && e.target.closest(".status[title]");
  if (old) old.remove();
  if (!chip || (old && old.dataset.for === chip.title)) return;
  const pop = document.createElement("div");
  pop.className = "status-pop";
  pop.dataset.for = chip.title;
  pop.textContent = chip.title;
  document.body.appendChild(pop);
  const box = chip.getBoundingClientRect();
  pop.style.top = `${window.scrollY + box.bottom + 6}px`;
  pop.style.left = `${Math.max(8, Math.min(window.scrollX + box.left, window.scrollX + document.documentElement.clientWidth - pop.offsetWidth - 8))}px`;
});
function conditionsBlock(c) {
  if (!c || !c.hits) return "";
  const main = c.buffs.filter((b) => b.kind !== "other"), rest = c.buffs.filter((b) => b.kind === "other");
  const others = rest.length ? `<details class="inline"><summary>+${rest.length} that don't change Attack, Accuracy or speed</summary>
    <div class="chips">${rest.map((b) => statusChip(b)).join("")}</div></details>` : "";
  const buffs = !c.buffs_known ? `<span class="muted small">Not logged for this run.</span>`
    : (main.map((b) => statusChip(b)).join("") || `<span class="muted small">Nothing that changes Attack, Accuracy or speed.</span>`);
  const effect = (d) => [d.def_range ? `${rangeText(d.def_range)} DEF` : "", d.eva_range ? `${rangeText(d.eva_range, "")} Eva` : "", d.def != null ? `${d.def > 0 ? "+" : ""}${num(d.def, 1)}% DEF` : "", d.eva != null ? `${d.eva > 0 ? "+" : ""}${num(d.eva)} Eva` : d.eva_possible ? `${num(d.eva_possible[0])} to ${num(d.eva_possible[1])} Eva (could be)` : ""].filter(Boolean).join(", ");
  const debuffs = c.debuffs.map((d) => statusChip(d, effect(d))).join("") || `<span class="muted small">None were logged on it.</span>`;
  return `<div class="conditions"><div class="side"><div class="label">On You</div><div class="chips">${buffs}</div>${c.buffs_known ? others : ""}</div>
    <div class="side"><div class="label">On the Monster</div><div class="chips">${debuffs}</div></div></div>`;
}

// ---------------------------------------------------------------- group damage
// One table for the whole party. The tabs are the damage sources and double as the colour key:
// picking one (or clicking its colour in any bar) turns the bars into that source and swaps the
// columns for the ones that describe it. Opening a player shows that source in more depth.
// Labels in this card are in Title Case, and nothing in it wraps: rows are one line on a shared
// grid, and on a narrow screen the table scrolls sideways.
const SOURCE_NAMES = { magic: "Magic", ability: "Abilities", pet: "Pets", skillchain: "Skillchains", added: "Added Effects" };
const sourceName = (id) => SOURCE_NAMES[id] || id.charAt(0).toUpperCase() + id.slice(1);
const pctOf = (part, whole) => (whole ? `${Math.round((part / whole) * 100)}%` : "–");
const FOCUS = {
  all: { label: "All Damage", value: (p) => p.damage },
  ws: { label: "Weapon Skills", cls: "ws", value: (p) => p.ws_damage },
  melee: { label: "Melee", cls: "melee", value: (p) => p.melee_damage },
  other: { label: "Magic, Pets, Skillchains", cls: "other", value: (p) => p.other_damage },
  // Not damage dealt: what each character healed, and what each one took. These read the whole run.
  heal: { label: "Healing", support: "healing", cls: "heal", value: (p) => p.healed },
  taken: { label: "Damage Taken", support: "taken", cls: "taken", value: (p) => p.damage },
};
const TYPE_NAMES = { physical: "Physical", magic: "Magic", breath: "Breath", uncategorized: "Uncategorized" };
const OUTCOME_NAMES = { evaded: "Evaded", parried: "Parried", blocked: "Blocked (Lands for Less)", shadows: "Absorbed by Shadows", anticipated: "Anticipated", countered: "Countered", intimidated: "Intimidated" };

// Columns, summary line and opened detail for the Healing and Damage Taken tabs.
function supportView(focus, data) {
  const players = data.players;
  if (focus === "heal") {
    return {
      columns: [["3.6rem", "Casts", (p) => num(p.casts)], ["4.8rem", "Biggest", (p) => (p.best ? num(p.best) : "–")]],
      line: `${num(data.total)} Healed · ${num(players.reduce((n, p) => n + p.casts, 0))} Casts`,
      detail: (p) => subhead(`${p.player}'s Healing`) + miniTable(["Spell or Ability", "Healed", "Share", "Casts", "Biggest"],
          p.spells.map((k) => [k.name || sourceName(k.source), num(k.healed), pctOf(k.healed, p.healed), num(k.casts), k.best ? num(k.best) : "–"])) +
        subhead("Who They Healed") + miniTable(["Character", "Healed", "Share"], p.to.map((t) => [t.name, num(t.healed), pctOf(t.healed, p.healed)])),
    };
  }
  const kinds = Object.keys(TYPE_NAMES).filter((kind) => kind !== "uncategorized" || players.some((p) => (p.by_type || {})[kind] > 0));
  const avoided = (p) => p.swings - p.hits;
  // Every way an attack went, most common first. A blocked attack still lands for less; a critical hit is one of the hits.
  const outcomes = (p) => Object.entries(p.outcomes || {}).sort((x, y) => y[1] - x[1]).map(([outcome, count]) => [OUTCOME_NAMES[outcome] || outcome, count])
    .concat(p.crits ? [["Critical Hits", p.crits]] : []);
  return {
    columns: kinds.map((kind) => [kind === "uncategorized" ? "6rem" : "4.3rem", TYPE_NAMES[kind], (p) => ((p.by_type || {})[kind] ? num(p.by_type[kind]) : "–")]),
    line: `${num(data.total)} Taken · ${num(players.reduce((n, p) => n + p.hits, 0))} Hits · ${pctOf(players.reduce((n, p) => n + avoided(p), 0), players.reduce((n, p) => n + p.swings, 0))} Avoided`,
    detail: (p) => subhead(`What ${p.player} Took`) + tileRow([[num(p.hits), "Hits Taken"], [pctOf(avoided(p), p.swings), "Attacks Avoided"],
          [p.hits ? num(p.damage / p.hits) : "–", "Average Hit"], [p.best ? num(p.best) : "–", "Biggest Hit"]]) +
      (outcomes(p).length ? subhead("What Happened to the Attacks") + miniTable(["Outcome", "Attacks", "Share"], outcomes(p).map(([label, count]) => [label, num(count), pctOf(count, p.swings)])) : "") +
      subhead("By Attack") + miniTable(["Attack", "Type", "Damage", "Share", "Hits", "Biggest"],
        p.attacks.map((a) => [a.name || (a.source === "melee" ? "Auto-Attacks" : sourceName(a.source)), TYPE_NAMES[a.type] || "–", num(a.damage), pctOf(a.damage, p.damage), num(a.hits), a.best ? num(a.best) : "–"]), 2) +
      (p.monsters.length > 1 ? subhead("By Monster") + miniTable(["Monster", "Damage", "Share"], p.monsters.map((m) => [m.name, num(m.damage), pctOf(m.damage, p.damage)])) : ""),
  };
}
// Per Second is remembered in this browser; the tab isn't, so every run opens on Total.
const damageView = { focus: "all", perSecond: !!(store.get("slog-damage") || {}).perSecond };

// The extra columns for the source in focus: [width, heading, cell(player)].
function damageColumns(focus, view, sources) {
  if (focus === "ws") return [["3.2rem", "Uses", (p) => num(p.weapon_skills)], ["4.6rem", "Hit Rate", (p) => pctOf(p.weapon_skills - (p.missed || 0), p.weapon_skills)], ["4.8rem", "Average", (p) => (p.average ? num(p.average) : "–")], ["4.8rem", "Best", (p) => (p.best ? num(p.best) : "–")]];
  if (focus === "melee") return [["4.5rem", "Hit Rate", (p) => pctOf(p.hits, p.swings)], ["6.5rem", "Hits", (p) => (p.swings ? `${num(p.hits)} / ${num(p.swings)}` : "–")]];
  if (focus === "other") return sources.map((id) => ["5.2rem", sourceName(id), (p) => (p.sources[id] ? num(p.sources[id]) : "–")]);
  return [["3.6rem", "Share", (p) => pctOf(p.damage, view.total)]];
}
// `text` is how many leading columns hold words (left-aligned); the rest are numbers.
const miniTable = (heads, rows, text = 1) => `<div class="tablewrap"><table class="mini"><tr>${heads.map((h, i) => `<th class="${i >= text ? "r" : ""}">${esc(h)}</th>`).join("")}</tr>
  ${rows.map((r) => `<tr>${r.map((c, i) => `<td class="${i >= text ? "r num" : ""}">${esc(c)}</td>`).join("")}</tr>`).join("")}</table></div>`;
const tileRow = (tiles) => `<div class="dtiles">${tiles.filter(Boolean).map(([value, label]) => `<div class="dtile"><b class="num">${esc(value)}</b><span>${esc(label)}</span></div>`).join("")}</div>`;
const subhead = (text) => `<div class="subhead">${esc(text)}</div>`;

// What opening a player shows. It depends on the tab, so each tab drills into its own subject.
function damageDetail(p, focus, view, group, whole) {
  const seconds = view.fight_seconds || view.minutes * 60;
  if (focus === "ws") {
    if (!p.skills || !p.skills.length) return `<p class="muted small">No weapon skills logged.</p>`;
    const tp = p.skills.some((k) => k.tp != null);
    return subhead(`${p.player}'s Weapon Skills`) + miniTable(["Weapon Skill", "Damage", "Share", "Uses", "Hit Rate", "Average", "Best", "Missed", "At 99,999"].concat(tp ? ["Average TP"] : []),
      p.skills.map((k) => [k.name, num(k.damage), pctOf(k.damage, p.ws_damage), num(k.uses), pctOf(k.uses - k.missed, k.uses), k.average ? num(k.average) : "–", k.best ? num(k.best) : "–", k.missed || "–", k.capped || "–"]
        .concat(tp ? [k.tp != null ? num(k.tp) : "–"] : []))) +
      tileRow([[`Every ${num(seconds / Math.max(p.weapon_skills, 1))} s`, "Between Weapon Skills"], p.average_tp ? [num(p.average_tp), "Average TP Used"] : null,
        p.tp_per_second ? [num(p.tp_per_second, 1), "TP Per Second"] : null, [pctOf(p.ws_damage, p.damage), "Of Their Damage"]]);
  }
  if (focus === "melee") {
    if (!p.swings) return `<p class="muted small">No melee logged.</p>`;
    const hands = Object.entries(p.hands || {});
    return subhead(`${p.player}'s Melee`) + tileRow([[pctOf(p.hits, p.swings), `Hit Rate · ${num(p.hits)} / ${num(p.swings)}`], [p.hits ? num(p.melee_damage / p.hits) : "–", "Average Hit"], p.best_hit ? [num(p.best_hit), "Best Hit"] : null,
        p.hits ? [pctOf(p.crits || 0, p.hits), "Critical Hits"] : null, p.rounds && p.multi_rounds != null ? [pctOf(p.multi_rounds, p.rounds), "Rounds With Multi-Attack"] : null, [pctOf(p.melee_damage, p.damage), "Of Their Damage"]]) +
      (hands.length ? miniTable(["Hand", "Damage", "Hit Rate", "Hits"], hands.map(([hand, h]) => [hand === "off" ? "Off Hand" : "Main Hand", num(h.damage), pctOf(h.hits, h.swings), `${num(h.hits)} / ${num(h.swings)}`])) : "");
  }
  if (focus === "other") {
    // Each spell, skillchain and added effect by name (addon 0.6.6 on; older runs only know the source).
    const rows = (p.named || []).filter((n) => n.damage);
    if (!rows.length) return `<p class="muted small">Nothing but weapon skills and melee.</p>`;
    return subhead(`${p.player}'s Other Damage`) + miniTable(["Source", "What", "Damage", "Share", "Times", "Best"],
      rows.map((n) => [sourceName(n.source), n.name || "Not Named", num(n.damage), pctOf(n.damage, p.other_damage), n.times ? num(n.times) : "–", n.best ? num(n.best) : "–"]), 2);
  }
  // The three sources as colour-coded buttons: pressing one switches the card to that tab.
  const source = (id, damage) => `<button class="dtile jump" data-focus="${id}" title="Show ${FOCUS[id].label}"><b class="num">${num(damage)}</b>
    <span><i class="sw ${FOCUS[id].cls}"></i>${FOCUS[id].label} · ${pctOf(damage, p.damage)}</span></button>`;
  const split = `<div class="dtiles">${source("ws", p.ws_damage)}${group.melee_logged ? source("melee", p.melee_damage) : ""}${p.other_damage ? source("other", p.other_damage) : ""}</div>`;
  // Which monsters took it: only meaningful when the whole run is showing.
  const dealt = !whole ? [] : Object.entries(group.targets || {}).map(([name, t]) => [name, (t.players.find((x) => x.player === p.player) || {}).damage || 0])
    .filter((x) => x[1] > 0).sort((x, y) => y[1] - x[1]).slice(0, 5);
  return subhead(`Where ${p.player}'s Damage Came From`) + split +
    (dealt.length > 1 ? subhead("Most Damage Dealt To") + miniTable(["Monster", "Damage", "Share"], dealt.map(([name, damage]) => [name, num(damage), pctOf(damage, p.damage)])) : "");
}

// Each player's part in one monster's fight: what they dealt it, took from it and healed during it.
function fightRows(label, data) {
  const fight = (data.fights || {})[label], rows = new Map();
  const add = (p, key, value) => {
    const row = rows.get(p.player) || { player: p.player, mine: false, dealt: 0, taken: 0, healed: 0, swings: 0, hits: 0, ws: 0, wsMissed: 0 };
    row[key] += value || 0; row.mine = row.mine || p.me || isMine(p); rows.set(p.player, row);
  };
  (((data.group || {}).targets || {})[label] || { players: [] }).players.forEach((p) => {
    add(p, "dealt", p.damage); add(p, "swings", p.swings); add(p, "hits", p.hits); add(p, "ws", p.weapon_skills); add(p, "wsMissed", p.missed);
  });
  if (fight) { fight.taken.players.forEach((p) => add(p, "taken", p.damage)); fight.healing.players.forEach((p) => add(p, "healed", p.healed)); }
  return [...rows.values()].sort((x, y) => y.dealt - x.dealt || y.healed - x.healed || y.taken - x.taken);
}
function fightTable(label, data) {
  const rows = fightRows(label, data), fight = (data.fights || {})[label];
  const debuffs = (fight && fight.debuffs) || [];
  if (!rows.length && !debuffs.length) return "";
  const cell = (v) => (v ? num(v) : "–");
  return `<div class="fight">${rows.length ? subhead(`The Party${fight ? ` · ${duration(Math.max(fight.end - fight.start, 1)).replace("min", "Min")}` : ""}`) +
    miniTable(["Player", "Dealt", "Taken", "Healed", "Melee Hit Rate", "WS Hit Rate"], rows.map((r) => [r.mine ? `${r.player} (You)` : r.player, cell(r.dealt), cell(r.taken), cell(r.healed),
      pctOf(r.hits, r.swings), r.ws ? `${pctOf(r.ws - r.wsMissed, r.ws)} of ${num(r.ws)}` : "–"])) : ""}${uptimeList(debuffs)}</div>`;
}
// How much of the fight each debuff was on the monster, and who put it there: the same chips as a
// card's debuffs, with how long each was up.
function uptimeList(debuffs) {
  if (!debuffs.length) return "";
  return subhead("Debuff Uptime") + `<div class="chips uptime">${debuffs.map((d) => {
    const title = [d.group ? `${d.kind === "eva" ? "Lowers Evasion" : "Lowers DEF"}: ${GROUP_WORDS[d.group]}` : "",
      `up ${duration(d.seconds)} of the fight`, d.upgraded ? `with Light Shot on it for ${Math.max(Math.round(d.upgraded * 100), 1)}% of the fight` : "",
      d.by.length ? `put on by ${d.by.join(", ")}` : ""].filter(Boolean).join("\n");
    const icon = ICONS[d.group] || ICONS[d.kind] || ICONS.other;
    return `<span class="status k-${d.kind}" title="${esc(title)}"><svg viewBox="0 0 16 16" aria-hidden="true">${icon}</svg>
      <span>${esc(d.name)}${d.upgraded ? "+" : ""}</span><span class="fx">up ${Math.max(Math.round(d.uptime * 100), 1)}%</span>${d.by.length ? `<span class="up">${esc(d.by[0])}</span>` : ""}</span>`;
  }).join("")}</div>`;
}
// Yours, whoever logged the run.
const isMine = (p) => (account.accounts ? account.characters.includes(p.player) : p.me);

function damageCard(group, state) {
  const support = state.support || {};
  const none = { players: [], targets: {}, total: 0, minutes: 1 };
  group = group && group.players.length ? group : none;
  const usable = { all: group !== none, ws: group !== none, melee: !!group.melee_logged, other: group.players.some((p) => p.other_damage > 0),
                   heal: !!(support.healing && support.healing.players.length), taken: !!(support.taken && support.taken.players.length) };
  const focus = usable[damageView.focus] ? damageView.focus : usable.all ? "all" : usable.taken ? "taken" : "heal";
  // The picker: the whole run, a set of its monsters (the bosses, or the bosses and NMs), or one
  // monster. Healing and Damage Taken follow it too: what happened during those fights.
  const runGroup = group, picked = (state.monster || "").startsWith("set:") ? (state.sets || {})[state.monster.slice(4)] : null;
  if (picked) group = picked.group && picked.group.players.length ? picked.group : none;
  const blank = { taken: { players: [], total: 0 }, healing: { players: [], total: 0 } };
  const fight = state.monster && !picked ? (state.fights || {})[state.monster] : null;
  const from = fight || (picked ? picked.support || blank : support);
  const side = FOCUS[focus].support ? supportView(focus, from[FOCUS[focus].support]) : null;
  const whole = side ? !fight : !!picked || !state.monster || !group.targets[state.monster];
  const view = side ? Object.assign({ fight_seconds: fight ? Math.max(fight.end - fight.start, 1) : group.fight_seconds, minutes: group.minutes }, from[FOCUS[focus].support])
    : whole ? group : group.targets[state.monster];
  const value = FOCUS[focus].value, seconds = view.fight_seconds || view.minutes * 60;
  const players = view.players.slice().sort((x, y) => value(y) - value(x));
  if (state.open === undefined) state.open = (players.find(isMine) || {}).player || null;   // yours starts open, until you close it
  const max = Math.max(...players.map(value), 1);
  const totals = {}; (side ? [] : view.players).forEach((p) => Object.entries(p.sources || {}).forEach(([id, d]) => (totals[id] = (totals[id] || 0) + d)));
  const sources = Object.keys(totals).sort((x, y) => totals[y] - totals[x]).slice(0, 3);   // the three biggest get a column; the rest are in the detail
  const columns = side ? side.columns : damageColumns(focus, view, sources);
  const grid = `grid-template-columns:7.5rem minmax(${side ? 3 : 5}rem,1fr) ${side ? 5 : 6}rem ${columns.map((c) => c[0]).join(" ")} 1.9rem`;
  const shown = (v) => (damageView.perSecond ? num(v / seconds) : num(v));
  const sum = view.players.reduce((total, p) => total + value(p), 0);
  const line = side ? side.line : focus === "all" ? `${num(view.total)} · ${duration(seconds).replace("min", "Min")} of Fighting`
    : `${num(sum)} · ${pctOf(sum, view.total)} of All Damage` + (focus === "ws" ? ` · ${num(view.players.reduce((n, p) => n + p.weapon_skills, 0))} Weapon Skills`
      : focus === "melee" ? ` · ${pctOf(view.players.reduce((n, p) => n + p.hits, 0), view.players.reduce((n, p) => n + p.swings, 0))} of Swings Hit` : "");
  // Bars are part of their row: clicking anywhere on it opens the player (the tabs switch what's shown).
  const bar = (p) => focus !== "all" ? `<div class="track"><div class="fill ${FOCUS[focus].cls || "plain"}" style="width:${(value(p) / max) * 100}%"></div></div>`
    : `<div class="track">${["ws", "melee", "other"].map((id) => (FOCUS[id].value(p) > 0 ? `<div class="fill ${id}" title="${FOCUS[id].label}: ${num(FOCUS[id].value(p))}" style="width:${(FOCUS[id].value(p) / max) * 100}%"></div>` : "")).join("")}</div>`;
  const dealtTo = (name) => ((runGroup.targets || {})[name] || {}).total || 0;
  const monsters = [...new Set(Object.keys(runGroup.targets || {}).concat(Object.keys(state.fights || {})))].sort((x, y) => dealtTo(y) - dealtTo(x)).map((name) => [name]);
  const sets = Object.entries(state.sets || {});
  const tabs = Object.entries(FOCUS).filter(([, f]) => !f.support).map(([id, f]) => `<button class="toggle ${focus === id ? "on" : ""}" data-focus="${id}" ${usable[id] ? "" : `disabled title="Not logged for the whole party in this run"`}>
    ${f.cls ? `<i class="sw ${f.cls}"></i>` : ""}${f.label}</button>`).join("");
  // The card's title is the switch between what the group dealt, healed and took.
  const views = [["all", "Damage Dealt", !side], ["heal", "Healing", focus === "heal"], ["taken", "Damage Taken", focus === "taken"]]
    .map(([id, label, on]) => `<button class="dview ${on ? "on" : ""}" data-focus="${id}" aria-pressed="${on}" ${usable[id] ? "" : `disabled title="${id === "all" ? "Nothing logged in this run" : "Logged from addon 0.8.0 on"}"`}>${label}</button>`).join("");
  return `<div class="card damage"><div class="dhead"><h3 class="dviews">${views}</h3><span class="spacer"></span>
      ${monsters.length > 1 ? `<select data-monster aria-label="Monster"><option value="">Whole Run</option>${sets.map(([key, set]) => `<option value="set:${esc(key)}" ${state.monster === `set:${key}` ? "selected" : ""}>${esc(set.name)}</option>`).join("")}${sets.length ? `<option disabled>──────────</option>` : ""}${monsters.map(([name]) => `<option value="${esc(name)}" ${state.monster === name ? "selected" : ""}>${esc(name)}</option>`).join("")}</select>` : ""}
      <button class="toggle ${damageView.perSecond ? "on" : ""}" data-per-second title="Damage divided by the time spent fighting. Time between pulls isn't counted, and monsters fought together count once.">Per Second</button></div>
    ${side ? "" : `<div class="dtabs">${tabs}</div>`}<div class="dline muted small">${esc(line)}</div>
    <div class="dscroll"><div class="dgrid">
      <div class="drow dhd" style="${grid}"><span>Player</span><span></span><span class="n">${damageView.perSecond ? "Per Second" : focus === "heal" ? "Healed" : focus === "taken" ? "Taken" : "Damage"}</span>${columns.map((c) => `<span class="n">${esc(c[1])}</span>`).join("")}<span></span></div>
      ${players.map((p) => {
        const mine = isMine(p);
        const open = state.open === p.player;
        return `<div class="drow click ${mine ? "me" : ""} ${open ? "open" : ""}" data-player="${esc(p.player)}" style="${grid}" role="button" tabindex="0" aria-expanded="${open}"
              title="${open ? "Hide" : "Show"} ${esc(p.player)}'s details">
            <span class="who">${esc(p.player)}${mine ? ' <span class="badge info">You</span>' : ""}</span>${bar(p)}<span class="n val">${shown(value(p))}</span>
            ${columns.map((c) => `<span class="n q">${esc(c[2](p))}</span>`).join("")}<span class="chev" aria-hidden="true"><svg viewBox="0 0 12 12" width="14" height="14"><path d="M2.75 4.5 6 7.75 9.25 4.5" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg></span></div>
          ${open ? `<div class="ddetail">${side ? side.detail(p) : damageDetail(p, focus, view, group, whole)}</div>` : ""}`;
      }).join("")}</div></div>
    <p class="dhint muted small">Click a player for more.</p>
    ${side ? "" : groupNote(group)}</div>`;
}
function groupNote(group) {
  if (group.all_logged) return "";
  const text = !group.melee_logged ? "Weapon skills are the only damage logged for everyone in this run. From addon 0.6.3 the party's melee is added too."
    : "Weapon skills and melee for the whole party. Magic, pets and skillchains are added from addon 0.6.4.";
  return `<p class="muted small" style="margin:.8rem 0 0">${text}</p>`;
}
// Draws the card into `el` and keeps it there: clicks change what's shown without losing the
// monster picked or the player opened, and new data (a live run) redraws in place.
function mountDamage(el, group, grow, support, fights, sets) {
  if (!el.damageState) damageView.focus = "all";   // a run just opened (a live redraw keeps the tab)
  const state = el.damageState || (el.damageState = { monster: "", open: undefined });
  state.group = group; state.support = support; state.fights = fights || {}; state.sets = sets || {};
  const has = (group && group.players.length) || (support && (support.healing.players.length || support.taken.players.length));
  const draw = () => { el.innerHTML = has ? damageCard(state.group, state) : ""; grow(); };
  if (!el.damageBound) {
    el.damageBound = true;
    const act = (e) => {
      const focus = e.target.closest("[data-focus]"), per = e.target.closest("[data-per-second]"), row = e.target.closest("[data-player]");
      if (focus && !focus.disabled) damageView.focus = focus.dataset.focus;
      else if (per) damageView.perSecond = !damageView.perSecond;
      else if (row) state.open = state.open === row.dataset.player ? null : row.dataset.player;
      else return;
      store.set("slog-damage", { perSecond: damageView.perSecond });
      el.damageDraw();
    };
    el.addEventListener("click", act);
    el.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target.matches("[data-player]")) { e.preventDefault(); act(e); } });
    el.addEventListener("change", (e) => { if (e.target.matches("[data-monster]")) { state.monster = e.target.value; el.damageDraw(); } });
  }
  el.damageDraw = draw;
  draw();
}

function monsterBody(t) {
  const knowsDef = !!(t.known && t.known.def);
  const meters = [attackMeter("Weapon Skills", t.ws, knowsDef), attackMeter("Melee", t.melee, knowsDef)].concat((t.accuracy || []).map(handMeter));
  const tips = t.suggestions.map(tip).join("") || `<div class="muted small">Nothing to say yet: too few hits logged on this one.</div>`;
  let details = "";
  if (knowsDef) {
    details += contextTable("Weapon skills, by debuffs up", t.contexts.ws) + contextTable("Melee, by debuffs up", t.contexts.melee);
    if (t.ws && t.ws.by_name && t.ws.by_name.length) {
      details += `<h3 style="margin-top:1rem">By Weapon Skill</h3><div class="tablewrap"><table><tr><th>Weapon Skill</th><th class="r">Used</th><th class="r">Below Cap</th><th class="r">At Cap</th><th class="r">Typical Damage</th></tr>
        ${t.ws.by_name.map((w) => `<tr><td>${esc(w.ws)}</td><td class="r num">${num(w.n)}</td><td class="r num">${num(w.below)}</td><td class="r num">${num(w.capped)}</td><td class="r num">${num(w.damage)}</td></tr>`).join("")}</table></div>`;
    }
    if (t.unmeasured && t.unmeasured.length) details += `<p class="muted small">Not counted (no measurement yet): ${esc(t.unmeasured.join(", "))}. Its DEF was lower than shown while these were up.</p>`;
  }
  if (t.accuracy && t.accuracy.some((a) => a.verdict !== "few")) {
    details += `<h3 style="margin-top:1rem">Hit Rate</h3><div class="tablewrap"><table><tr><th>Hand</th><th class="r">Your Accuracy</th><th class="r">Its Evasion</th><th class="r">Expected</th><th class="r">Cap</th><th class="r">You Hit</th><th class="r">Which Only Proves</th></tr>
      ${t.accuracy.filter((a) => a.verdict !== "few").map((a) => `<tr><td>${a.both ? "Both" : a.hand === "main" ? "Main" : "Off"}</td><td class="r num">${num(a.accuracy)}</td>
        <td class="r num">${a.basis === "upper bound" ? "≤ " : ""}${num(a.evasion)}</td><td class="r num">${num(a.expected, 1)}%</td><td class="r num">${num(a.cap)}%</td>
        <td class="r num">${a.swings ? `${num(a.hits)} / ${num(a.swings)} (${num(a.observed, 1)}%)` : "?"}</td>
        <td class="r num">${a.swings ? `${num(a.observed_low)}–${num(a.observed_high)}%` : "?"}</td></tr>`).join("")}</table></div>
      <p class="muted small">"Expected" comes from your logged Accuracy against the monster's Evasion. Counting misses in one run is too noisy to act on, so it's only shown as a check.</p>`;
  }
  return `${conditionsBlock(t.conditions)}
    <div class="meters">${meters.join("")}</div><div class="list">${tips}</div>
    ${details ? `<details><summary>Show the Numbers</summary>${details}</details>` : ""}`;
}

// One line that says how the monster went, so a collapsed card is still worth reading.
function monsterVerdict(t) {
  const warn = t.suggestions.filter((s) => s.level === "warn");
  if (warn.length) return `<span class="verdict warn">${esc(warn[0].title)}${warn.length > 1 ? ` <span class="muted">+${warn.length - 1} more</span>` : ""}</span>`;
  if (t.suggestions.some((s) => s.level === "good")) return `<span class="verdict good">At the Caps</span>`;
  return `<span class="verdict muted">Nothing to Judge Yet</span>`;
}
// Collapsed by default; what's inside is only built when the card is first opened.
function monsterCard(t, open) {
  return `<details class="card monster" data-label="${esc(t.target)}" ${open ? "open" : ""}>
    <summary><div class="monster-head"><h3><a class="link" href="${monsterHref(t.target)}">${esc(t.target)}</a></h3>${known(t.known)}<span class="spacer"></span>
        <span class="muted small">${num(t.weapon_skills)} Weapon Skills · ${num(t.swings)} Swings</span></div>
      <div class="row" style="margin-top:.35rem">${monsterVerdict(t)}<span class="spacer"></span><span class="muted small more"></span></div></summary>
    <div class="monster-body">${open ? monsterBody(t) : ""}</div></details>`;
}

// What you'd eaten, what that food gives, and what it came to with your own numbers.
function foodLine(foods) {
  if (!foods || !foods.length) return "";
  return `<div class="chips" style="margin-top:.6rem">${foods.map((f) => {
    const share = f.share < 0.99 ? ` · ${Math.max(Math.round(f.share * 100), 1)}% of your hits` : "";
    if (!f.name) return `<span class="status k-other" title="The Food status was up, but the addon didn't see you eat it (eaten before it was loaded, or an addon older than 0.6.5)."><span>Food: Not Identified${share}</span></span>`;
    const gives = [f.attack_text ? `Attack ${f.attack_text}` : "", f.accuracy_text ? `Accuracy ${f.accuracy_text}` : ""].filter(Boolean).join(", ");
    const worth = [f.attack != null ? `+${num(f.attack)} Attack` : "", f.accuracy != null ? `+${num(f.accuracy)} Accuracy` : ""].filter(Boolean).join(", ");
    return `<span class="status k-attack" title="${esc(gives || "No Attack or Accuracy on this food")}"><span>${esc(f.name)}</span>
      <span class="fx">${esc(worth ? `about ${worth} for you` : "no Attack or Accuracy")}</span>${share ? `<span class="up">${esc(share.slice(3))}</span>` : ""}</span>`;
  }).join("")}</div>`;
}

// Points earned in the run (the best kind it earned: EP, then CP, then XP), with rates that
// count the time between kills, not just the fights.
function pointsCard(p) {
  if (!p) return "";
  const short = { ep: "EP", cp: "CP", xp: "XP", lp: "LP" }[p.kind] || p.kind.toUpperCase();
  const stat = (value, label) => `<div class="stat"><span class="v num">${value}</span><span class="muted small">${label}</span></div>`;
  const rate = (r) => (r ? `${compact(r.per_hour)}/hr` : "?");
  const span = p.stable && p.stable.seconds >= 3599 ? "last hour" : "whole run";
  const secs = (v) => (v < 90 ? `${num(v)} s` : duration(v));
  const current = p.current ? `now · ${num(p.current.points)} ${short}, ${secs(p.current.seconds)} after the kill before` : "now · needs a second kill";
  return `<div class="card"><h3>${esc(p.name)}</h3><div class="stats">
      ${stat(num(p.total), `${short} this run · ${num(p.kills)} kill${p.kills === 1 ? "" : "s"}`)}
      ${stat(rate(p.stable), `${short}/hr over the ${span}`)}
      ${stat(rate(p.current), current)}
      ${p.kill_seconds != null ? stat(secs(p.kill_seconds), "typical time between kills") : ""}</div>
    <p class="muted small" style="margin:0">Rates count the time between kills, downtime included, not just time spent fighting.</p></div>`;
}

// The questions a run couldn't answer from its logs. Answers are the uploader's word: each says
// whether the logs have borne it out since (by results, or by that player's own logged gear).
const ANSWER_STATES = { verified_gear: ["good", "Verified by Gear"], verified_results: ["good", "Verified by Results"],
                        unverified: ["info", "Unverified"], contradicted: ["warn", "Contradicted"] };
function askCard(found) {
  const qs = (found && found.questions) || [];
  if (!qs.length) return "";
  const rows = qs.map((q) => {
    const a = q.answer, pick = a || q.suggested || {};
    const state = a ? ANSWER_STATES[a.state] || ANSWER_STATES.unverified : null;
    const options = q.kind === "yes_no" ? ["yes", "no"] : q.options;
    const input = options ? `<select name="value" aria-label="${esc(q.title)}"><option value="">Choose…</option>${options.map((o) => `<option value="${esc(o)}" ${String(pick.value) === String(o) ? "selected" : ""}>${esc(o === "yes" ? "Yes" : o === "no" ? "No" : q.question.endsWith("_plus") ? `+${o}` : o)}</option>`).join("")}</select>`
      : `<input type="number" name="value" min="1" max="999" inputmode="numeric" value="${esc(pick.value || "")}" aria-label="${esc(q.title)}">`;
    // Who it was comes from the logs (who cast it), so it's only picked where there was more than one.
    const cast = q.who || [], one = cast.length === 1 ? cast[0] : "";
    const who = cast.length > 1 ? `<select name="player" aria-label="Which ${esc(q.role)}"><option value="">Which ${esc(q.role)}?</option>${cast.map((p) => `<option ${pick.player === p ? "selected" : ""}>${esc(p)}</option>`).join("")}</select>`
      : one || (a && a.player) ? `<input type="hidden" name="player" value="${esc(one || a.player)}">` : "";
    const head = `<div class="ask-head"><b>${esc(q.title)}</b>${cast.length ? ` <span class="muted small">${cast.map(esc).join(", ")}</span>` : ""}${state ? ` <span class="badge ${state[0]}">${state[1]}</span>` : ""}</div>
      <div class="muted small">${esc(q.why)}${q.measured != null && a ? ` The logs measured: ${esc(String(q.measured))}.` : ""}</div>
      ${a && a.note ? `<div class="small ${a.state === "contradicted" ? "warn-text" : "muted"}">${esc(a.note)}</div>` : ""}
      ${!a && q.suggested ? `<div class="muted small">Last time you said ${esc(q.suggested.value)}${q.suggested.player ? ` for ${esc(q.suggested.player)}` : ""}.</div>` : ""}`;
    if (!found.can_answer) return `<div class="ask">${head}${a ? `<div class="small">Said: <b>${esc(a.value)}</b>${a.player ? ` for ${esc(a.player)}` : ""}</div>` : ""}</div>`;
    return `<form class="ask" data-q="${esc(q.question)}" data-s="${esc(q.subject)}">${head}
      <div class="ask-row">${who}${input}<button class="button small" type="submit">${a ? "Update" : "Save"}</button>${a ? `<button class="button small ghost" type="submit" data-clear>Clear</button>` : ""}</div></form>`;
  }).join("");
  return `<div class="card"><h3>Help Fill This In</h3><p class="muted small" style="margin:.2rem 0 .6rem">What this run couldn't tell from its logs. Answers count as unverified until a later measurement or that player's own logged gear bears them out.</p>
    <div class="list">${rows}</div></div>`;
}

// A run is asked for in pieces, each filling its own part of the page as it arrives: the overview
// (who, when, food, group damage) and one request per monster. Nothing waits for anything else,
// and while the run is still going the pieces are asked for again and only what changed is redrawn.
async function runPage(token, slug) {
  // A run is opened by its link: a random name, so it can be shared but not found by guessing.
  const query = `run=${encodeURIComponent(slug)}`;
  const run = seenRuns[slug];
  view.innerHTML = `<p class="row"><a class="link" href="#/">‹ Runs</a><span class="spacer"></span>
      <button class="button small" data-copy="${esc(location.href)}" title="Anyone with this link can open the run">Copy Link</button>
      <button class="button small danger" id="r-delete" hidden>Delete Run</button></p><p class="err small" id="r-delete-error" role="alert"></p>
    <h1 id="r-title">Run</h1><div class="muted" id="r-sub">${progressLine({ state: "loading" }, "Loading the run")}</div><div id="r-food"></div>
    <div class="list" style="margin-top:1rem"><div id="r-points"></div><div id="r-group"></div><div id="r-ask"></div><div id="r-top"></div>
      <div class="row" id="r-order-row" hidden><span class="muted small" id="r-order-text"></span><span class="spacer"></span>
        <button class="button small icon" id="r-order" aria-label="Reverse the order of the monsters" title="Reverse the order">⇅</button></div>
      <div class="list" id="r-monsters"></div></div>
    <p class="muted small" style="margin-top:1.5rem">Every number here is your logged Attack and Accuracy checked against the monster's DEF and Evasion with the debuffs that were up at that moment.</p>`;
  const grow = () => requestAnimationFrame(() => view.querySelectorAll(".bar .fill, .damage .fill").forEach((f) => (f.style.width = `${f.dataset.w}%`)));
  const monsters = new Map();   // monster name -> { name, slot, entries, text, end, role, section, damage, requested }
  // Monsters are listed by when you last hit them: the latest at the top, unless reversed. In a
  // Dynamis or Sortie run they're also split into waves or sectors, with each one's ordinary
  // monsters folded into a single "Trash" block that only loads its cards when opened.
  let oldestFirst = store.get("slog-run-order") === "oldest";
  const heads = new Map(), blocks = new Map();
  const sectionHead = (key, members) => {
    if (!heads.has(key)) { const el = document.createElement("div"); el.className = "section-head"; heads.set(key, el); }
    const el = heads.get(key), bosses = members.filter((m) => m.role === "boss").length, nms = members.filter((m) => m.role === "nm").length;
    el.innerHTML = `<h3>${esc(key)}</h3><span class="muted small nowrap">${num(members.length)} Monster${members.length === 1 ? "" : "s"}${bosses ? ` · ${num(bosses)} Boss${bosses === 1 ? "" : "es"}` : ""}${nms ? ` · ${num(nms)} NM${nms === 1 ? "" : "s"}` : ""}</span>`;
    return el;
  };
  const trashBlock = (key, trash) => {
    if (!blocks.has(key)) {
      const el = document.createElement("details");
      el.className = "card trash";
      el.innerHTML = `<summary><div class="monster-head"><h3>Trash</h3><span class="muted small nowrap" data-count></span><span class="spacer"></span><span class="muted small more"></span></div></summary><div class="list trash-list"></div>`;
      el.addEventListener("toggle", () => { if (el.open) el.members.filter((m) => !m.requested && !m.party).forEach((m) => loadMonster(m.name)); });
      blocks.set(key, el);
    }
    const el = blocks.get(key), list = el.querySelector(".trash-list");
    el.members = trash;
    const damage = trash.reduce((total, m) => total + (m.damage || 0), 0);
    el.querySelector("[data-count]").textContent = `${num(trash.length)} Monster${trash.length === 1 ? "" : "s"}${damage ? ` · ${compact(damage)} Damage` : ""}`;
    trash.forEach((m, i) => { if (list.children[i] !== m.slot) list.insertBefore(m.slot, list.children[i] || null); });
    if (el.open) trash.filter((m) => !m.requested && !m.party).forEach((m) => loadMonster(m.name));
    return el;
  };
  const reorder = () => {
    const items = [...monsters.values()], root = $("r-monsters"), way = oldestFirst ? 1 : -1;
    const byEnd = (a, b) => ((a.end ?? Infinity) - (b.end ?? Infinity)) * way;
    $("r-order-row").hidden = items.length < 2;
    $("r-order-text").textContent = oldestFirst ? "First Fought at the Top" : "Last Fought at the Top";
    const want = [];
    if (!items.some((m) => m.role)) {
      items.sort(byEnd).forEach((m) => want.push(m.slot));
    } else {
      const sections = new Map();
      items.forEach((m) => { const key = m.section || ""; if (!sections.has(key)) sections.set(key, []); sections.get(key).push(m); });
      const latest = (key) => ({ end: Math.max(...sections.get(key).map((m) => m.end ?? 0)) });
      [...sections.keys()].sort((x, y) => byEnd(latest(x), latest(y))).forEach((key) => {
        const members = sections.get(key), trash = members.filter((m) => m.role === "trash").sort(byEnd);
        if (key) want.push(sectionHead(key, members));
        members.filter((m) => m.role !== "trash").sort(byEnd).forEach((m) => want.push(m.slot));
        if (trash.length) want.push(trashBlock(key, trash));
      });
    }
    want.forEach((el, i) => { if (root.children[i] !== el) root.insertBefore(el, root.children[i] || null); });
    while (root.children.length > want.length) root.removeChild(root.lastChild);
  };
  $("r-order").onclick = () => { oldestFirst = !oldestFirst; store.set("slog-run-order", oldestFirst ? "oldest" : "newest"); reorder(); };
  let expected = null, lastEnd = run ? run.last : 0;
  $("r-delete").onclick = async () => {
    if (!confirm(`Delete this run? Its link stops working, and this can't be undone here. The hits still count in the monster estimates.`)) return;
    $("r-delete").disabled = true;
    try { await post("api/runs/delete", { runs: [slug] }); }
    catch (problem) { $("r-delete-error").textContent = problem.detail || "That didn't work. Try again."; $("r-delete").disabled = false; return; }
    delete seenRuns[slug];
    await loadAccount();
    go("#/");
  };

  const head = (zones, player, job, start, end) => {
    const w = when(start);
    $("r-title").textContent = (zones || []).join(", ") || "Run";
    $("r-sub").textContent = `${player || ""} · ${job || "?"} · ${w.full}, ${w.time} · ${duration(end - start)}`;
  };
  // What to change, across the monsters that have arrived so far.
  const drawTop = () => {
    const loaded = [...monsters.values()].filter((m) => m.entries).flatMap((m) => m.entries);
    const pending = [...monsters.values()].some((m) => m.requested && !m.entries);
    const warn = loaded.flatMap((t) => t.suggestions.filter((s) => s.level === "warn").map((s) => ({ title: s.title, target: t.target }))).slice(0, 3);
    let html = "";
    if (warn.length) {
      if (loaded.length > 1 || pending) html = `<div class="card"><h3>What to Change</h3><div class="list" style="margin-top:.5rem">${warn.map((s) =>
        `<div class="tip warn"><span class="title">${esc(s.title)}</span> <span class="muted small">on ${esc(s.target)}</span></div>`).join("")}</div></div>`;
    } else if (!pending && loaded.length) {
      html = loaded.some((t) => t.suggestions.some((s) => s.level === "good"))
        ? `<div class="card"><div class="tip good"><div class="title">Nothing to Change</div><div class="muted small">On every monster we know well enough, you were at the caps.</div></div></div>`
        : `<div class="card"><div class="tip info"><div class="title">Still Learning These Monsters</div><div class="muted small">Advice appears once their DEF and Evasion are pinned down. Every hit you log gets it there faster.</div></div></div>`;
    }
    if ($("r-top").innerHTML !== html) $("r-top").innerHTML = html;
  };
  // A monster's place on the page: a placeholder until its card is asked for and arrives.
  const ensure = (name) => {
    if (!monsters.has(name)) {
      const slot = document.createElement("div");
      slot.className = "list";
      slot.innerHTML = `<div class="card monster pending"><div class="monster-head"><h3>${esc(name)}</h3><span class="spacer"></span><span class="muted small">Working It Out…</span></div></div>`;
      $("r-monsters").appendChild(slot);
      monsters.set(name, { name, slot, entries: null, text: "", end: null, role: null, section: null, damage: 0, requested: false });
    }
    return monsters.get(name);
  };
  // A monster only the rest of the party fought: what they dealt it and what it did to you, no card of yours.
  const drawParty = (item) => {
    // The fight as the party had it, shown in full: what everyone dealt, took and healed.
    const rows = fightRows(item.label, fightData), total = (key) => rows.reduce((n, r) => n + r[key], 0);
    const line = [["Dealt", total("dealt"), ""], ["Taken", total("taken"), "total-taken"], ["Healed", total("healed"), "total-healed"]]
      .filter(([, v]) => v).map(([label, v, cls]) => `<span class="${cls}">${num(v)} ${label}</span>`).join(" · ");
    const html = `<div class="card monster theirs"><div class="monster-head"><h3><a class="link" href="${monsterHref(item.name)}">${esc(item.name)}</a></h3>
        <span class="spacer"></span><span class="muted small">${line}</span></div>
      <div class="monster-body">${fightTable(item.label, fightData)}</div></div>`;
    if (item.text !== html) { item.slot.innerHTML = html; item.text = html; item.entries = []; }
  };
  const loadMonster = async (name) => {
    const item = ensure(name);
    item.requested = true;
    clearTimeout(item.retry);
    let data;
    try { data = await api(`api/report/monster?${query}&target=${encodeURIComponent(name)}`); }
    catch (e) { if (!item.entries && token === renderToken) item.slot.querySelector(".muted").textContent = "Couldn't load this one."; return; }
    if (token !== renderToken) return;
    // Still being worked out: show how far along (over the last version, if there is one) and ask again soon.
    const b = data.building;
    if (b && b.error) {
      if (!item.entries) item.slot.querySelector(".muted").textContent = "Couldn't work this one out. It'll be tried again.";
    } else if (b) {
      item.retry = setTimeout(() => loadMonster(name), 2000);
      timers.push(item.retry);
      if (!data.entries.length) {
        const card = item.slot.querySelector(".card.pending");
        if (card) {
          card.querySelector(".muted").textContent = "";
          let line = card.querySelector(".jobline");
          if (line) line.outerHTML = progressLine(b); else card.insertAdjacentHTML("beforeend", progressLine(b));
        }
        showFit();
        return;
      }
    }
    // Over the cards while a newer version is on its way (after any redraw, which would wipe it).
    const mark = () => {
      item.slot.querySelectorAll(":scope > .jobline").forEach((line) => line.remove());
      if (b && !b.error && data.entries.length) item.slot.insertAdjacentHTML("afterbegin", progressLine(b, "Updating with your newest hits"));
    };
    if (!data.entries.length && item.party) { drawParty(item); return; }   // asked for before the overview said whose it was
    const text = JSON.stringify(data.entries);
    if (text === item.text) { mark(); return; }   // nothing new for this monster: leave its card (and whether it's open) alone
    const open = new Set([...item.slot.querySelectorAll("details.monster[open]")].map((card) => card.dataset.label));
    const first = !item.entries;
    item.entries = data.entries; item.text = text;
    if (data.entries.length) item.end = Math.max(...data.entries.map((t) => t.end));
    const alone = (expected ? expected.length : monsters.size) === 1;
    item.slot.innerHTML = data.entries.map((t) => monsterCard(t, open.has(t.target) || (first && alone))).join("");
    mark();
    item.slot.querySelectorAll("details.monster").forEach((card) => card.addEventListener("toggle", () => {
      const body = card.querySelector(".monster-body");
      if (card.open && !body.innerHTML) { body.innerHTML = monsterBody(item.entries.find((t) => t.target === card.dataset.label)); addFight(card); grow(); }
    }));
    grow();
    drawTop();
    reorder();
  };
  let groupText = "", overviewRetry = null, fightData = { group: null, fights: {} };
  // The party's side of a fight, under your own card for that monster.
  const addFight = (card) => {
    const body = card.querySelector(".monster-body");
    if (body && body.innerHTML && !body.querySelector(".fight")) body.insertAdjacentHTML("beforeend", fightTable(card.dataset.label, fightData));
  };
  const drawGroupCard = (group, support, sets) => {
    const text = JSON.stringify([group || null, support || null, fightData.fights, sets || null]);
    if (text === groupText) return;
    groupText = text;
    mountDamage($("r-group"), group, grow, support, fightData.fights, sets);
  };
  // What the run couldn't tell from its logs, for its uploader to fill in after the fact.
  let askText = "";
  const loadAnswers = async () => {
    let found;
    try { found = await api(`api/report/answers?${query}`); } catch (e) { return; }
    if (token !== renderToken) return;
    $("r-delete").hidden = !found.can_answer;   // its uploader's to delete, as to answer for
    const text = JSON.stringify(found);
    if (text === askText) return;
    askText = text;
    $("r-ask").innerHTML = askCard(found);
    $("r-ask").querySelectorAll("form[data-q]").forEach((form) => (form.onsubmit = async (e) => {
      e.preventDefault();
      const clear = e.submitter && e.submitter.dataset.clear != null;
      const value = clear ? null : form.elements.value.value;
      if (!clear && value === "") return;
      busy(form, clear ? "Clearing…" : "Saving…");
      try {
        await post("api/report/answer", { run: slug, question: form.dataset.q, subject: form.dataset.s,
                                          player: form.elements.player ? form.elements.player.value : null, value });
      } catch (err) { form.insertAdjacentHTML("beforeend", `<p class="note warn small">${esc(err.message || "Couldn't save that.")}</p>`); }
      askText = "";
      loadAnswers();
      monsters.forEach((item) => { if (item.requested && !item.party) loadMonster(item.name); });
      if (form.dataset.q === "run_level") loadOverview();
    }));
  };
  const loadOverview = async () => {
    let overview;
    try { overview = await api(`api/report/overview?${query}`); }
    catch (e) { if (token === renderToken && !expected) $("r-sub").innerHTML = `That run couldn't be loaded. <a class="link" href="#/">Back to runs</a>`; return; }
    if (token !== renderToken) return;
    showFit();
    clearTimeout(overviewRetry);
    if (overview.building && !overview.building.error) {
      overviewRetry = setTimeout(loadOverview, 2000);
      timers.push(overviewRetry);
      if (overview.rows == null) {   // nothing saved yet: say how far along the run is instead
        $("r-sub").innerHTML = progressLine(overview.building, overview.building.stage ? null : "Reading the run");
        return;
      }
    }
    expected = [...new Set(overview.monsters.map((m) => m.name))];
    if (!overview.player) { $("r-sub").textContent = "Nothing of yours was logged in this run."; return; }
    lastEnd = overview.end;
    head(overview.zones, overview.player, overview.job, overview.start, overview.end);
    const food = foodLine(overview.food);
    if ($("r-food").innerHTML !== food) $("r-food").innerHTML = food;
    const points = pointsCard(overview.points);
    if ($("r-points").innerHTML !== points) $("r-points").innerHTML = points;
    fightData = { group: overview.group, fights: overview.fights || {} };
    loadAnswers();
    drawGroupCard(overview.group, overview.support, overview.sets);
    view.querySelectorAll("details.monster[open]:not(.theirs)").forEach(addFight);   // opened before the overview came
    monsters.forEach((item) => (item.damage = 0));
    overview.monsters.forEach((m) => {
      const item = ensure(m.name);
      item.end = Math.max(item.end ?? 0, m.end);
      item.role = m.role || null; item.section = m.section || null;
      item.damage += ((overview.group && overview.group.targets[m.target]) || {}).total || 0;
      if (m.yours === false) {
        item.party = true; item.dealt = item.damage; item.label = m.target;
        drawParty(item);
      }
    });
    // Bosses, and everything in a run that isn't grouped, load now; trash waits until its block is opened.
    monsters.forEach((item) => { if (!item.requested && !item.party && item.role !== "trash") loadMonster(item.name); });
    reorder();
    drawTop();
  };

  if (run) {
    head(run.zones, run.player, run.jobs.join(", "), run.start, run.last);
    // An event run waits for the overview to say which monsters are trash; any other run asks for every card at once.
    const event = run.zones.some((zone) => /^Dynamis - .*\[D\]$|^Outer Ra'Kaznar \[U\d\]$/.test(zone));
    run.targets.forEach(event ? ensure : loadMonster);
    reorder();
  }
  loadOverview();
  // A run that's still being fought: ask again every 20 s. Each piece comes straight back
  // unless that monster (or the run) has new rows, and only then is its section redrawn.
  every(20000, () => {
    if (token !== renderToken || Date.now() / 1000 - lastEnd > 900) return;
    loadOverview();
    monsters.forEach((item) => { if (item.requested && !item.party) loadMonster(item.name); });
  });
}

// ---------------------------------------------------------------- bestiary
const monsterHref = (name) => `#/monster/${encodeURIComponent(name)}`;
const baseName = (name) => name.split(" @ ")[0].split(" [")[0];

// Where the monster stands. DEF is final after one locked fit (Attack is read from the game);
// Evasion needs two players who agree, because Accuracy is typed in or read from /checkparam.
function monsterState(p) {
  const defDone = p.def_state === "verified", evaDone = p.eva_state === "verified";
  if (defDone && evaDone) return { rank: 3, text: "Verified", cls: "good", title: "DEF and Evasion are final. No more data is needed for this monster." };
  if (defDone) return { rank: 2, text: "DEF Verified", cls: "good", title: p.eva_state === "measured" ? "Evasion has been measured by one player and needs a second to agree." : "Evasion is still being measured." };
  if (p.def) return { rank: 1, text: p.confident ? "Pinned Down" : "Rough", cls: p.confident ? "good" : "warn", title: "Still being measured." };
  return { rank: 0, text: "Learning", cls: "", title: "Not enough hits logged yet." };
}
function monsterBadge(p) {
  const state = monsterState(p);
  return `<span class="badge ${state.cls}" title="${esc(state.title)}">${state.text}</span>`;
}
const evaText = (p) => (p.eva ? num(p.eva) : p.eva_max ? `≤ ${num(p.eva_max)}` : "?");

// Columns of the list: how to print a cell and what to sort it by. Text sorts A to Z first,
// numbers largest first; unknowns always go last.
const COLUMNS = [
  { id: "name", label: "Monster", text: true, key: (p) => p.target.toLowerCase(),
    cell: (p) => `<a class="link strong" href="${monsterHref(p.target)}">${esc(p.target)}</a>` },
  { id: "zone", label: "Zone", text: true, key: (p) => (p.zones || []).join(", ").toLowerCase() || null, cell: (p) => esc((p.zones || []).join(", ") || "?") },
  { id: "family", label: "Family", text: true, key: (p) => (p.family && p.family !== "Not Listed" ? p.family.toLowerCase() : null), cell: (p) => esc(p.family || "Not Listed") },
  { id: "def", label: "DEF", num: true, key: (p) => p.def || null, cell: (p) => (p.def ? `${p.confident ? "" : "~"}${num(p.def)}` : "?") },
  { id: "eva", label: "Evasion", num: true, key: (p) => p.eva || p.eva_max || null, cell: (p) => evaText(p) },
  { id: "hp", label: "HP", num: true, key: (p) => p.hp || null, cell: (p) => { const hp = hpText(p); return hp ? esc(hp.value) : "?"; } },
  { id: "state", label: "Status", key: (p) => monsterState(p).rank, cell: (p) => monsterBadge(p) },
  { id: "seen", label: "Last Logged", num: true, key: (p) => p.last_seen || null, cell: (p) => (p.last_seen ? esc(ago(Date.now() / 1000 - p.last_seen)) : "?") },
];
// The three ways to browse. A grouped tab leaves out the column it's grouped by.
const TABS = [
  { id: "zone", label: "By Zone", hide: "zone", folds: true, groups: (p) => ((p.zones || []).length ? p.zones : ["Zone Not Logged"]), last: "Zone Not Logged" },
  { id: "family", label: "By Family", hide: "family", folds: true, groups: (p) => [p.family || "Not Listed"], last: "Not Listed" },
  // By first letter, always open, with an index to jump with. Names that start with a digit (or anything else) go under # at the end.
  { id: "name", label: "A to Z", index: true, groups: (p) => [letterOf(p.target)], last: "#" },
];
const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ#".split("");
const letterOf = (name) => { const first = name.trim().charAt(0).toUpperCase(); return first >= "A" && first <= "Z" ? first : "#"; };
const bestiary = Object.assign({ tab: "zone", sort: "name", flip: false, q: "" }, store.get("slog-bestiary") || {});
const openGroups = { zone: new Set(), family: new Set() };   // which groups are open on each grouped tab
const bestiaryTab = () => TABS.find((t) => t.id === bestiary.tab) || TABS[0];
const bestiaryColumns = () => COLUMNS.filter((c) => c.id !== bestiaryTab().hide);

function bestiaryRows(profiles) {
  const tab = bestiaryTab(), columns = bestiaryColumns();
  const column = COLUMNS.find((c) => c.id === bestiary.sort) || COLUMNS[0];
  const q = bestiary.q.trim().toLowerCase();
  const list = profiles.filter((p) => !q || [p.target, p.family || ""].concat(p.zones || []).some((text) => text.toLowerCase().includes(q)));
  const direction = (column.text ? 1 : -1) * (bestiary.flip ? -1 : 1);
  list.sort((a, b) => {
    const x = column.key(a), y = column.key(b);
    if (x == null || y == null) return (x == null) - (y == null) || a.target.localeCompare(b.target);
    return (x < y ? -1 : x > y ? 1 : 0) * direction || a.target.localeCompare(b.target);
  });
  if (!list.length) return `<tr><td colspan="${columns.length}" class="muted">Nothing matches "${esc(bestiary.q)}".</td></tr>`;
  const row = (p) => `<tr>${columns.map((c) => `<td class="${c.num ? "r num" : ""}">${c.cell(p)}</td>`).join("")}</tr>`;
  const groups = new Map();
  list.forEach((p) => tab.groups(p).forEach((name) => groups.set(name, (groups.get(name) || []).concat([p]))));
  const names = [...groups.keys()].sort((a, b) => (a === tab.last) - (b === tab.last) || a.localeCompare(b));
  // Groups start closed: you pick the zone or family first, then open it. A search opens what it finds.
  if (!tab.folds) return names.map((name) => `<tr class="group" id="letter-${name === "#" ? "num" : name}"><th colspan="${columns.length}" scope="colgroup">${esc(name)}
    <span class="muted">${num(groups.get(name).length)}</span></th></tr>${groups.get(name).map(row).join("")}`).join("");
  const opened = openGroups[tab.id];
  return names.map((name) => {
    const open = !!q || opened.has(name);
    return `<tr class="group"><th colspan="${columns.length}" scope="colgroup"><button class="grouptoggle" data-group="${esc(name)}" aria-expanded="${open}">
      <span aria-hidden="true">${open ? "▾" : "▸"}</span> ${esc(name)} <span class="muted">${num(groups.get(name).length)}</span></button></th></tr>
    ${open ? groups.get(name).map(row).join("") : ""}`;
  }).join("");
}
// The jump index for the A to Z tab: every letter, with the ones that have no monster greyed out.
function bestiaryIndex() {
  if (!bestiaryTab().index) return "";
  return `<div class="letters" role="navigation" aria-label="Jump to a letter">${LETTERS.map((letter) => {
    const id = `letter-${letter === "#" ? "num" : letter}`;
    return `<button class="letter" data-letter="${id}" ${document.getElementById(id) ? "" : "disabled"}>${letter}</button>`;
  }).join("")}</div>`;
}
function bestiaryHead() {
  return `<tr>${bestiaryColumns().map((c) => {
    const on = c.id === bestiary.sort, down = on && (c.text ? bestiary.flip : !bestiary.flip);
    return `<th class="${c.num ? "r" : ""}" aria-sort="${on ? (down ? "descending" : "ascending") : "none"}">
      <button class="sort ${on ? "on" : ""}" data-sort="${c.id}">${c.label}<span aria-hidden="true">${on ? (down ? " ▾" : " ▴") : ""}</span></button></th>`;
  }).join("")}</tr>`;
}

async function monsters(token) {
  view.innerHTML = `<div class="empty">Loading…</div>`;
  let data;
  try { data = await api("api/profiles"); } catch (e) { view.innerHTML = `<div class="empty">Couldn't load the bestiary.</div>`; return; }
  if (token !== renderToken) return;
  showFit(data.fitting);
  const list = Object.values(data.profiles);
  if (!list.length) { view.innerHTML = `<h1>Bestiary</h1><div class="empty">${data.status === "fitting" ? "Working out the first estimates." : "Nothing logged yet."}</div>`; return; }
  const done = list.filter((p) => monsterState(p).rank >= 2).length;
  view.innerHTML = `<h1>Bestiary</h1><p class="muted">${num(list.length)} monster${list.length === 1 ? "" : "s"} measured from everyone's hits, ${num(done)} with a final DEF.</p>
    <div class="card" style="margin-top:1rem">
      <div class="row"><div class="chips" role="tablist" aria-label="Browse by">${TABS.map((t) => `<button class="toggle" role="tab" data-tab="${t.id}">${t.label}</button>`).join("")}</div>
        <span class="spacer"></span>
        <input type="text" id="b-find" placeholder="Find a Monster, Zone or Family" value="${esc(bestiary.q)}" aria-label="Find a monster, zone or family" style="max-width:18rem"></div>
      <div id="b-index"></div>
      <div class="tablewrap"><table class="bestiary"><thead id="b-head"></thead><tbody id="b-rows"></tbody></table></div></div>
    <p class="muted small" style="margin-top:1.5rem"><a class="link" href="data">Model details</a>: every fit, segment check, anomaly and damage spread behind these numbers.</p>`;
  const draw = () => {
    store.set("slog-bestiary", bestiary);
    if (!bestiaryColumns().some((c) => c.id === bestiary.sort)) bestiary.sort = "name";   // that column isn't shown on this tab
    view.querySelectorAll("[data-tab]").forEach((b) => { const on = b.dataset.tab === bestiaryTab().id; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); });
    $("b-head").innerHTML = bestiaryHead();
    $("b-rows").innerHTML = bestiaryRows(list);
    $("b-index").innerHTML = bestiaryIndex();
    view.querySelectorAll("[data-sort]").forEach((b) => (b.onclick = () => {
      bestiary.flip = bestiary.sort === b.dataset.sort ? !bestiary.flip : false;
      bestiary.sort = b.dataset.sort;
      draw();
    }));
  };
  view.querySelectorAll("[data-tab]").forEach((b) => (b.onclick = () => {
    bestiary.tab = b.dataset.tab;
    if (bestiaryTab().index) { bestiary.sort = "name"; bestiary.flip = false; }   // A to Z opens in name order
    draw();
  }));
  $("b-rows").onclick = (e) => {
    const button = e.target.closest("[data-group]");
    if (!button) return;
    const opened = openGroups[bestiaryTab().id];
    opened.has(button.dataset.group) ? opened.delete(button.dataset.group) : opened.add(button.dataset.group);
    $("b-rows").innerHTML = bestiaryRows(list);
  };
  $("b-find").oninput = (e) => { bestiary.q = e.target.value; store.set("slog-bestiary", bestiary); $("b-rows").innerHTML = bestiaryRows(list); $("b-index").innerHTML = bestiaryIndex(); };
  $("b-index").onclick = (e) => {
    const button = e.target.closest("[data-letter]");
    const row = button && document.getElementById(button.dataset.letter);
    if (row) row.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  draw();
}

async function monsterPage(token, name) {
  view.innerHTML = `<div class="empty">Loading…</div>`;
  let data;
  try { data = await api("api/profiles"); } catch (e) { view.innerHTML = `<div class="empty">Couldn't load this monster.</div>`; return; }
  if (token !== renderToken) return;
  showFit(data.fitting);
  const back = `<a class="link small" href="#/monsters">‹ Bestiary</a>`;
  const p = data.profiles[name] || Object.values(data.profiles).find((x) => baseName(x.target) === name);
  if (!p) { view.innerHTML = `${back}<h1>${esc(name)}</h1><div class="empty">Nothing is known about this one yet. It shows up here once someone has logged hits on it.</div>`; return; }
  let runs = [];
  if (me) { try { runs = await api(`api/runs?uploader=${encodeURIComponent(me.uploader)}`); } catch (e) {} }
  if (token !== renderToken) return;
  runs = runs.filter((r) => r.player === me.player && r.targets.includes(baseName(p.target))).slice(0, 8);

  const by = (state, players) => state === "verified" ? "verified" : state === "measured" ? `from ${players.length === 1 ? esc(players[0]) : "one player"} only` : "";
  const sub = (label, extra) => [label, extra].filter(Boolean).join(" · ");
  const def = p.def ? `<div class="stat"><span class="v num">${p.confident ? "" : "~"}${num(p.def)}</span><span class="muted small">${sub(`DEF · ${num(p.def_low)}–${num(p.def_high)}`, by(p.def_state, p.def_measured_by || []))}</span></div>`
    : `<div class="stat"><span class="v muted">?</span><span class="muted small">DEF: ${esc((p.def_status || "need more hits").split(":")[0])}</span></div>`;
  const eva = p.eva ? `<div class="stat"><span class="v num">${num(p.eva)}</span><span class="muted small">${sub("Evasion", by(p.eva_state, p.eva_measured_by || []))}</span></div>`
    : p.eva_max ? `<div class="stat"><span class="v num">≤ ${num(p.eva_max)}</span><span class="muted small">Evasion (upper limit: everyone was at the hit cap)</span></div>`
    : `<div class="stat"><span class="v muted">?</span><span class="muted small">Evasion: need more swings</span></div>`;
  const hpInfo = hpText(p);
  const hp = hpInfo ? `<div class="stat" title="${esc(hpInfo.title)}"><span class="v num">${esc(hpInfo.value)}</span><span class="muted small">${esc(hpInfo.note)}</span></div>` : "";

  const signed = (v, digits) => `${v > 0 ? "+" : ""}${num(v, digits)}`;
  const effects = Object.entries(p.def_effects || {}).map(([tag, pct]) => [tag, `${signed(pct, 1)}% DEF`, ""])
    .concat(Object.entries(p.def_variable || {}).map(([tag, seen]) => [tag, `${rangeText([seen.strongest, seen.weakest])} DEF`,
      `Varies with who casts it. Measured ${seen.applications.length} time${seen.applications.length === 1 ? "" : "s"}.`]))
    .concat(Object.entries(p.eva_effects || {}).map(([tag, off]) => [tag, `${signed(off)} Evasion`, ""]))
    .concat(Object.entries(p.eva_variable || {}).map(([tag, seen]) => [tag, `${rangeText([seen.strongest, seen.weakest], "")} Evasion`,
      `Varies with who casts it. Measured ${seen.applications.length} time${seen.applications.length === 1 ? "" : "s"}.`]));
  const debuffs = effects.length
    ? `<div class="tablewrap"><table><tr><th>Debuff</th><th class="r">Effect</th><th></th></tr>
        ${effects.map(([tag, text, note]) => `<tr><td>${esc(tag)}</td><td class="r num">${esc(text)}</td><td class="muted small">${esc(note)}</td></tr>`).join("")}</table></div>`
    : `<div class="muted small">No debuff has been measured on it yet.</div>`;
  const rates = (data.debuff_rates || []).filter((r) => r.target === p.target && r.land_rate != null);
  const landing = rates.length ? `<div class="card"><h3>How Often Debuffs Land</h3><div class="tablewrap"><table><tr><th>Action</th><th class="r">Tries</th><th class="r">Landed</th><th class="r">Resisted</th><th class="r">Missed</th></tr>
    ${rates.map((r) => `<tr><td>${esc(r.action)}</td><td class="r num">${num(r.casts)}</td><td class="r num">${num(r.land_rate)}%</td><td class="r num">${num(r.resisted + r.no_effect)}</td><td class="r num">${num(r.missed)}</td></tr>`).join("")}</table></div></div>` : "";
  const mine = runs.length ? `<div class="card"><h3>Your Runs Against It</h3><div class="list" style="gap:.3rem">
    ${runs.map((r) => { const w = when(r.start); return `<a class="link" href="#/run/${encodeURIComponent(r.slug)}">${esc(w.weekday)} ${w.day} ${esc(w.month)}, ${esc(w.time)} · ${esc(r.zones.join(", ") || "Unknown Area")} · ${esc(r.jobs.join(", ") || "?")}</a>`; }).join("")}</div></div>` : "";
  const facts = [p.family && p.family !== "Not Listed" ? `${p.family}${p.type ? ` (${p.type})` : ""}` : "", (p.zones || []).join(", "), p.last_seen ? `last logged ${ago(Date.now() / 1000 - p.last_seen)}` : "",
                 `${num(p.hits)} hits and ${num(p.swings)} swings logged`].filter(Boolean).join(" · ");

  // What BG-Wiki lists it as weak and strong against: its own page, else its family's.
  // Each element in its own colour (weapon types like Slashing stay plain).
  const named = (name) => ELEMENT_NAMES.has(name) ? `<span class="el el-${name.toLowerCase()}"><i aria-hidden="true"></i>${esc(name)}</span>` : esc(name);
  const side = (title, items) => `<div class="tablewrap"><table class="mini"><tr><th>${esc(title)}</th><th class="r">Damage It Takes</th></tr>
    ${(items.length ? items : [{ name: "Nothing Listed" }]).map((i) => `<tr><td>${named(i.name)}</td><td class="r num">${esc(i.amount || "–")}</td></tr>`).join("")}</table></div>`;
  const r = p.resist;
  const resist = !r ? `<div class="muted small">BG-Wiki doesn't list what this one is weak or strong against.</div>`
    : `<div class="resist">${side("Weak Against", r.weak)}${side("Strong Against", r.strong)}</div>
       <p class="muted small" style="margin:.7rem 0 0">${esc(r.from === "family" ? `From BG-Wiki's page for the ${p.family} family; this monster has no listing of its own.` : "From this monster's page on BG-Wiki.")}
         ${r.variations > 1 ? esc(` It lists ${r.variations} variations, so only what all of them share is shown.`) : ""} Compared with normal damage.</p>`;

  view.innerHTML = `${back}
    <div class="monster-head" style="margin-top:.4rem"><h1 style="margin:0">${esc(p.target)}</h1>${monsterBadge(p)}</div>
    <p class="muted">${esc(facts)}</p>
    <div class="list rise" style="margin-top:1rem">
      <div class="card"><div class="stats">${def}${eva}${hp}</div>
        ${(p.notes || []).map((n) => `<div class="note warn small">${esc(n)}</div>`).join("")}</div>
      <div class="card"><h3>Weaknesses and Strengths</h3>${resist}</div>
      <div class="card"><h3>Debuffs Measured on It</h3>${debuffs}</div>
      ${landing}${mine}</div>`;
}

const ELEMENT_NAMES = new Set(["Fire", "Ice", "Wind", "Earth", "Thunder", "Water", "Light", "Dark"]);

// ---------------------------------------------------------------- benchmark
// A fight on something weak enough that every hit is capped says nothing about the monster and
// everything about the player. One card per weapon and job.
function benchmarkCard(b) {
  const w = when(b.end);
  const range = (low, high) => `${num(low)}–${num(high)}`;
  const pct = (v, digits = 0) => (v == null ? "–" : `${num(v, digits)}%`);
  const capped = b.capped;
  const tiles = [
    capped ? [range(b.base_low, b.base_high), "Normal Hit at the Cap"] : null,
    capped && b.pdif ? [`${num(b.pdif, 2)} / ${num(b.pdif_cap, 2)}`, "pDIF / Assumed"] : null,
    [pct(b.crit_rate, 1), "Critical Hits"],
    capped && b.crit_multiplier ? [`× ${num(b.crit_multiplier, 2)}`, "Critical Hit Damage"] : null,
    capped ? [pct(b.double_rate, 1), "Double Damage Hits"] : null,
    capped && b.triple_rate ? [pct(b.triple_rate, 1), "Triple Damage Hits"] : null,
    capped && b.other_multiples && b.other_multiples["2.5"] ? [pct(b.other_multiples["2.5"], 1), "Hits at 2.5 Times"] : null,
    [pct(b.hit_rate, 1), "Hit Rate"],
    b.swings_per_round ? [num(b.swings_per_round, 2), "Swings Per Round"] : null,
    b.tp_per_hit ? [num(b.tp_per_hit, 1), "TP Per Hit"] : null,
  ];
  const hands = Object.entries(b.multi || {});
  const multi = hands.length ? subhead("Swings in One Round") + miniTable([b.h2h ? "Fist" : "Hand", "1 Swing", "2 Swings", "3 Swings", "4 or More"],
    hands.map(([hand, seen]) => [b.h2h ? (hand === "off" ? "Left" : "Right") : hand === "off" ? "Off Hand" : "Main Hand"].concat(["1", "2", "3", "4"].map((n) => (seen[n] ? pct(seen[n], 1) : "–"))))) : "";
  const steps = (k) => !capped ? "–" : !k.steps ? (k.counted >= 15 ? "Can't Tell" : "Too Few") : k.steps.length === 1 ? "None Seen"
    : k.steps.map((s) => `${s.extra ? `+${s.extra}` : "None"} ${pct(s.share * 100)}`).join(" · ");
  const skills = (b.weapon_skills || []).length ? subhead("Weapon Skills") + miniTable(["Weapon Skill", "Uses", "Typical", "Extra Hits"],
    b.weapon_skills.map((k) => [k.name, num(k.uses), k.typical ? num(k.typical) : "–", steps(k)])) : "";
  const note = !capped ? `<div class="note warn small">Your hits weren't capped on ${esc(b.target)}, so the damage figures are left out. The rates below don't depend on it.</div>`
    : b.pdif && b.pdif < b.pdif_cap * 0.97 ? `<div class="note warn small">The pDIF in effect is lower than the ${num(b.pdif_cap, 2)} the site assumes. Check the weapon DMG logged (${num(b.weapon_dmg)}), or the monster wasn't weak enough for maximum fSTR.</div>`
    : b.pdif && b.damage_limit > 1 ? `<div class="muted small" style="margin-top:.5rem">That's ${num(b.damage_limit, 1)}% over the base cap, which is what damage limit+ gear adds.</div>` : "";
  return `<div class="card bench"><div class="monster-head"><h3>${esc(b.weapon || "Unknown Weapon")}</h3>
      ${b.weapon_dmg ? `<span class="badge">DMG ${num(b.weapon_dmg)}</span>` : ""}<span class="badge">${esc(b.job || "?")}</span>
      <span class="badge ${capped ? "good" : "warn"}">${capped ? "Capped" : "Not Capped"}</span><span class="spacer"></span>
      <span class="muted small nowrap">${esc(b.target)} · ${num(b.rounds)} Rounds · ${esc(w.weekday)} ${w.day} ${esc(w.month)}</span></div>
    ${(b.buffs || []).length ? `<div class="chips" style="margin-top:.5rem">${b.buffs.slice(0, 8).map((name) => `<span class="status k-other"><span>${esc(name)}</span></span>`).join("")}</div>` : ""}
    ${tileRow(tiles)}${note}${multi}${skills}</div>`;
}
async function benchmarkPage(token, again = false) {
  if (!me) { view.innerHTML = `<h1>Benchmark</h1><div class="empty"><a class="link" href="#/">Pick your character</a> first.</div>`; return; }
  if (!again) view.innerHTML = `<h1>Benchmark</h1><div class="empty">Loading…</div>`;
  let data;
  try { data = await api(`api/benchmark?uploader=${encodeURIComponent(me.uploader)}&player=${encodeURIComponent(me.player)}`); }
  catch (e) { view.innerHTML = `<h1>Benchmark</h1><div class="empty">Couldn't load your benchmarks.</div>`; return; }
  if (token !== renderToken) return;
  if (data.building && !data.building.error) timers.push(setTimeout(() => token === renderToken && benchmarkPage(token, true), 2000));
  const how = `<div class="card"><h3>How to Run One</h3>
      <ol class="steps-list"><li>Find a monster well below you that still survives a few rounds. Your Attack needs to be about four times its DEF.</li>
        <li>Mark the fight: <span class="cmd"><code>//slog flag bench</code><button class="button small" data-copy="//slog flag bench">Copy</button></span></li>
        <li>Fight for about 500 attack rounds, weapon skills included, in the gear and buffs you want measured.</li>
        <li>Unmark it: <span class="cmd"><code>//slog flag bench off</code><button class="button small" data-copy="//slog flag bench off">Copy</button></span></li></ol>
      <p class="muted small" style="margin:.4rem 0 0">A fight where your hits turn out to be capped is picked up without the flag too. The flag also keeps the monster out of the Bestiary.</p></div>`;
  const list = data.benchmarks || [];
  const working = data.building && !data.building.error ? `<div class="card">${progressLine(data.building, list.length ? "Updating your benchmarks" : "Working out your benchmarks")}</div>` : "";
  view.innerHTML = `<h1>Benchmark</h1><p class="muted">What ${esc(me.player)}'s hits say about ${esc(me.player)}, measured on something too weak to matter.</p>
    <div class="list ${again ? "" : "rise"}" style="margin-top:1rem">${working}${list.map(benchmarkCard).join("") || (working ? "" : `<div class="card"><div class="tip info"><div class="title">No Benchmark Yet</div>
      <div class="muted small">Nothing of yours has been logged with capped hits so far.</div></div></div>`)}${how}</div>`;
}

// ---------------------------------------------------------------- gear sets
// The sets a player's hits were made in: what each is for, how its Attack compares with the TP
// set under the same buffs, and how much damage limit it carries (listed on the gear, and
// measured when a benchmark fight was made in it).
function gearSetCard(set) {
  const uses = set.weapon_skills.reduce((n, w) => n + w.uses, 0);
  const title = set.main ? "TP Set" : set.role === "ws" ? "Weapon Skill Set" : "Other Set";
  const used = set.role === "ws" ? set.weapon_skills.map((w) => `${w.name} × ${num(w.uses)}`).join(", ")
    : `${num(set.swings)} Swings${uses ? ` · ${num(uses)} Weapon Skills` : ""}`;
  const signed = (v, digits = 0) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${num(Math.abs(v), digits)}`;
  const pct = (v) => (v == null ? "–" : `${num(v, v % 1 ? 1 : 0)}%`);
  const versus = set.main ? ["Baseline", "Attack vs TP Set"] : set.versus ? [`${signed(set.versus.attack)} (${signed(set.versus.percent, 1)}%)`, "Attack vs TP Set"] : ["–", "No Buffs in Common"];
  const tiles = tileRow([[set.attack == null ? "–" : num(set.attack), "Usual Attack"], versus,
    [set.listed_pdl == null ? "–" : pct(set.listed_pdl), "PDL Listed"], [set.measured_pdl == null ? "Not Measured" : pct(Math.max(set.measured_pdl, 0)), "PDL Measured"]]);
  const pieces = set.pieces.length ? miniTable(["Slot", "Item", "PDL"], set.pieces.map((p) => [p.slot, p.name, p.pdl == null ? "?" : p.pdl ? `${p.pdl}%` : "–"]), 2) : "";
  const changed = set.changed && set.changed.length
    ? subhead("What Differs From the TP Set") + miniTable(["Slot", "This Set", "TP Set"], set.changed.map((c) => [c.slot, c.name || "Empty", c.instead_of || "Empty"]), 3)
    : set.changed ? `<div class="muted small">The same pieces as the TP set.</div>` : "";
  const notes = [set.pieces.length ? "" : "Its pieces weren't logged.",
    set.pieces.length && set.listed_pdl == null ? "One of its pieces hasn't been described yet, so there's no listed total." : "",
    set.aftermath_pdl ? "A piece also gives damage limit under an aftermath. The game's text doesn't say how much, so it isn't in the listed figure." : ""].filter(Boolean);
  return `<div class="card gearset"><div class="dhead"><h3>${title}</h3>${set.main ? '<span class="badge info">Most Swings</span>' : ""}<span class="spacer"></span><span class="muted small nowrap">${esc(ago(Date.now() / 1000 - set.last))}</span></div>
    <div class="muted small used">${esc(used)}</div>${tiles}${changed}
    ${pieces ? `<details><summary>${set.main || !set.changed ? "Show" : "Show All"} ${set.pieces.length} Pieces</summary>${pieces}</details>` : ""}
    ${notes.map((n) => `<p class="muted small" style="margin:.5rem 0 0">${esc(n)}</p>`).join("")}</div>`;
}

async function gearPage(token, again = false) {
  if (!me) { view.innerHTML = `<h1>Gear Sets</h1><div class="empty"><a class="link" href="#/">Pick your character</a> first.</div>`; return; }
  if (!again) view.innerHTML = `<h1>Gear Sets</h1><div class="empty">Loading…</div>`;
  let data;
  try { data = await api(`api/gearsets?uploader=${encodeURIComponent(me.uploader)}&player=${encodeURIComponent(me.player)}`); }
  catch (e) { view.innerHTML = `<h1>Gear Sets</h1><div class="empty">Couldn't load your gear sets.</div>`; return; }
  if (token !== renderToken) return;
  if (data.building && !data.building.error) timers.push(setTimeout(() => token === renderToken && gearPage(token, true), 2000));
  const how = `<div class="card"><h3>Reading This Page</h3>
      <ul class="steps-list"><li><b>Usual Attack</b> is your Attack in the set under the buffs it was most often used in.</li>
        <li><b>Attack vs TP Set</b> compares the two sets only under buffs both were seen in, so the difference is the gear.</li>
        <li><b>PDL Listed</b> is the damage limit added up from the game's text for each piece. Augments, job traits and songs aren't in it.</li>
        <li><b>PDL Measured</b> is the damage limit really in effect, everything included. It needs a <a class="link" href="#/benchmark">benchmark</a> fight made in that set.</li></ul></div>
    <div class="card"><h3>Measuring a Weapon Skill Set</h3>
      <ol class="steps-list"><li>Put the set on and lock it: <span class="cmd"><code>//gs disable all</code><button class="button small" data-copy="//gs disable all">Copy</button></span></li>
        <li>Run a <a class="link" href="#/benchmark">benchmark</a> with plain swings: about 100 main-hand hits on something far too weak.</li>
        <li>Unlock it: <span class="cmd"><code>//gs enable all</code><button class="button small" data-copy="//gs enable all">Copy</button></span></li></ol>
      <p class="muted small" style="margin:.4rem 0 0">A weapon skill's own damage depends on too much else to show the cap, so the set is measured by swinging in it.</p></div>`;
  const jobs = data.jobs || [];
  const working = data.building && !data.building.error ? `<div class="card">${progressLine(data.building, "Measuring damage limit from your benchmarks")}</div>` : "";
  view.innerHTML = `<h1>Gear Sets</h1><p class="muted">The sets ${esc(me.player)}'s hits were made in, and what each one carries.</p>
    <div class="list ${again ? "" : "rise"}" style="margin-top:1rem">${working}${jobs.map((job) => `<h2 class="jobhead">${esc(job.job)}</h2>${job.sets.map(gearSetCard).join("")}`).join("")
      || `<div class="card"><div class="tip info"><div class="title">No Gear Sets Yet</div>
        <div class="muted small">They show up after your first fight with addon 0.9.0 or newer, which logs the set each hit was made in.</div></div></div>`}${how}</div>`;
}

// ---------------------------------------------------------------- accounts
// Sign in to see your own characters. Nothing here is secret (it's game data); an account says
// whose uploads are whose. Passwords are only ever sent to this server, which keeps a salted hash.
function signInPage(token) {
  const open = account.signup !== "closed";
  view.innerHTML = `<div class="banner"><div class="stars"></div><h1>SortieLog</h1>
      <p>Find out whether you're hitting the damage cap and the hit cap on each boss, and what to change if you aren't.</p></div>
    ${signedOutNote ? `<p class="notice good-text" role="status">You're signed out.</p>` : ""}
    <div class="auth rise">
      <form class="card" id="f-in"><h3>Sign In</h3>
        <label><span>Name</span><input type="text" name="name" autocomplete="username" required></label>
        <label><span>Password</span><input type="password" name="password" autocomplete="current-password" required></label>
        <div class="formline"><button class="button primary" type="submit">Sign In</button><span class="err small" data-error></span></div>
        <details class="inline" style="margin-top:.9rem"><summary>Forgot your password?</summary>
          <p class="muted small" style="margin:.5rem 0 0">Set a new one with your upload key. It's in the addon's settings file, <code>addons/SortieLog/data/settings.xml</code>, as <code>token</code>.</p></details></form>
      <form class="card" id="f-reset" hidden><h3>Set a New Password</h3>
        <label><span>Name</span><input type="text" name="name" autocomplete="username" required></label>
        <label><span>Upload Key</span><input type="password" name="key" autocomplete="off" required></label>
        <label><span>New Password</span><input type="password" name="password" autocomplete="new-password" required minlength="8"></label>
        <div class="formline"><button class="button" type="submit">Set Password</button><span class="err small" data-error></span></div></form>
      ${open ? `<form class="card" id="f-up"><h3>Create an Account</h3>
        <label><span>Name</span><input type="text" name="name" autocomplete="username" required minlength="3" maxlength="20" pattern="[A-Za-z0-9_]+" placeholder="Letters, Numbers, Underscores"></label>
        <label><span>Password</span><input type="password" name="password" autocomplete="new-password" required minlength="8" placeholder="At Least 8 Characters"></label>
        ${account.signup === "invite" ? `<label><span>Invite Code</span><input type="text" name="invite" autocomplete="off" required></label>` : ""}
        <details class="inline"><summary>I already upload with a key</summary>
          <label><span>Your Upload Key</span><input type="password" name="key" autocomplete="off" placeholder="Claims the Name It Uploads As"></label></details>
        <div class="formline"><button class="button" type="submit">Create Account</button><span class="err small" data-error></span></div></form>`
      : `<div class="card"><h3>New Accounts Are Closed</h3><p class="muted small">Ask whoever runs this server for one.</p></div>`}
    </div>
    <p class="muted small" style="margin-top:1.2rem">The <a class="link" href="#/monsters">Bestiary</a> is open to everyone, signed in or not.</p>`;
  // The form locks and its button says what's happening until the next page is up, so a click
  // always shows. On a mistake it unlocks with the reason, keeping what was typed.
  const submit = (form, path, working, after) => form && (form.onsubmit = async (e) => {
    e.preventDefault();
    if (form.getAttribute("aria-busy") === "true") return;
    const data = Object.fromEntries(new FormData(form).entries());
    const error = form.querySelector("[data-error]");
    error.textContent = "";
    busy(form, working);
    try {
      const answer = await post(path, data);
      if (answer.key) freshKey = answer.key;
      await loadAccount();
      after();
    } catch (problem) {
      busy(form, null);
      error.textContent = problem.detail || "That didn't work. Try again.";
      const password = form.querySelector('input[type="password"]');
      if (problem.status === 401 && password) password.select();
    }
  });
  submit($("f-in"), "api/account/signin", "Signing In…", () => go("#/"));
  submit($("f-reset"), "api/account/reset", "Saving…", () => go("#/"));
  signedOutNote = false;
  $("f-in").querySelector("details").addEventListener("toggle", (e) => { $("f-reset").hidden = !e.target.open; });
  submit($("f-up"), "api/account/signup", "Creating…", () => go("#/account"));
}

function accountPage(token) {
  if (!account.account) return signInPage(token);
  const command = freshKey ? `//slog token ${freshKey}` : "";
  view.innerHTML = `<h1>${esc(account.account)}</h1>
    <p class="muted">${account.characters.length ? `Characters: ${esc(account.characters.join(", "))}.` : account.sees_all ? "" : "No characters yet: they appear after your first upload."}${account.sees_all ? " This account sees every player's runs." : ""}</p>
    <div class="list rise" style="margin-top:1rem">
      <div class="card"><h3>Upload Key</h3>
        ${freshKey ? `<p class="muted small">This is the only time the key is shown. Paste this into the game once:</p>
            <div class="copyrow"><code>${esc(command)}</code><button class="button small" data-copy="${esc(command)}">Copy</button></div>`
          : `<p class="muted small">${account.has_key ? "The addon uploads with your key. It can't be shown again; if you've lost it, make a new one and the old one stops working." : "You don't have a key yet."}</p>`}
        <div class="formline" style="margin-top:.7rem"><button class="button" id="a-key">${account.has_key && !freshKey ? "Make a New Key" : freshKey ? "Make Another" : "Make My Key"}</button><span class="err small" id="a-key-error"></span></div></div>
      <form class="card" id="f-pw"><h3>Change Password</h3>
        <label><span>Current Password</span><input type="password" name="current" autocomplete="current-password" required></label>
        <label><span>New Password</span><input type="password" name="new" autocomplete="new-password" required minlength="8"></label>
        <div class="formline"><button class="button" type="submit">Change Password</button><span class="small" data-error></span></div></form>
      ${account.characters.length ? `<div class="card"><h3>Delete a Character</h3>
        <p class="muted small">Removes the character and all its runs so far from your account. ${DELETE_NOTE} If you play it again with the addon on, it comes back with just the new runs. To delete only some runs, use Delete Runs on your run list.</p>
        ${account.characters.map((name, i) => `<div class="row character"><span class="avatar small">${esc(name[0] || "?")}</span><span class="grow">${esc(name)}</span>
          <button class="button small danger" data-character="${i}">Delete</button></div>`).join("")}
        <p class="err small" id="a-character-error" role="alert"></p></div>` : ""}
      <div class="card"><div class="formline"><button class="button" id="a-out">Sign Out</button></div></div>
    </div>`;
  $("a-key").onclick = async () => {
    if (account.has_key && !confirm("Make a new key? The addon stops uploading until you give it the new one.")) return;
    try { freshKey = (await post("api/account/key")).key; await loadAccount(); route(); }
    catch (problem) { $("a-key-error").textContent = problem.detail || "Couldn't make a key."; }
  };
  $("f-pw").onsubmit = async (e) => {
    e.preventDefault();
    const note = e.target.querySelector("[data-error]");
    try { await post("api/account/password", Object.fromEntries(new FormData(e.target).entries())); e.target.reset(); note.className = "small good-text"; note.textContent = "Password changed."; }
    catch (problem) { note.className = "err small"; note.textContent = problem.detail || "That didn't work."; }
  };
  view.querySelectorAll("[data-character]").forEach((b) => (b.onclick = async () => {
    const player = account.characters[Number(b.dataset.character)];
    if (!confirm(`Delete ${player} and all of ${player}'s runs so far? ${DELETE_NOTE}`)) return;
    b.disabled = true;
    b.innerHTML = `<span class="spin" aria-hidden="true"></span>Deleting…`;
    try { await post("api/characters/delete", { player }); }
    catch (problem) { $("a-character-error").textContent = problem.detail || "That didn't work. Try again."; b.disabled = false; b.textContent = "Delete"; return; }
    if (me && me.uploader === account.account && me.player === player) { me = null; store.set("slog-player", null); }
    knownPlayers = null;
    await loadAccount();
    showWho();
    route();
  }));
  $("a-out").onclick = signOut;
}

// ---------------------------------------------------------------- setup, on rails
const setup = { step: 0, system: null, key: "", who: null, config: null, baseline: null, arrived: null };
const STEPS = ["welcome", "files", "key", "ingame", "fight", "done"];

function setupNav(nextLabel, canNext, note) {
  return `<div class="setup-nav">${setup.step > 0 ? '<button class="button" id="s-back">Back</button>' : ""}
    <button class="button primary" id="s-next" ${canNext ? "" : "disabled"}>${esc(nextLabel)}</button>
    <span class="muted small">${note || ""}</span></div>`;
}
function copyRow(what, command, shown) {
  return `<div class="copyrow"><span class="what">${esc(what)}</span><code>${esc(shown || command)}</code><button class="button small" data-copy="${esc(command)}">Copy</button></div>`;
}

async function checkKey() {
  const line = $("s-keycheck");
  line.className = "check-line waiting";
  line.innerHTML = `<span class="mark">●</span><span>Checking…</span>`;
  try {
    setup.who = await api("api/whoami", { headers: { "X-Token": setup.key } });
    setup.baseline = setup.who.events;
  } catch (e) {
    setup.who = null;
    line.className = "check-line bad";
    line.innerHTML = `<span class="mark">!</span><span>${e.status === 401 ? "That key isn't recognised. Paste only the key, not the name in front of it." : "Couldn't reach the server. Try again."}</span>`;
    $("s-next").disabled = true;
    return;
  }
  line.className = "check-line good";
  line.innerHTML = `<span class="mark">✓</span><span>Key works. You're <b>${esc(setup.who.uploader)}</b>${setup.who.events ? `, with ${num(setup.who.events)} rows already here` : ""}.</span>`;
  $("s-next").disabled = false;
}

async function lookAgain(token) {
  if (token !== renderToken || STEPS[setup.step] !== "fight") return;
  let who;
  try { who = await api("api/whoami", { headers: { "X-Token": setup.key } }); } catch (e) { return; }
  if (token !== renderToken || !$("s-arrive")) return;
  const fresh = who.received && who.now - who.received < 600;
  if (who.events > (setup.baseline || 0) || (fresh && who.events)) {
    setup.arrived = who;
    $("s-arrive").className = "check-line good";
    $("s-arrive").innerHTML = `<span class="mark">✓</span><span>It's working: <b>${num(who.events)} rows</b> from ${esc(who.player || who.uploader)}, the latest ${esc(ago(who.now - who.received))}.</span>`;
    $("s-next").disabled = false;
    $("s-next").textContent = "Finish";
  }
}

async function setupPage(token) {
  if (!setup.config) { try { setup.config = await api("api/config"); } catch (e) { setup.config = { keys_required: true }; } }
  if (token !== renderToken) return;
  const name = STEPS[setup.step];
  const dots = `<div class="steps">${STEPS.slice(1).map((_, i) => `<span class="${i + 1 < setup.step ? "done" : i + 1 === setup.step ? "now" : ""}"></span>`).join("")}</div>`;
  const host = `http://${location.host}`;
  let body = "";
  if (name === "welcome") {
    body = `<div class="banner"><div class="stars"></div><h1>Let's Get Your Runs In</h1>
      <p>Five short steps: copy one folder, paste your key, type four lines in game. About three minutes.</p>
      <button class="button primary" id="s-next">Start</button></div>${howItWorks()}`;
  } else if (name === "files") {
    const where = setup.system === "deck"
      ? `<div class="card" style="margin-top:1rem"><h3>On a Steam Deck</h3><p class="muted small">In Desktop Mode, Windower lives inside the game's Proton folder. This finds its <code>addons</code> folder:</p>
          ${copyRow("Run in Konsole", "find ~ /run/media -type d -name addons -path '*Windower*' 2>/dev/null")}
          <p class="muted small" style="margin-top:.6rem">Make a folder named <code>SortieLog</code> in there and put <code>SortieLog.lua</code> inside it. Nothing else runs on the Deck: the addon uploads by itself.</p></div>`
      : setup.system === "windows"
      ? `<div class="card" style="margin-top:1rem"><h3>On Windows</h3><p class="muted small">Open your Windower folder, then <code>addons</code>. Make a folder named <code>SortieLog</code> and put the file inside, so it ends up as:</p>
          <div class="copyrow"><code>Windower\\addons\\SortieLog\\SortieLog.lua</code></div></div>` : "";
    body = `${dots}<p class="question">Where do you play?</p><p class="muted">The addon is one file that goes in Windower's addons folder.</p>
      <div class="tiles"><button class="tile ${setup.system === "windows" ? "on" : ""}" data-system="windows"><span class="avatar" style="background:var(--surface-2);color:var(--text)">PC</span><span><strong>Windows</strong><span class="muted small">Desktop or laptop</span></span>${setup.system === "windows" ? '<span class="tick">✓</span>' : ""}</button>
      <button class="tile ${setup.system === "deck" ? "on" : ""}" data-system="deck"><span class="avatar" style="background:var(--surface-2);color:var(--text)">SD</span><span><strong>Steam Deck</strong><span class="muted small">Or Linux with Proton</span></span>${setup.system === "deck" ? '<span class="tick">✓</span>' : ""}</button></div>
      ${where}${setup.system ? `<div class="row" style="margin-top:1rem"><a class="button" href="${esc(setup.config.addon_file || "#")}" download="SortieLog.lua" target="_blank" rel="noopener">Download SortieLog.lua</a>
        <a class="link small" href="${esc(setup.config.addon_url || "#")}" target="_blank" rel="noopener">See the whole folder</a></div>` : ""}
      ${setupNav("The file is in place", !!setup.system)}`;
  } else if (name === "key") {
    body = setup.config.keys_required
      ? `${dots}<p class="question">What's your player key?</p>
        <p class="muted">Whoever runs this server gave you one. It marks your hits as yours. <span class="required">Required</span></p>
        ${account.account ? `<div class="formline"><button class="button" id="s-make">${account.has_key ? "Make a New Key" : "Make My Key"}</button>
          <span class="muted small">${account.has_key ? "Replaces the one you have. Or paste yours below." : "Or paste one you already have."}</span></div>`
          : account.accounts ? `<p class="muted small" style="margin-top:.8rem"><a class="link" href="#/signin">Sign in or create an account</a> to get a key.</p>` : ""}
        <div class="row" style="margin-top:1rem"><input type="password" id="s-key" placeholder="Paste your key" style="flex:1;min-width:14rem" autocomplete="off" value="${esc(setup.key)}">
          <button class="button" id="s-check">Check it</button></div>
        <div id="s-keycheck" class="check-line" ${setup.who ? "" : "hidden"}></div>
        <p class="muted small" style="margin-top:.8rem">The key is only checked against this server. This page doesn't save it; the addon does, in the next step.</p>
        ${setupNav("Next", !!setup.who)}`
      : `${dots}<p class="question">No key needed</p><p class="muted">This server takes uploads from anyone who can reach it.</p>${setupNav("Next", true)}`;
  } else if (name === "ingame") {
    const rows = [copyRow("Load the addon", "//lua load sortielog")];
    if (!/sortie\.eventmoogle\.com$/.test(location.host)) rows.push(copyRow("Point it here", `//slog url ${host}`));
    if (setup.config.keys_required) rows.push(setup.key ? copyRow("Your key", `//slog token ${setup.key}`, `//slog token ${setup.key.slice(0, 4)}${"•".repeat(8)}  (Copy has the whole key)`)
                                                    : copyRow("Your key", "//slog token <your key>"));
    rows.push(copyRow("Start uploading", "//slog http on"));
    body = `${dots}<p class="question">Type these in game</p><p class="muted">Once. The addon remembers them, so you never enter the key again.</p>
      <div class="list" style="margin-top:1rem">${rows.join("")}</div>
      <div class="card" style="margin-top:1rem"><h3>Load It Every Time</h3><p class="muted small">Add this line to <code>Windower/scripts/init.txt</code> and you can forget about it:</p>
        ${copyRow("In init.txt", "lua load sortielog")}</div>
      ${setupNav("Done, I typed them", true)}`;
  } else if (name === "fight") {
    body = `${dots}<p class="question">Now hit something</p><p class="muted">Anything: a few swings on a monster outside town will do. Uploads go out every few seconds.</p>
      <div id="s-arrive" class="check-line waiting"><span class="mark">●</span><span>Waiting for your first hits…</span></div>
      <p class="muted small" style="margin-top:.8rem">Nothing after a minute? Type <code>//slog status</code> in game. It should say <code>http on</code> and <code>key set</code>.
        <button class="link" id="s-look">Look again</button></p>
      ${setupNav("Skip for now", true)}`;
  } else {
    const player = setup.arrived && setup.arrived.player;
    body = `<div class="banner"><div class="stars"></div><h1>You're All Set</h1>
      <p>${player ? `${esc(player)}'s hits are arriving.` : "Your hits will show up as soon as you fight."} After a run, come back here for the report.</p>
      <a class="button primary" href="#/" id="s-finish">See my runs</a></div>
      <h2>Worth knowing</h2><div class="hiw rise">
        <div class="card"><h3>The In-Game Box</h3><p class="muted small">Once a monster is known, a small box shows how far you are from the caps, live. Drag it anywhere. <code>//slog hud off</code> hides it.</p></div>
        <div class="card"><h3>Let It Pick Your Set</h3><p class="muted small"><code>//slog automode on</code> switches your WeaponskillMode between capped and not-capped sets by itself.</p></div>
        <div class="card"><h3>Hard Modes</h3><p class="muted small">Before a hard-mode fight type <code>//slog flag hard</code> (or <code>v25</code>) so it's learned as its own monster. <code>//slog flag clear</code> after.</p></div>
      </div>`;
  }
  view.innerHTML = `<div class="setup">${body}</div>`;
  const go = (delta) => { setup.step = Math.min(Math.max(setup.step + delta, 0), STEPS.length - 1); route(); };
  if ($("s-back")) $("s-back").onclick = () => go(-1);
  if ($("s-next")) $("s-next").onclick = () => go(1);
  view.querySelectorAll("[data-system]").forEach((b) => (b.onclick = () => { setup.system = b.dataset.system; route(); }));
  if ($("s-key")) {
    $("s-key").oninput = (e) => { setup.key = e.target.value.trim(); setup.who = null; $("s-next").disabled = true; $("s-keycheck").hidden = true; };
    $("s-key").onkeydown = (e) => { if (e.key === "Enter") $("s-check").click(); };
    $("s-check").onclick = () => { if (setup.key) { $("s-keycheck").hidden = false; checkKey(); } };
    if ($("s-make")) $("s-make").onclick = async () => {
      if (account.has_key && !confirm("Make a new key? The addon stops uploading until you give it the new one.")) return;
      try { freshKey = setup.key = (await post("api/account/key")).key; await loadAccount(); } catch (e) { return; }
      $("s-key").value = setup.key; $("s-keycheck").hidden = false; checkKey();
    };
    if (setup.who) { $("s-keycheck").className = "check-line good"; $("s-keycheck").innerHTML = `<span class="mark">✓</span><span>Key works. You're <b>${esc(setup.who.uploader)}</b>.</span>`; }
  }
  if (name === "fight") {
    $("s-look").onclick = () => lookAgain(token);
    if (setup.config.keys_required && !setup.key) {
      $("s-arrive").className = "check-line";
      $("s-arrive").innerHTML = `<span class="mark">·</span><span>Go back and check your key to watch for your hits here.</span>`;
    } else {
      lookAgain(token);
      every(4000, () => lookAgain(token));
    }
  }
  if ($("s-finish")) $("s-finish").onclick = () => {
    if (setup.arrived && setup.arrived.player) { me = { uploader: setup.arrived.uploader, player: setup.arrived.player }; store.set("slog-player", me); }
    setup.step = 0;
  };
}

// ---------------------------------------------------------------- router
function route() {
  if (!account.loaded) { loadAccount().then(route); return; }
  timers.forEach(clearInterval);
  timers = [];
  const token = ++renderToken;
  const parts = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const page = parts[0] || "runs";
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === (page === "run" ? "runs" : page === "monster" ? "monsters" : page)));
  showWho();
  window.scrollTo(0, 0);
  showAccount();
  if (page === "run" && parts[1]) runPage(token, parts[1]);
  else if (page === "signin") signInPage(token);
  else if (page === "account") accountPage(token);
  else if (page === "monsters") monsters(token);
  else if (page === "monster" && parts[1]) monsterPage(token, parts.slice(1).join("/"));
  else if (page === "benchmark") benchmarkPage(token);
  else if (page === "gear") gearPage(token);
  else if (page === "setup") setupPage(token);
  else home(token);
}
window.addEventListener("hashchange", route);
route();
pollJobs();
