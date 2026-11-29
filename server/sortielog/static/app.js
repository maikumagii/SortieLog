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
  if (!response.ok) throw Object.assign(new Error(`${response.status}`), { status: response.status });
  return response.json();
}

// ---------------------------------------------------------------- shell
let me = store.get("slog-player");       // { uploader, player }
let timers = [];
let renderToken = 0;
function every(ms, fn) { timers.push(setInterval(fn, ms)); }

function setTheme(light) {
  if (light) document.documentElement.dataset.theme = "light"; else delete document.documentElement.dataset.theme;
  $("theme").textContent = light ? "Dark" : "Light";
  try { localStorage.setItem("slog-theme", light ? "light" : "dark"); } catch (e) {}
}
$("theme").onclick = () => setTheme(document.documentElement.dataset.theme !== "light");
$("theme").textContent = document.documentElement.dataset.theme === "light" ? "Dark" : "Light";

function showWho() {
  const button = $("who");
  button.hidden = !me;
  if (me) button.innerHTML = `<span class="avatar small">${esc(me.player[0] || "?")}</span>${esc(me.player)} <span class="small">▾</span>`;
}
$("who").title = "Switch player";
$("who").onclick = () => { me = null; store.set("slog-player", null); showWho(); location.hash = "#/"; route(); };

function showFit(fitting) {
  $("fitbar").hidden = !fitting;
  if (!fitting) return;
  $("fitfill").style.width = `${Math.round((fitting.fraction || 0) * 100)}%`;
  const more = fitting.pending > 1 ? ` · ${fitting.pending - 1} more queued` : "";
  $("fittext").textContent = `Updating monster estimates: ${fitting.text || "starting"}${more}. Everything below is the last result until it finishes.`;
}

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
  let players;
  try { players = await api("api/players"); }
  catch (e) { view.innerHTML = `<div class="empty">Couldn't reach the server. It'll retry when you reload.</div>`; return; }
  if (token !== renderToken) return;
  if (!players.length) return welcome();
  if (me && !players.some((p) => p.uploader === me.uploader && p.player === me.player)) me = null;
  if (!me && players.length === 1) pick(players[0], false);
  if (!me) return chooser(players);
  showWho();
  view.innerHTML = `<div id="live"></div><div class="row"><h1>${esc(me.player)}'s runs</h1></div>
    <p class="muted">Each run is checked against what's known about the monsters you fought.</p>
    <div class="list rise" id="runs"><div class="empty">Loading…</div></div>`;
  let runs = (await api(`api/runs?uploader=${encodeURIComponent(me.uploader)}`)).filter((r) => r.player === me.player);
  if (token !== renderToken) return;
  runs.forEach((r) => (seenRuns[`${r.uploader}|${r.session}`] = r));
  $("runs").innerHTML = runs.map(runCard).join("") || `<div class="empty">No runs yet. Load the addon and fight something.</div>`;
  if (runs.length) headline(runs[0], token);
  live(token);
  every(6000, () => live(token));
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
    <div class="card"><span class="n">1</span><h3>The addon logs your hits</h3><p class="muted small">Damage, your Attack and Accuracy, and the debuffs on the monster. It uploads by itself while you play.</p></div>
    <div class="card"><span class="n">2</span><h3>The server learns each monster</h3><p class="muted small">From everyone's hits it works out DEF, Evasion and what each debuff really does.</p></div>
    <div class="card"><span class="n">3</span><h3>You get a report per run</h3><p class="muted small">"About 400 Attack under the cap." "Off hand needs 74 Accuracy." And an in-game box that says the same, live.</p></div>
  </div>`;
}

function chooser(players) {
  view.innerHTML = `<p class="question">Whose runs do you want to see?</p><p class="muted">This browser remembers your pick.</p>
    <div class="tiles rise">${players.map((p, i) => `<button class="tile" data-i="${i}"><span class="avatar">${esc(p.player[0])}</span>
      <span><strong>${esc(p.player)}</strong><span class="muted small">${p.runs} run${p.runs === 1 ? "" : "s"} · last ${esc(ago(Date.now() / 1000 - p.last))}</span></span></button>`).join("")}
      <a class="tile dashed" href="#/setup"><span class="avatar" style="background:var(--surface-2);color:var(--gold)">+</span>
      <span><strong>I'm new here</strong><span class="muted small">Set up the addon</span></span></a></div>`;
  view.querySelectorAll("button.tile").forEach((b) => (b.onclick = () => pick(players[Number(b.dataset.i)])));
}

function runCard(run, index) {
  const w = when(run.start);
  const targets = run.targets.slice(0, 6).map((t) => `<span class="badge">${esc(t)}</span>`).join("");
  const more = run.targets.length > 6 ? `<span class="badge">+${run.targets.length - 6} more</span>` : "";
  return `<a class="card run" href="#/run/${encodeURIComponent(run.uploader)}/${encodeURIComponent(run.session)}">
    <div class="when"><div class="muted small">${esc(w.weekday)}</div><div class="day">${w.day}</div><div class="muted small">${esc(w.month)}</div></div>
    <div class="body"><h3>${esc(run.zones.join(", ") || "Unknown area")} ${index === 0 ? '<span class="badge info">Latest</span>' : ""}</h3>
      <div class="muted small">${esc(w.time)} · ${esc(duration(run.last - run.start))} · ${esc(run.jobs.join(", ") || "?")}
        · ${num(run.weapon_skills)} weapon skills · ${num(run.swings)} swings</div>
      <div class="chips" style="margin-top:.5rem">${targets}${more}</div>
      ${index === 0 ? '<div id="headline" class="list" style="margin-top:.7rem"></div>' : ""}</div>
    <div class="go">›</div></a>`;
}

async function headline(run, token) {
  let report;
  try { report = await api(`api/report?uploader=${encodeURIComponent(run.uploader)}&session=${encodeURIComponent(run.session)}`); } catch (e) { return; }
  if (token !== renderToken || !$("headline")) return;
  showFit(report.fitting);
  const tips = report.headline || [];
  $("headline").innerHTML = tips.length
    ? tips.map((t) => `<div class="tip warn"><span class="title">${esc(t.title)}</span> <span class="muted small">on ${esc(t.target)}</span></div>`).join("")
    : (report.targets.some((t) => t.suggestions.some((s) => s.level === "good")) ? `<div class="tip good"><span class="title">Nothing to change</span> <span class="muted small">you were at the caps</span></div>` : "");
}

async function live(token) {
  let data;
  try { data = await api("api/live?minutes=10"); } catch (e) { return; }
  if (token !== renderToken || !$("live")) return;
  const mine = (data.players || []).find((p) => me && p.uploader === me.uploader && p.player === me.player && p.age < 180);
  if (!mine) { $("live").innerHTML = ""; return; }
  const advice = mine.advice;
  const lines = advice && !advice.messages.length ? `<div class="muted">Waiting for your Attack and Accuracy to come through.</div>`
    : advice ? advice.messages.map((m) => `<div>${esc(m)}</div>`).join("") : `<div class="muted">Still learning this monster. Keep hitting it.</div>`;
  const command = advice && advice.ws_command ? `<div class="tip"><span class="cmd"><code>//${esc(advice.ws_command)}</code>
    <button class="button small" data-copy="//${esc(advice.ws_command)}">Copy</button></span></div>` : "";
  $("live").innerHTML = `<div class="card" style="margin-bottom:1.4rem"><div class="row"><span class="live-dot"></span><h3 style="margin:0">Right now: <a class="link" href="${monsterHref(mine.target)}">${esc(mine.target)}</a></h3>
    <span class="muted small">${esc(mine.context === "none" ? "no debuffs on it" : mine.context.replaceAll(";", ", "))}</span></div>
    <div style="margin-top:.5rem">${lines}</div>${command}</div>`;
}

// ---------------------------------------------------------------- run report
const PILL = {
  attack(section) {
    if (!section || section.verdict === "few") return ["", "Too few hits"];
    if (section.verdict === "capped") return ["good", "At the cap"];
    if (section.verdict === "edge") return ["info", "Right at the cap"];
    if (section.verdict === "below") return ["warn", `${num(section.short)} Attack short`];
    return ["warn", `Capped on ${section.capped} of ${section.n}`];
  },
  hand(section) {
    if (section.verdict === "few") return ["", "Too few swings"];
    if (section.verdict === "capped") return ["good", "Hit rate capped"];
    const most = section.basis === "upper bound" ? "≤ " : "";
    return ["warn", `${most}${num(Math.ceil(section.short))} Accuracy short`];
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
  const name = section.hand === "main" ? "Main hand" : "Off hand";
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
  if (!k) return `<span class="badge">New monster: learning</span>`;
  const out = [];
  if (k.def) out.push(`<span class="badge ${k.confident ? "good" : "warn"}" title="${k.confident ? "Pinned down" : "Rough: still moving"}">DEF ${num(k.def)}${k.confident ? "" : " (rough)"}</span>`);
  else out.push(`<span class="badge" title="${esc(k.def_status || "")}">DEF not known yet</span>`);
  if (k.eva) out.push(`<span class="badge good">Evasion ${num(k.eva)}</span>`);
  else if (k.eva_max) out.push(`<span class="badge info" title="You hit so often that only an upper limit is known">Evasion ≤ ${num(k.eva_max)}</span>`);
  else out.push(`<span class="badge">Evasion not known yet</span>`);
  const hp = hpText(k);
  if (hp) out.push(`<span class="badge ${k.hp_basis === "estimate" ? "good" : "info"}" title="${esc(hp.title)}">${esc(hp.short)}</span>`);
  return out.join(" ");
}
function contextTable(title, rows) {
  if (!rows || !rows.length) return "";
  return `<h3 style="margin-top:1rem">${esc(title)}</h3><div class="tablewrap"><table><tr><th>Debuffs on it</th><th class="r">Hits</th><th class="r">Its DEF</th>
    <th class="r">Your Attack</th><th class="r">Cap needs</th><th class="r">Below cap</th><th class="r">At cap</th></tr>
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
};
const KIND_WORDS = { attack: "Attack", accuracy: "Accuracy", speed: "Speed", def: "Lowers DEF", eva: "Lowers Evasion", other: "" };
// A debuff with no fixed strength (Frailty): strongest to weakest measured, e.g. "−35% to −15%".
const rangeText = ([strong, weak], unit = "%") => Math.round(strong) === Math.round(weak) ? `${num(weak)}${unit}` : `${num(strong)}${unit} to ${num(weak)}${unit}`;
function statusChip(item, extra) {
  const pct = Math.round(item.share * 100);
  const part = item.share != null && pct < 99 ? `<span class="up">up ${Math.max(pct, 1)}%</span>` : "";
  const title = [KIND_WORDS[item.kind], item.share != null ? `up for ${Math.max(pct, 1)}% of your hits` : ""].filter(Boolean).join(" · ");
  return `<span class="status k-${item.kind}" title="${esc(title)}"><svg viewBox="0 0 16 16" aria-hidden="true">${ICONS[item.kind] || ICONS.other}</svg>
    <span>${esc(item.name)}</span>${extra ? `<span class="fx">${esc(extra)}</span>` : ""}${part}</span>`;
}
function conditionsBlock(c) {
  if (!c || !c.hits) return "";
  const main = c.buffs.filter((b) => b.kind !== "other"), rest = c.buffs.filter((b) => b.kind === "other");
  const others = rest.length ? `<details class="inline"><summary>+${rest.length} that don't change Attack, Accuracy or speed</summary>
    <div class="chips">${rest.map((b) => statusChip(b)).join("")}</div></details>` : "";
  const buffs = !c.buffs_known ? `<span class="muted small">Not logged for this run.</span>`
    : (main.map((b) => statusChip(b)).join("") || `<span class="muted small">Nothing that changes Attack, Accuracy or speed.</span>`);
  const effect = (d) => [d.def_range ? `${rangeText(d.def_range)} DEF` : "", d.eva_range ? `${rangeText(d.eva_range, "")} Eva` : "", d.def != null ? `${d.def > 0 ? "+" : ""}${num(d.def, 1)}% DEF` : "", d.eva != null ? `${d.eva > 0 ? "+" : ""}${num(d.eva)} Eva` : ""].filter(Boolean).join(", ");
  const debuffs = c.debuffs.map((d) => statusChip(d, effect(d))).join("") || `<span class="muted small">None were logged on it.</span>`;
  return `<div class="conditions"><div class="side"><div class="label">On you</div><div class="chips">${buffs}</div>${c.buffs_known ? others : ""}</div>
    <div class="side"><div class="label">On the monster</div><div class="chips">${debuffs}</div></div></div>`;
}

// What the group chart can show. Each measure says which players it applies to (value null =
// nothing logged for them), how to print it, and which bar segments make it up.
const SOURCE_NAMES = { magic: "magic", ability: "abilities", pet: "pet", skillchain: "skillchains", added: "added effects" };
const perSecond = (damage, group) => damage / Math.max(group.minutes * 60, 1);
const rate = (hits, tries) => (tries ? (hits / tries) * 100 : null);
const MEASURES = [
  { id: "total", group: "All damage", label: "Total", stacked: true, value: (p) => p.damage, text: (v) => num(v) },
  { id: "dps", group: "All damage", label: "DPS", stacked: true, value: (p, g) => perSecond(p.damage, g), text: (v) => num(v) },
  { id: "ws", group: "Weapon skills", label: "Total", kind: "ws", value: (p) => (p.weapon_skills ? p.ws_damage : null), text: (v) => num(v) },
  { id: "ws-dps", group: "Weapon skills", label: "DPS", kind: "ws", value: (p, g) => (p.weapon_skills ? perSecond(p.ws_damage, g) : null), text: (v) => num(v) },
  { id: "ws-avg", group: "Weapon skills", label: "Average", kind: "ws", value: (p) => (p.weapon_skills > p.missed ? p.average : null), text: (v) => num(v) },
  { id: "ws-best", group: "Weapon skills", label: "Best", kind: "ws", value: (p) => (p.best ? p.best : null), text: (v) => num(v) },
  { id: "ws-acc", group: "Weapon skills", label: "Accuracy", kind: "ws", percent: true, value: (p) => rate(p.weapon_skills - p.missed, p.weapon_skills), text: (v) => `${num(v, 1)}%`,
    detail: (p) => `landed ${num(p.weapon_skills - p.missed)} of ${num(p.weapon_skills)}` },
  { id: "melee", group: "Melee", label: "Total", kind: "melee", melee: true, value: (p) => (p.swings ? p.melee_damage : null), text: (v) => num(v) },
  { id: "melee-dps", group: "Melee", label: "DPS", kind: "melee", melee: true, value: (p, g) => (p.swings ? perSecond(p.melee_damage, g) : null), text: (v) => num(v) },
  { id: "melee-acc", group: "Melee", label: "Accuracy", kind: "melee", melee: true, percent: true, value: (p) => rate(p.hits, p.swings), text: (v) => `${num(v, 1)}%`,
    detail: (p) => `hit ${num(p.hits)} of ${num(p.swings)} swings` },
];
let measureId = store.get("slog-measure") || "total";
function measureFor(group) {
  const usable = MEASURES.filter((m) => !m.melee || group.melee_logged);
  return usable.find((m) => m.id === measureId) || usable[0];
}

function damageRows(group, top) {
  const full = !!top.melee_logged, m = measureFor(top);
  const rows = group.players.map((p) => ({ p, v: m.value(p, group) }));
  rows.sort((a, b) => (b.v ?? -Infinity) - (a.v ?? -Infinity) || b.p.damage - a.p.damage);
  const max = m.percent ? 100 : Math.max(...rows.map((r) => r.v || 0), 1e-9);
  return rows.map(({ p, v }) => {
    const ws = `${num(p.weapon_skills)} weapon skills · ${num(p.average)} average · ${num(p.best)} best${p.missed ? ` · ${num(p.missed)} missed` : ""}`;
    const melee = full && p.swings ? ` · melee ${num(p.melee_damage)} from ${num(p.hits)} of ${num(p.swings)} swings` : "";
    const other = full && p.other_damage ? ` · ${Object.entries(p.sources || {}).filter(([, x]) => x).sort((a, b) => b[1] - a[1]).map(([k, x]) => `${SOURCE_NAMES[k] || k} ${num(x)}`).join(", ")}` : "";
    let bar = "";
    if (v != null && m.stacked && full) {
      const scale = (v / max) * 100 / Math.max(p.damage, 1e-9);
      bar = [["ws", "Weapon skills", p.ws_damage], ["melee", "Melee", p.melee_damage], ["other", "Magic, pets, skillchains", Math.max(p.other_damage || 0, 0)]]
        .map(([cls, name, part]) => `<div class="fill ${cls}" data-w="${part * scale}" title="${name}: ${num(part)}"></div>`).join("");
    } else if (v != null) bar = `<div class="fill ${m.kind || "ws"}" data-w="${(v / max) * 100}"></div>`;
    const sub = v == null ? "Nothing logged for this" : m.detail ? m.detail(p) : `${ws}${melee}${other}`;
    const share = m.id === "total" ? `${num(p.share * 100)}%` : "";
    return `<div class="dmg-row ${p.me ? "me" : ""} ${v == null ? "none" : ""}" title="${esc(p.player)}: ${v == null ? "nothing logged" : esc(m.text(v))}">
      <div class="who">${esc(p.player)}${p.me ? ' <span class="badge info">You</span>' : ""}</div>
      <div class="track">${bar}</div>
      <div class="val num">${v == null ? "–" : esc(m.text(v))}</div><div class="pct num muted">${share}</div>
      <div class="sub muted small">${sub}</div></div>`;
  }).join("");
}
function measurePicker(group) {
  const usable = MEASURES.filter((m) => !m.melee || group.melee_logged), current = measureFor(group);
  const groups = [...new Set(usable.map((m) => m.group))];
  return `<div class="measures">${groups.map((g) => `<div class="mgroup"><span class="mlabel">${esc(g)}</span>
    ${usable.filter((m) => m.group === g).map((m) => `<button class="toggle ${m === current ? "on" : ""}" data-measure="${m.id}">${esc(m.label)}</button>`).join("")}</div>`).join("")}</div>`;
}
function groupLegend(group) {
  const m = measureFor(group);
  if (!m.stacked || !group.melee_logged) return "";
  return `<div class="legend"><span><i class="sw ws"></i>Weapon skills</span><span><i class="sw melee"></i>Melee</span>${group.all_logged ? '<span><i class="sw other"></i>Magic, pets, skillchains</span>' : ""}</div>`;
}
function groupNote(group) {
  const m = measureFor(group);
  if (m.percent) return m.kind === "ws" ? "The share of each player's weapon skills that landed. With only a few used, one miss moves this a lot."
    : "The share of each player's melee swings that hit, over the whole fight. It's what happened, not advice: the Accuracy tips above come from logged Accuracy against the monster's Evasion.";
  const dps = m.id.endsWith("dps") ? " DPS is damage divided by the length of the fight, in seconds, including time nobody was hitting." : "";
  if (!group.melee_logged) return `Weapon skills are the only damage logged for everyone in this run. From addon 0.6.3 the party's melee is added too.${group.my_melee ? ` Your own melee added ${num(group.my_melee)} on top.` : ""}${dps}`;
  return (group.all_logged ? "Everything the game reports for the whole party: weapon skills, melee, magic, abilities, pets, skillchains and added effects. Damage over time (Dia, Bio, helixes) is never reported, so it isn't in here."
    : "Weapon skills and melee for the whole party. From addon 0.6.4 magic, pets and skillchains are added too.") + dps;
}
function groupCard(group) {
  if (!group || !group.players.length) return "";
  const names = Object.keys(group.targets || {});
  const picker = names.length > 1 ? `<div class="chips" style="margin:.6rem 0 .2rem"><button class="toggle on" data-group="">Whole run</button>
    ${names.map((n) => `<button class="toggle" data-group="${esc(n)}">${esc(n)}</button>`).join("")}</div>` : "";
  return `<div class="card" id="group"><div class="monster-head"><h3>${group.melee_logged ? "Group damage" : "Group weapon skill damage"}</h3><span class="spacer"></span>
      <span class="muted small" id="group-total">${num(group.total)} in ${esc(duration(group.minutes * 60))}</span></div>${picker}${measurePicker(group)}
    <div id="group-legend">${groupLegend(group)}</div>
    <div class="dmg" id="group-rows">${damageRows(group, group)}</div>
    <p class="muted small" style="margin:.8rem 0 0" id="group-note">${groupNote(group)}</p></div>`;
}

function monsterBody(t) {
  const knowsDef = !!(t.known && t.known.def);
  const meters = [attackMeter("Weapon skills", t.ws, knowsDef), attackMeter("Melee", t.melee, knowsDef)].concat((t.accuracy || []).map(handMeter));
  const tips = t.suggestions.map(tip).join("") || `<div class="muted small">Nothing to say yet: too few hits logged on this one.</div>`;
  let details = "";
  if (knowsDef) {
    details += contextTable("Weapon skills, by debuffs up", t.contexts.ws) + contextTable("Melee, by debuffs up", t.contexts.melee);
    if (t.ws && t.ws.by_name && t.ws.by_name.length) {
      details += `<h3 style="margin-top:1rem">By weapon skill</h3><div class="tablewrap"><table><tr><th>Weapon skill</th><th class="r">Used</th><th class="r">Below cap</th><th class="r">At cap</th><th class="r">Typical damage</th></tr>
        ${t.ws.by_name.map((w) => `<tr><td>${esc(w.ws)}</td><td class="r num">${num(w.n)}</td><td class="r num">${num(w.below)}</td><td class="r num">${num(w.capped)}</td><td class="r num">${num(w.damage)}</td></tr>`).join("")}</table></div>`;
    }
    if (t.unmeasured && t.unmeasured.length) details += `<p class="muted small">Not counted (no measurement yet): ${esc(t.unmeasured.join(", "))}. Its DEF was lower than shown while these were up.</p>`;
  }
  if (t.accuracy && t.accuracy.some((a) => a.verdict !== "few")) {
    details += `<h3 style="margin-top:1rem">Hit rate</h3><div class="tablewrap"><table><tr><th>Hand</th><th class="r">Your Accuracy</th><th class="r">Its Evasion</th><th class="r">Expected</th><th class="r">Cap</th><th class="r">You hit</th><th class="r">Which only proves</th></tr>
      ${t.accuracy.filter((a) => a.verdict !== "few").map((a) => `<tr><td>${a.hand === "main" ? "Main" : "Off"}</td><td class="r num">${num(a.accuracy)}</td>
        <td class="r num">${a.basis === "upper bound" ? "≤ " : ""}${num(a.evasion)}</td><td class="r num">${num(a.expected, 1)}%</td><td class="r num">${num(a.cap)}%</td>
        <td class="r num">${a.swings ? `${num(a.hits)} / ${num(a.swings)} (${num(a.observed, 1)}%)` : "?"}</td>
        <td class="r num">${a.swings ? `${num(a.observed_low)}–${num(a.observed_high)}%` : "?"}</td></tr>`).join("")}</table></div>
      <p class="muted small">"Expected" comes from your logged Accuracy against the monster's Evasion. Counting misses in one run is too noisy to act on, so it's only shown as a check.</p>`;
  }
  return `${conditionsBlock(t.conditions)}
    <div class="meters">${meters.join("")}</div><div class="list">${tips}</div>
    ${details ? `<details><summary>Show the numbers</summary>${details}</details>` : ""}`;
}

// One line that says how the monster went, so a collapsed card is still worth reading.
function monsterVerdict(t) {
  const warn = t.suggestions.filter((s) => s.level === "warn");
  if (warn.length) return `<span class="verdict warn">${esc(warn[0].title)}${warn.length > 1 ? ` <span class="muted">+${warn.length - 1} more</span>` : ""}</span>`;
  if (t.suggestions.some((s) => s.level === "good")) return `<span class="verdict good">At the caps</span>`;
  return `<span class="verdict muted">Nothing to judge yet</span>`;
}
// Collapsed by default; what's inside is only built when the card is first opened.
function monsterCard(t, open) {
  return `<details class="card monster" data-label="${esc(t.target)}" ${open ? "open" : ""}>
    <summary><div class="monster-head"><h3><a class="link" href="${monsterHref(t.target)}">${esc(t.target)}</a></h3>${known(t.known)}<span class="spacer"></span>
        <span class="muted small">${num(t.weapon_skills)} weapon skills · ${num(t.swings)} swings</span></div>
      <div class="row" style="margin-top:.35rem">${monsterVerdict(t)}<span class="spacer"></span><span class="muted small more"></span></div></summary>
    <div class="monster-body">${open ? monsterBody(t) : ""}</div></details>`;
}

// What you'd eaten, what that food gives, and what it came to with your own numbers.
function foodLine(foods) {
  if (!foods || !foods.length) return "";
  return `<div class="chips" style="margin-top:.6rem">${foods.map((f) => {
    const share = f.share < 0.99 ? ` · ${Math.max(Math.round(f.share * 100), 1)}% of your hits` : "";
    if (!f.name) return `<span class="status k-other" title="The Food status was up, but the addon didn't see you eat it (eaten before it was loaded, or an addon older than 0.6.5)."><span>Food: not identified${share}</span></span>`;
    const gives = [f.attack_text ? `Attack ${f.attack_text}` : "", f.accuracy_text ? `Accuracy ${f.accuracy_text}` : ""].filter(Boolean).join(", ");
    const worth = [f.attack != null ? `+${num(f.attack)} Attack` : "", f.accuracy != null ? `+${num(f.accuracy)} Accuracy` : ""].filter(Boolean).join(", ");
    return `<span class="status k-attack" title="${esc(gives || "No Attack or Accuracy on this food")}"><span>${esc(f.name)}</span>
      <span class="fx">${esc(worth ? `about ${worth} for you` : "no Attack or Accuracy")}</span>${share ? `<span class="up">${esc(share.slice(3))}</span>` : ""}</span>`;
  }).join("")}</div>`;
}

// A run is asked for in pieces, each filling its own part of the page as it arrives: the overview
// (who, when, food, group damage) and one request per monster. Nothing waits for anything else,
// and while the run is still going the pieces are asked for again and only what changed is redrawn.
async function runPage(token, uploader, session) {
  const query = `uploader=${encodeURIComponent(uploader)}&session=${encodeURIComponent(session)}`;
  const run = seenRuns[`${uploader}|${session}`];
  view.innerHTML = `<p><a class="link" href="#/">‹ Runs</a></p>
    <h1 id="r-title">Run</h1><p class="muted" id="r-sub">Loading the run…</p><div id="r-food"></div>
    <div class="list" style="margin-top:1rem"><div id="r-top"></div>
      <div class="row" id="r-order-row" hidden><span class="muted small" id="r-order-text"></span><span class="spacer"></span>
        <button class="button small icon" id="r-order" aria-label="Reverse the order of the monsters" title="Reverse the order">⇅</button></div>
      <div class="list" id="r-monsters"></div><div id="r-group"></div></div>
    <p class="muted small" style="margin-top:1.5rem">Every number here is your logged Attack and Accuracy checked against the monster's DEF and Evasion with the debuffs that were up at that moment.</p>`;
  const grow = () => requestAnimationFrame(() => view.querySelectorAll(".bar .fill, .dmg .fill").forEach((f) => (f.style.width = `${f.dataset.w}%`)));
  const monsters = new Map();   // monster name -> { slot, entries, text, end }
  // Monsters are listed by when you last hit them: the latest at the top, unless reversed.
  let oldestFirst = store.get("slog-run-order") === "oldest";
  const reorder = () => {
    const items = [...monsters.values()];
    $("r-order-row").hidden = items.length < 2;
    $("r-order-text").textContent = oldestFirst ? "First fought at the top" : "Last fought at the top";
    items.sort((a, b) => ((a.end ?? Infinity) - (b.end ?? Infinity)) * (oldestFirst ? 1 : -1));
    items.forEach((item, i) => { if ($("r-monsters").children[i] !== item.slot) $("r-monsters").insertBefore(item.slot, $("r-monsters").children[i] || null); });
  };
  $("r-order").onclick = () => { oldestFirst = !oldestFirst; store.set("slog-run-order", oldestFirst ? "oldest" : "newest"); reorder(); };
  let expected = null, lastEnd = run ? run.last : 0;

  const head = (zones, player, job, start, end) => {
    const w = when(start);
    $("r-title").textContent = (zones || []).join(", ") || "Run";
    $("r-sub").textContent = `${player || ""} · ${job || "?"} · ${w.full}, ${w.time} · ${duration(end - start)}`;
  };
  // What to change, across the monsters that have arrived so far.
  const drawTop = () => {
    const loaded = [...monsters.values()].filter((m) => m.entries).flatMap((m) => m.entries);
    const pending = [...monsters.values()].some((m) => !m.entries);
    const warn = loaded.flatMap((t) => t.suggestions.filter((s) => s.level === "warn").map((s) => ({ title: s.title, target: t.target }))).slice(0, 3);
    let html = "";
    if (warn.length) {
      if (loaded.length > 1 || pending) html = `<div class="card"><h3>What to change</h3><div class="list" style="margin-top:.5rem">${warn.map((s) =>
        `<div class="tip warn"><span class="title">${esc(s.title)}</span> <span class="muted small">on ${esc(s.target)}</span></div>`).join("")}</div></div>`;
    } else if (!pending && loaded.length) {
      html = loaded.some((t) => t.suggestions.some((s) => s.level === "good"))
        ? `<div class="card"><div class="tip good"><div class="title">Nothing to change</div><div class="muted small">On every monster we know well enough, you were at the caps.</div></div></div>`
        : `<div class="card"><div class="tip info"><div class="title">Still learning these monsters</div><div class="muted small">Advice appears once their DEF and Evasion are pinned down. Every hit you log gets it there faster.</div></div></div>`;
    }
    if ($("r-top").innerHTML !== html) $("r-top").innerHTML = html;
  };
  const loadMonster = async (name) => {
    if (!monsters.has(name)) {
      const slot = document.createElement("div");
      slot.className = "list";
      slot.innerHTML = `<div class="card monster pending"><div class="monster-head"><h3>${esc(name)}</h3><span class="spacer"></span><span class="muted small">Working it out…</span></div></div>`;
      $("r-monsters").appendChild(slot);
      monsters.set(name, { slot, entries: null, text: "", end: null });
      reorder();
    }
    const item = monsters.get(name);
    let data;
    try { data = await api(`api/report/monster?${query}&target=${encodeURIComponent(name)}`); }
    catch (e) { if (!item.entries && token === renderToken) item.slot.querySelector(".muted").textContent = "Couldn't load this one."; return; }
    if (token !== renderToken) return;
    const text = JSON.stringify(data.entries);
    if (text === item.text) return;   // nothing new for this monster: leave its card (and whether it's open) alone
    const open = new Set([...item.slot.querySelectorAll("details.monster[open]")].map((card) => card.dataset.label));
    const first = !item.entries;
    item.entries = data.entries; item.text = text;
    if (data.entries.length) item.end = Math.max(...data.entries.map((t) => t.end));
    const alone = (expected ? expected.length : monsters.size) === 1;
    item.slot.innerHTML = data.entries.map((t) => monsterCard(t, open.has(t.target) || (first && alone))).join("");
    item.slot.querySelectorAll("details.monster").forEach((card) => card.addEventListener("toggle", () => {
      const body = card.querySelector(".monster-body");
      if (card.open && !body.innerHTML) { body.innerHTML = monsterBody(item.entries.find((t) => t.target === card.dataset.label)); grow(); }
    }));
    grow();
    drawTop();
    reorder();
  };
  let groupText = "";
  const drawGroupCard = (group) => {
    const text = JSON.stringify(group || null);
    if (text === groupText) return;
    groupText = text;
    $("r-group").innerHTML = groupCard(group);
    if (!group) return;
    let shown = group;
    const draw = () => {
      $("group-rows").innerHTML = damageRows(shown, group);
      $("group-total").textContent = `${num(shown.total)} in ${duration(shown.minutes * 60)}`;
      $("group-legend").innerHTML = groupLegend(group);
      $("group-note").textContent = groupNote(group);
      grow();
    };
    $("r-group").querySelectorAll("[data-group]").forEach((b) => (b.onclick = () => {
      shown = b.dataset.group ? group.targets[b.dataset.group] : group;
      $("r-group").querySelectorAll("[data-group]").forEach((o) => o.classList.toggle("on", o === b));
      draw();
    }));
    $("r-group").querySelectorAll("[data-measure]").forEach((b) => (b.onclick = () => {
      measureId = b.dataset.measure;
      store.set("slog-measure", measureId);
      $("r-group").querySelectorAll("[data-measure]").forEach((o) => o.classList.toggle("on", o === b));
      draw();
    }));
    grow();
  };
  const loadOverview = async () => {
    let overview;
    try { overview = await api(`api/report/overview?${query}`); }
    catch (e) { if (token === renderToken && !expected) $("r-sub").innerHTML = `That run couldn't be loaded. <a class="link" href="#/">Back to runs</a>`; return; }
    if (token !== renderToken) return;
    showFit(overview.fitting);
    expected = [...new Set(overview.monsters.map((m) => m.name))];
    if (!overview.rows) { $("r-sub").textContent = "Nothing of yours was logged in this run."; return; }
    lastEnd = overview.end;
    head(overview.zones, overview.player, overview.job, overview.start, overview.end);
    const food = foodLine(overview.food);
    if ($("r-food").innerHTML !== food) $("r-food").innerHTML = food;
    drawGroupCard(overview.group);
    expected.filter((name) => !monsters.has(name)).forEach(loadMonster);   // one the run list didn't know about yet
    overview.monsters.forEach((m) => { const item = monsters.get(m.name); if (item) item.end = Math.max(item.end ?? 0, m.end); });
    reorder();
    drawTop();
  };

  if (run) {
    head(run.zones, run.player, run.jobs.join(", "), run.start, run.last);
    run.targets.forEach(loadMonster);
  }
  loadOverview();
  // A run that's still being fought: ask again every 20 s. Each piece comes straight back
  // unless that monster (or the run) has new rows, and only then is its section redrawn.
  every(20000, () => {
    if (token !== renderToken || Date.now() / 1000 - lastEnd > 900) return;
    loadOverview();
    [...monsters.keys()].forEach(loadMonster);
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
  if (defDone) return { rank: 2, text: "DEF verified", cls: "good", title: p.eva_state === "measured" ? "Evasion has been measured by one player and needs a second to agree." : "Evasion is still being measured." };
  if (p.def) return { rank: 1, text: p.confident ? "Pinned down" : "Rough", cls: p.confident ? "good" : "warn", title: "Still being measured." };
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
  { id: "family", label: "Family", text: true, key: (p) => (p.family && p.family !== "Not listed" ? p.family.toLowerCase() : null), cell: (p) => esc(p.family || "Not listed") },
  { id: "def", label: "DEF", num: true, key: (p) => p.def || null, cell: (p) => (p.def ? `${p.confident ? "" : "~"}${num(p.def)}` : "?") },
  { id: "eva", label: "Evasion", num: true, key: (p) => p.eva || p.eva_max || null, cell: (p) => evaText(p) },
  { id: "hp", label: "HP", num: true, key: (p) => p.hp || null, cell: (p) => { const hp = hpText(p); return hp ? esc(hp.value) : "?"; } },
  { id: "state", label: "Status", key: (p) => monsterState(p).rank, cell: (p) => monsterBadge(p) },
  { id: "seen", label: "Last logged", num: true, key: (p) => p.last_seen || null, cell: (p) => (p.last_seen ? esc(ago(Date.now() / 1000 - p.last_seen)) : "?") },
];
// The three ways to browse. A grouped tab leaves out the column it's grouped by.
const TABS = [
  { id: "zone", label: "By zone", hide: "zone", folds: true, groups: (p) => ((p.zones || []).length ? p.zones : ["Zone not logged"]), last: "Zone not logged" },
  { id: "family", label: "By family", hide: "family", folds: true, groups: (p) => [p.family || "Not listed"], last: "Not listed" },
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
        <input type="text" id="b-find" placeholder="Find a monster, zone or family" value="${esc(bestiary.q)}" aria-label="Find a monster, zone or family" style="max-width:18rem"></div>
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
  const landing = rates.length ? `<div class="card"><h3>How often debuffs land</h3><div class="tablewrap"><table><tr><th>Action</th><th class="r">Tries</th><th class="r">Landed</th><th class="r">Resisted</th><th class="r">Missed</th></tr>
    ${rates.map((r) => `<tr><td>${esc(r.action)}</td><td class="r num">${num(r.casts)}</td><td class="r num">${num(r.land_rate)}%</td><td class="r num">${num(r.resisted + r.no_effect)}</td><td class="r num">${num(r.missed)}</td></tr>`).join("")}</table></div></div>` : "";
  const mine = runs.length ? `<div class="card"><h3>Your runs against it</h3><div class="list" style="gap:.3rem">
    ${runs.map((r) => { const w = when(r.start); return `<a class="link" href="#/run/${encodeURIComponent(r.uploader)}/${encodeURIComponent(r.session)}">${esc(w.weekday)} ${w.day} ${esc(w.month)}, ${esc(w.time)} · ${esc(r.zones.join(", ") || "Unknown area")} · ${esc(r.jobs.join(", ") || "?")}</a>`; }).join("")}</div></div>` : "";
  const facts = [p.family && p.family !== "Not listed" ? `${p.family}${p.type ? ` (${p.type})` : ""}` : "", (p.zones || []).join(", "), p.last_seen ? `last logged ${ago(Date.now() / 1000 - p.last_seen)}` : "",
                 `${num(p.hits)} hits and ${num(p.swings)} swings logged`].filter(Boolean).join(" · ");

  view.innerHTML = `${back}
    <div class="monster-head" style="margin-top:.4rem"><h1 style="margin:0">${esc(p.target)}</h1>${monsterBadge(p)}</div>
    <p class="muted">${esc(facts)}</p>
    <div class="list rise" style="margin-top:1rem">
      <div class="card"><div class="stats">${def}${eva}${hp}</div>
        ${(p.notes || []).map((n) => `<div class="note warn small">${esc(n)}</div>`).join("")}</div>
      <div class="card"><h3>Debuffs measured on it</h3>${debuffs}</div>
      ${landing}${mine}</div>`;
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
    body = `<div class="banner"><div class="stars"></div><h1>Let's get your runs in</h1>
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
      <div class="card" style="margin-top:1rem"><h3>Load it every time</h3><p class="muted small">Add this line to <code>Windower/scripts/init.txt</code> and you can forget about it:</p>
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
    body = `<div class="banner"><div class="stars"></div><h1>You're all set</h1>
      <p>${player ? `${esc(player)}'s hits are arriving.` : "Your hits will show up as soon as you fight."} After a run, come back here for the report.</p>
      <a class="button primary" href="#/" id="s-finish">See my runs</a></div>
      <h2>Worth knowing</h2><div class="hiw rise">
        <div class="card"><h3>The in-game box</h3><p class="muted small">Once a monster is known, a small box shows how far you are from the caps, live. Drag it anywhere. <code>//slog hud off</code> hides it.</p></div>
        <div class="card"><h3>Let it pick your set</h3><p class="muted small"><code>//slog automode on</code> switches your WeaponskillMode between capped and not-capped sets by itself.</p></div>
        <div class="card"><h3>Hard modes</h3><p class="muted small">Before a hard-mode fight type <code>//slog flag hard</code> (or <code>v25</code>) so it's learned as its own monster. <code>//slog flag clear</code> after.</p></div>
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
  timers.forEach(clearInterval);
  timers = [];
  const token = ++renderToken;
  const parts = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const page = parts[0] || "runs";
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === (page === "run" ? "runs" : page === "monster" ? "monsters" : page)));
  showWho();
  window.scrollTo(0, 0);
  if (page === "run" && parts[1] && parts[2]) runPage(token, parts[1], parts[2]);
  else if (page === "monsters") monsters(token);
  else if (page === "monster" && parts[1]) monsterPage(token, parts.slice(1).join("/"));
  else if (page === "setup") setupPage(token);
  else home(token);
}
window.addEventListener("hashchange", route);
route();
