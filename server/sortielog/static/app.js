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
  if (seconds < 86400 * 2) return `${Math.round(seconds / 3600)} hours ago`;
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
  $("live").innerHTML = `<div class="card" style="margin-bottom:1.4rem"><div class="row"><span class="live-dot"></span><h3 style="margin:0">Right now: ${esc(mine.target)}</h3>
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
const rangeText = ([strong, weak]) => Math.round(strong) === Math.round(weak) ? `${num(weak)}%` : `${num(strong)}% to ${num(weak)}%`;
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
  const effect = (d) => [d.def_range ? `${rangeText(d.def_range)} DEF` : "", d.def != null ? `${d.def > 0 ? "+" : ""}${num(d.def, 1)}% DEF` : "", d.eva != null ? `${d.eva > 0 ? "+" : ""}${num(d.eva)} Eva` : ""].filter(Boolean).join(", ");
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

function monsterCard(t) {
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
  return `<div class="card"><div class="monster-head"><h3>${esc(t.target)}</h3>${known(t.known)}<span class="spacer"></span>
      <span class="muted small">${num(t.weapon_skills)} weapon skills · ${num(t.swings)} swings</span></div>
    ${conditionsBlock(t.conditions)}
    <div class="meters">${meters.join("")}</div><div class="list">${tips}</div>
    ${details ? `<details><summary>Show the numbers</summary>${details}</details>` : ""}</div>`;
}

async function runPage(token, uploader, session) {
  view.innerHTML = `<div class="empty">Loading the run…</div>`;
  let report;
  try { report = await api(`api/report?uploader=${encodeURIComponent(uploader)}&session=${encodeURIComponent(session)}`); }
  catch (e) { view.innerHTML = `<div class="empty">That run couldn't be loaded. <a class="link" href="#/">Back to runs</a></div>`; return; }
  if (token !== renderToken) return;
  showFit(report.fitting);
  if (!report.targets.length) { view.innerHTML = `<p><a class="link" href="#/">‹ Runs</a></p><div class="empty">Nothing of yours was logged in this run.</div>`; return; }
  const w = when(report.start);
  const head = report.headline || [];
  // With one monster its own card says it all; the summary earns its place only across several.
  const top = head.length
    ? (report.targets.length > 1 ? `<div class="card"><h3>What to change</h3><div class="list" style="margin-top:.5rem">${head.map((s) =>
        `<div class="tip warn"><span class="title">${esc(s.title)}</span> <span class="muted small">on ${esc(s.target)}</span></div>`).join("")}</div></div>` : "")
    : report.targets.some((t) => t.suggestions.some((s) => s.level === "good"))
      ? `<div class="card"><div class="tip good"><div class="title">Nothing to change</div><div class="muted small">On every monster we know well enough, you were at the caps.</div></div></div>`
      : `<div class="card"><div class="tip info"><div class="title">Still learning these monsters</div><div class="muted small">Advice appears once their DEF and Evasion are pinned down. Every hit you log gets it there faster.</div></div></div>`;
  view.innerHTML = `<p><a class="link" href="#/">‹ Runs</a></p>
    <h1>${esc((report.zones || []).join(", ") || "Run")}</h1>
    <p class="muted">${esc(report.player || "")} · ${esc(report.job || "?")} · ${esc(w.full)}, ${esc(w.time)} · ${esc(duration(report.end - report.start))}</p>
    <div class="list rise" style="margin-top:1rem">${top}${report.targets.map(monsterCard).join("")}${groupCard(report.group)}</div>
    <p class="muted small" style="margin-top:1.5rem">Every number here is your logged Attack and Accuracy checked against the monster's DEF and Evasion with the debuffs that were up at that moment.</p>`;
  const grow = () => requestAnimationFrame(() => view.querySelectorAll(".bar .fill, .dmg .fill").forEach((f) => (f.style.width = `${f.dataset.w}%`)));
  grow();
  let shown = report.group;
  const drawGroup = () => {
    $("group-rows").innerHTML = damageRows(shown, report.group);
    $("group-total").textContent = `${num(shown.total)} in ${duration(shown.minutes * 60)}`;
    $("group-legend").innerHTML = groupLegend(report.group);
    $("group-note").textContent = groupNote(report.group);
    grow();
  };
  view.querySelectorAll("[data-group]").forEach((b) => (b.onclick = () => {
    shown = b.dataset.group ? report.group.targets[b.dataset.group] : report.group;
    view.querySelectorAll("[data-group]").forEach((o) => o.classList.toggle("on", o === b));
    drawGroup();
  }));
  view.querySelectorAll("[data-measure]").forEach((b) => (b.onclick = () => {
    measureId = b.dataset.measure;
    store.set("slog-measure", measureId);
    view.querySelectorAll("[data-measure]").forEach((o) => o.classList.toggle("on", o === b));
    drawGroup();
  }));
}

// ---------------------------------------------------------------- monsters and the planner
const CLASSES = { "1h": ["One-handed", 3.625, 3.25, 99], h2h: ["Hand-to-hand", 3.875, 3.5, 99], gkt: ["Great katana", 3.875, 3.5, 95],
                  "2h": ["Two-handed", 4.125, 3.75, 95], scythe: ["Scythe", 4.375, 4.0, 95] };
const plan = Object.assign({ attack: "", accuracy: "", sub: "", cls: "1h", tags: {}, from: null }, store.get("slog-plan") || {});

function planResult(p) {
  const [, capRatio, cap, hitCap] = CLASSES[plan.cls];
  const on = plan.tags[p.target] || [];
  const out = [];
  if (p.def && Number(plan.attack) > 0) {
    let def = p.def;
    on.forEach((tag) => { if (p.def_effects[tag] != null) def *= 1 + p.def_effects[tag] / 100; });
    // A variable debuff counts at the weakest strength measured, so the plan doesn't promise too much.
    on.forEach((tag) => { if ((p.def_variable || {})[tag]) def *= 1 + p.def_variable[tag].weakest / 100; });
    const attack = Number(plan.attack), need = capRatio * def, ratio = attack / def;
    if (ratio >= capRatio) {
      const pdl = Math.max((ratio - 0.375) / cap - 1, 0) * 100;
      out.push(`<div><span class="badge good">High buff</span> You'd be at the pDIF cap (its DEF ${num(def)}, cap needs ${num(need)} Attack). Up to <b>${num(pdl)}% PDL</b> pays off; more Attack doesn't.</div>`);
    } else {
      out.push(`<div><span class="badge warn">Not high buff</span> <b>${num(need - attack)} Attack short</b> of the pDIF cap (its DEF ${num(def)}, cap needs ${num(need)}). PDL does nothing here: bring Attack and WSD.</div>`);
    }
  } else if (!p.def) out.push(`<div class="muted">Its DEF isn't known yet, so the Attack side can't be planned.</div>`);
  const eva0 = p.eva ?? p.eva_max;
  if (eva0 != null && Number(plan.accuracy) > 0) {
    let eva = eva0;
    on.forEach((tag) => { if (p.eva_effects[tag] != null) eva += p.eva_effects[tag]; });
    const acc = Number(plan.accuracy), need = eva + 2 * (hitCap - 75), rate = Math.min(Math.max(75 + (acc - eva) / 2, 20), hitCap);
    const most = p.eva == null ? "at most " : "";
    out.push(acc >= need
      ? `<div><span class="badge good">Hit capped</span> ${num(hitCap)}% with ${p.eva == null ? "at least " : ""}${num(acc - need)} Accuracy to spare.</div>`
      : `<div><span class="badge warn">${num(rate)}% to hit</span> ${most}<b>${num(need - acc)} more Accuracy</b> reaches the ${num(hitCap)}% cap.</div>`);
  }
  if (eva0 != null && Number(plan.sub) > 0 && plan.cls === "1h") {
    let eva = eva0;
    on.forEach((tag) => { if (p.eva_effects[tag] != null) eva += p.eva_effects[tag]; });
    const acc = Number(plan.sub), need = eva + 40, rate = Math.min(Math.max(75 + (acc - eva) / 2, 20), 95);
    out.push(acc >= need
      ? `<div><span class="badge good">Off hand capped</span> 95% with ${p.eva == null ? "at least " : ""}${num(acc - need)} Accuracy to spare.</div>`
      : `<div><span class="badge warn">Off hand ${num(rate)}%</span> ${p.eva == null ? "at most " : ""}<b>${num(need - acc)} more Accuracy</b> on the off hand reaches its 95% cap.</div>`);
  }
  return out.join("") || `<div class="muted">Pick one of your buff states above to see where you'd stand.</div>`;
}

function monsterProfile(p, rates) {
  const effects = Object.entries(p.def_effects || {}).map(([tag, pct]) => [tag, `${pct > 0 ? "+" : ""}${num(pct, 1)}% DEF`])
    .concat(Object.entries(p.def_variable || {}).map(([tag, seen]) => [tag, `${rangeText([seen.strongest, seen.weakest])} DEF, varies by caster`]))
    .concat(Object.entries(p.eva_effects || {}).map(([tag, off]) => [tag, `${off > 0 ? "+" : ""}${num(off)} Evasion`]));
  const on = plan.tags[p.target] || [];
  const toggles = effects.map(([tag, text]) => `<button class="toggle ${on.includes(tag) ? "on" : ""}" data-target="${esc(p.target)}" data-tag="${esc(tag)}">${esc(tag)} <span class="muted">${esc(text)}</span></button>`).join("");
  const mine = rates.filter((r) => r.target === p.target && r.land_rate != null);
  const landing = mine.length ? `<details><summary>How often debuffs land</summary><div class="tablewrap"><table><tr><th>Action</th><th class="r">Tries</th><th class="r">Landed</th><th class="r">Resisted</th><th class="r">Missed</th></tr>
    ${mine.map((r) => `<tr><td>${esc(r.action)}</td><td class="r num">${num(r.casts)}</td><td class="r num">${num(r.land_rate)}%</td><td class="r num">${num(r.resisted + r.no_effect)}</td><td class="r num">${num(r.missed)}</td></tr>`).join("")}</table></div></details>` : "";
  const stateText = (state, by) => state === "verified" ? " · verified" : state === "measured" ? ` · from ${by.length === 1 ? esc(by[0]) : "one player"} only` : "";
  const def = p.def ? `<div class="stat"><span class="v num">${num(p.def)}</span><span class="muted small">DEF ${p.confident ? "" : "(rough) "}· ${num(p.def_low)}–${num(p.def_high)}${stateText(p.def_state, p.def_measured_by || [])}</span></div>`
    : `<div class="stat"><span class="v muted">?</span><span class="muted small">DEF: ${esc((p.def_status || "need more hits").split(":")[0])}</span></div>`;
  const eva = p.eva ? `<div class="stat"><span class="v num">${num(p.eva)}</span><span class="muted small">Evasion${stateText(p.eva_state, p.eva_measured_by || [])}</span></div>`
    : p.eva_max ? `<div class="stat"><span class="v num">≤ ${num(p.eva_max)}</span><span class="muted small">Evasion (upper limit)</span></div>`
    : `<div class="stat"><span class="v muted">?</span><span class="muted small">Evasion: need more swings</span></div>`;
  const hpInfo = hpText(p);
  const hp = hpInfo ? `<div class="stat" title="${esc(hpInfo.title)}"><span class="v num">${esc(hpInfo.value)}</span><span class="muted small">${esc(hpInfo.note)}</span></div>` : "";
  return `<div class="card" data-monster="${esc(p.target)}"><div class="monster-head"><h3>${esc(p.target)}</h3>
      ${monsterBadge(p)}</div>
    <div class="stats">${def}${eva}${hp}</div>
    ${(p.notes || []).map((n) => `<div class="note warn small">${esc(n)}</div>`).join("")}
    ${effects.length ? `<div class="muted small">Debuffs measured on it. Tick the ones you expect to have up:</div><div class="chips" style="margin-top:.4rem">${toggles}</div>`
                     : `<div class="muted small">No debuff has been measured on it yet.</div>`}
    <div class="result" data-result>${planResult(p)}</div>${landing}</div>`;
}

// Where the monster stands. DEF is final after one locked fit (Attack is read from the game);
// Evasion needs two players who agree, because Accuracy is typed in or read from /checkparam.
function monsterBadge(p) {
  const defDone = p.def_state === "verified", evaDone = p.eva_state === "verified";
  if (defDone && evaDone) return `<span class="badge good" title="DEF and Evasion are final. No more data is needed for this monster.">Verified</span>`;
  if (defDone) return `<span class="badge good" title="${p.eva_state === "measured" ? "Evasion has been measured by one player and needs a second to agree." : "Evasion is still being measured."}">DEF verified</span>`;
  return `<span class="badge ${p.confident ? "good" : "warn"}">${p.confident ? "Pinned down" : "Still learning"}</span>`;
}

async function monsters(token) {
  view.innerHTML = `<div class="empty">Loading…</div>`;
  let data;
  try { data = await api("api/profiles"); } catch (e) { view.innerHTML = `<div class="empty">Couldn't load the monsters.</div>`; return; }
  if (token !== renderToken) return;
  showFit(data.fitting);
  const list = Object.values(data.profiles).sort((a, b) => a.target.localeCompare(b.target));
  if (!list.length) { view.innerHTML = `<h1>Monsters</h1><div class="empty">${data.status === "fitting" ? "Working out the first estimates. This takes a few minutes on a small server." : "Nothing logged yet."}</div>`; return; }
  let sets = [];
  if (me) { try { sets = await api(`api/loadouts?uploader=${encodeURIComponent(me.uploader)}&player=${encodeURIComponent(me.player)}`); } catch (e) {} }
  if (token !== renderToken) return;
  const setKey = (l) => `${l.job}|${l.weapon_class}|${l.buffs.map((b) => b.name).join(";")}`;
  const now = Date.now() / 1000;
  const tiles = sets.map((l, i) => `<button class="tile loadout ${plan.from === setKey(l) ? "on" : ""}" data-set="${i}">
      <span class="top"><strong>${esc(l.job)}</strong><span class="muted small">${esc(l.weapon)} · ${num(l.hits)} hits · ${esc(ago(now - l.last))}</span></span>
      <span class="chips">${l.buffs.map((b) => statusChip(b)).join("") || '<span class="muted small">No Attack or Accuracy buffs</span>'}</span>
      <span class="figs"><span><b class="num">${l.ws_attack != null ? num(l.ws_attack) : l.melee_attack != null ? num(l.melee_attack) : "?"}</b><span class="muted small">${l.ws_attack != null ? "Attack (WS set)" : "Attack (melee set)"}</span></span>
        <span><b class="num">${l.accuracy != null ? num(l.accuracy) : "?"}</b><span class="muted small">Accuracy</span></span>
        ${l.acc_sub != null ? `<span><b class="num">${num(l.acc_sub)}</b><span class="muted small">Off hand</span></span>` : ""}</span></button>`).join("");
  const manual = `<div class="planner"><label><span>Attack in your weapon skill set</span><input type="number" id="p-attack" inputmode="numeric" placeholder="e.g. 2275" value="${esc(plan.attack)}"></label>
      <label><span>Accuracy</span><input type="number" id="p-accuracy" inputmode="numeric" placeholder="e.g. 1480" value="${esc(plan.accuracy)}"></label>
      <label><span>Weapon</span><select id="p-class">${Object.entries(CLASSES).map(([k, v]) => `<option value="${k}" ${plan.cls === k ? "selected" : ""}>${v[0]}</option>`).join("")}</select></label></div>
    <p class="muted small" style="margin:.5rem 0 0">Both are on the in-game <code>/checkparam</code> line; Attack is also on your equipment screen.</p>`;
  const starter = sets.length
    ? `<p class="muted small">Is it a high-buff fight for you? Pick the buffs you expect to have. The numbers are what the addon logged on you with those buffs up, so there's nothing to look up. Then tick the debuffs on each monster below.</p>
       <div class="tiles loadouts">${tiles}</div><details class="inline" style="margin-top:.8rem"><summary>Or type the numbers yourself</summary>${manual}</details>`
    : `<p class="muted small">Is it a high-buff fight for you? ${me ? "Once you've logged a run, your own buff states show up here to pick from." : `<a class="link" href="#/">Pick your character</a> and your own logged buff states show up here to pick from.`} Until then, type the numbers you expect to have, then tick the debuffs on each monster below.</p>${manual}`;
  view.innerHTML = `<h1>Monsters</h1><p class="muted">What everyone's hits have taught us, and what it means for the gear you bring.</p>
    <div class="card" style="margin-top:1rem"><h3>Plan a fight</h3>${starter}</div>
    <div class="list rise" style="margin-top:1rem">${list.map((p) => monsterProfile(p, data.debuff_rates || [])).join("")}</div>
    <p class="muted small" style="margin-top:1.5rem"><a class="link" href="data">Model details</a>: every fit, segment check, anomaly and damage spread behind these numbers.</p>`;
  const refresh = () => {
    store.set("slog-plan", plan);
    view.querySelectorAll("[data-monster]").forEach((card) => (card.querySelector("[data-result]").innerHTML = planResult(data.profiles[card.dataset.monster])));
  };
  const typed = () => { plan.from = null; plan.sub = ""; view.querySelectorAll(".loadout").forEach((t) => t.classList.remove("on")); refresh(); };
  $("p-attack").oninput = (e) => { plan.attack = e.target.value; typed(); };
  $("p-accuracy").oninput = (e) => { plan.accuracy = e.target.value; typed(); };
  $("p-class").onchange = (e) => { plan.cls = e.target.value; typed(); };
  view.querySelectorAll(".loadout").forEach((b) => (b.onclick = () => {
    const l = sets[Number(b.dataset.set)];
    Object.assign(plan, { attack: Math.round(l.ws_attack ?? l.melee_attack ?? 0) || "", accuracy: l.accuracy != null ? Math.round(l.accuracy) : "",
                          sub: l.acc_sub != null ? Math.round(l.acc_sub) : "", cls: l.weapon_class, from: setKey(l) });
    view.querySelectorAll(".loadout").forEach((t) => t.classList.toggle("on", t === b));
    $("p-attack").value = plan.attack; $("p-accuracy").value = plan.accuracy; $("p-class").value = plan.cls;
    refresh();
  }));
  view.querySelectorAll(".toggle[data-tag]").forEach((b) => (b.onclick = () => {
    const tags = (plan.tags[b.dataset.target] = plan.tags[b.dataset.target] || []);
    const at = tags.indexOf(b.dataset.tag);
    at < 0 ? tags.push(b.dataset.tag) : tags.splice(at, 1);
    b.classList.toggle("on", at < 0);
    refresh();
  }));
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
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === (page === "run" ? "runs" : page)));
  showWho();
  window.scrollTo(0, 0);
  if (page === "run" && parts[1] && parts[2]) runPage(token, parts[1], parts[2]);
  else if (page === "monsters") monsters(token);
  else if (page === "setup") setupPage(token);
  else home(token);
}
window.addEventListener("hashchange", route);
route();
