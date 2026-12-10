// ToxiGuard command-post dashboard. Plain JS, no build step.
"use strict";

const $ = (id) => document.getElementById(id);
const BOUNDS = { x0: -45, y0: -12, w: 290, h: 177 };     // metres shown on the map
const GAS_LABEL = { co: "CO", ch4: "CH₄", nh3: "NH₃" };
const LEVELS = ["SAFE", "LOW", "MODERATE", "HIGH", "CRITICAL", "EXTREME"];

const S = {
  snap: null, heat: null, selected: null, placeGas: "", showTruth: false,
  ws: null, history: [], historyFor: null, lastHistoryFetch: 0, hoverT: null,
  showTable: false, cards: new Map(), alertSig: "", leakSig: "", markers: [],
};

// ------------------------------------------------------------------ helpers
const cssVar = (name) => getComputedStyle(document.querySelector(".viz-root")).getPropertyValue(name).trim();
const LEVEL_VARS = ["--good", "--low", "--warning", "--serious", "--critical", "--critical"];
const levelColor = (l) => cssVar(LEVEL_VARS[l] || "--low");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const short = (callsign) => callsign.replace(/^([A-Z])[A-Z]*-(\d+)$/, "$1$2");

function fmtClock(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h ? `T+${h}:${mm}:${ss}` : `T+${mm}:${ss}`;
}
function fmtTimer(min) {
  if (min === null || min === undefined) return "--:--";
  const s = Math.max(0, Math.round(min * 60));
  if (s >= 6000) return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}
function badge(level) {
  return `<span class="badge lvl-${level}"><span class="bd"></span>${LEVELS[level]}</span>`;
}
function setHTML(el, html) { if (el._h !== html) { el.innerHTML = html; el._h = html; } }
function setText(el, txt) { if (el.textContent !== txt) el.textContent = txt; }

let toastTimer;
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => (t.hidden = true), 3000);
}
async function api(path, body) {
  try {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : r.statusText);
    return data;
  } catch (e) { toast(`Request failed: ${e.message}`); return null; }
}

// ------------------------------------------------------------------ websocket
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  S.ws = ws;
  ws.onopen = () => { $("conn").className = "conn ok"; $("conn").lastChild.textContent = "live"; };
  ws.onclose = () => {
    $("conn").className = "conn"; $("conn").lastChild.textContent = "offline – reconnecting";
    setTimeout(connect, 1500);
  };
  ws.onmessage = (ev) => {
    const snap = JSON.parse(ev.data);
    if (snap.heatmap) S.heat = snap.heatmap;
    if (S.snap && snap.scenario !== S.snap.scenario) S.selected = null;
    S.snap = snap;
    render();
  };
}

// ------------------------------------------------------------------ render
function render() {
  const s = S.snap; if (!s) return;
  if (S.selected === null && s.soldiers.length) S.selected = s.soldiers[0].id;
  if (!s.soldiers.some((x) => x.id === S.selected)) S.selected = s.soldiers.length ? s.soldiers[0].id : null;
  renderHeader(s); renderKpis(s); drawMap(); renderLegend(); renderLeaks(s);
  renderSoldiers(s); renderAlerts(s); renderSettings(s); renderRadio(s); renderDetail(s);
}

function renderHeader(s) {
  setText($("clock"), fmtClock(s.t));
  setText($("scenario-desc"), s.scenarios[s.scenario] || s.scenario);
  const sel = $("scenario");
  if (!sel.options.length) {
    for (const [k, v] of Object.entries(s.scenarios)) sel.add(new Option(k.replace(/_/g, " "), k));
    sel.title = "Choose a scenario, then Restart";
  }
  if (document.activeElement !== sel && !sel.dataset.dirty) sel.value = s.scenario;
  for (const b of $("speed").querySelectorAll("button")) b.classList.toggle("on", Number(b.dataset.speed) === s.speed);
  setText($("pause"), s.paused ? "Resume" : "Pause");
}

function renderKpis(s) {
  const sol = s.soldiers;
  const danger = sol.filter((x) => x.threat >= 3 && x.state !== "EXTRACTED");
  const timed = sol.filter((x) => x.minutes_remaining !== null && x.state !== "EXTRACTED")
    .sort((a, b) => a.minutes_remaining - b.minutes_remaining);
  const down = sol.filter((x) => x.man_down);
  const off = sol.filter((x) => x.link === "OFFLINE");
  const ext = sol.filter((x) => x.state === "EXTRACTED");
  const kpi = (id, val, sub, alarm) => {
    setText($(id), String(val)); setText($(id + "-sub"), sub || " ");
    $(id).parentElement.classList.toggle("alarm", !!alarm);
  };
  kpi("k-danger", `${danger.length} / ${sol.length}`, danger.map((x) => x.callsign).join(", "), danger.length);
  if (timed.length) {
    kpi("k-timer", fmtTimer(timed[0].minutes_remaining), `${timed[0].callsign} · limited by ${(timed[0].limiting || "").toUpperCase()}`,
      timed[0].minutes_remaining < 15);
  } else kpi("k-timer", "No limit", "no dangerous exposure", false);
  kpi("k-down", down.length, down.length ? down.map((x) => `${x.callsign} @ (${x.x.toFixed(0)}, ${x.y.toFixed(0)})`).join(", ") : "", down.length);
  kpi("k-offline", off.length, off.map((x) => `${x.callsign} (${Math.round(x.last_seen_s)} s)`).join(", "), off.length);
  kpi("k-extracted", `${ext.length} / ${sol.length}`, ext.length === sol.length && sol.length ? "everyone at a rally point" : "", false);
  kpi("k-alerts", s.unacked_critical, s.unacked_critical ? "see Alerts panel" : "", s.unacked_critical);
}

// ------------------------------------------------------------------ map
function mapGeom() {
  const c = $("map");
  const w = c.clientWidth, h = Math.round((w * BOUNDS.h) / BOUNDS.w);
  const dpr = window.devicePixelRatio || 1;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
    c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); c.style.height = h + "px";
  }
  const k = w / BOUNDS.w;
  return { c, w, h, dpr, k,
    px: (x, y) => [(x - BOUNDS.x0) * k, (y - BOUNDS.y0) * k],
    world: (px, py) => [px / k + BOUNDS.x0, py / k + BOUNDS.y0] };
}

function soldierPos(s) {
  return S.showTruth && s.truth ? [s.truth.x, s.truth.y] : [s.x, s.y];
}

function drawMap() {
  const s = S.snap; const g = mapGeom(); const ctx = g.c.getContext("2d");
  ctx.setTransform(g.dpr, 0, 0, g.dpr, 0, 0);
  const text = cssVar("--text-primary"), muted = cssVar("--text-secondary"), surface = cssVar("--surface-1");
  ctx.fillStyle = cssVar("--outside-fill"); ctx.fillRect(0, 0, g.w, g.h);

  // operating area
  const [ax, ay] = g.px(0, 0), aw = s.area.w * g.k, ah = s.area.h * g.k;
  ctx.fillStyle = cssVar("--area-fill"); ctx.fillRect(ax, ay, aw, ah);

  // hazard heat map (single hue, alpha = hazard index)
  if (S.heat) {
    const ny = S.heat.length, nx = S.heat[0].length, cw = aw / nx, ch = ah / ny;
    const heat = cssVar("--heat");
    for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
      const v = S.heat[j][i]; if (v < 0.03) continue;
      ctx.fillStyle = `rgba(${heat}, ${(0.06 + 0.84 * v).toFixed(3)})`;
      ctx.fillRect(ax + i * cw, ay + j * ch, Math.ceil(cw), Math.ceil(ch));
    }
  }
  // 20 m grid
  ctx.strokeStyle = cssVar("--grid"); ctx.lineWidth = 1; ctx.beginPath();
  for (let x = 20; x < s.area.w; x += 20) { const [p] = g.px(x, 0); ctx.moveTo(p + 0.5, ay); ctx.lineTo(p + 0.5, ay + ah); }
  for (let y = 20; y < s.area.h; y += 20) { const [, p] = g.px(0, y); ctx.moveTo(ax, p + 0.5); ctx.lineTo(ax + aw, p + 0.5); }
  ctx.stroke();
  ctx.strokeStyle = muted; ctx.lineWidth = 1.5; ctx.strokeRect(ax, ay, aw, ah);
  ctx.fillStyle = muted; ctx.font = "11px system-ui"; ctx.textAlign = "left";
  ctx.fillText(`Operating area ${s.area.w} × ${s.area.h} m`, ax + 6, ay + 14);

  // leaks
  for (const lk of s.leaks) {
    if (!lk.started) continue;
    const [lx, ly] = g.px(lk.x, lk.y);
    ctx.setLineDash([4, 4]); ctx.strokeStyle = `rgba(${cssVar("--heat")}, 0.9)`; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.arc(lx, ly, lk.radius * g.k, 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = lk.active ? cssVar("--serious") : muted;
    ctx.beginPath(); ctx.moveTo(lx, ly - 8); ctx.lineTo(lx + 7, ly + 5); ctx.lineTo(lx - 7, ly + 5); ctx.closePath(); ctx.fill();
    ctx.strokeStyle = surface; ctx.lineWidth = 2; ctx.stroke();
    ctx.fillStyle = text; ctx.font = "600 11px system-ui"; ctx.textAlign = "center";
    ctx.fillText(`${GAS_LABEL[lk.gas]}${lk.active ? "" : " (stopped)"}`, lx, ly + 18);
  }

  // exits + rally points
  s.exits.forEach((e, i) => {
    const [ex, ey] = g.px(e.x, e.y);
    ctx.fillStyle = cssVar("--good"); ctx.fillRect(ex - 6, ey - 6, 12, 12);
    ctx.strokeStyle = surface; ctx.lineWidth = 2; ctx.strokeRect(ex - 6, ey - 6, 12, 12);
    ctx.fillStyle = text; ctx.font = "600 11px system-ui";
    ctx.textAlign = e.x <= 0 ? "right" : e.x >= s.area.w ? "left" : "center";
    const off = e.x <= 0 ? [-10, 4] : e.x >= s.area.w ? [10, 4] : [0, 20];
    ctx.fillText(`EXIT ${i + 1}`, ex + off[0], ey + off[1]);
  });

  // gateway
  const [gx, gy] = g.px(s.gateway.x, s.gateway.y);
  ctx.fillStyle = cssVar("--series-1"); ctx.fillRect(gx - 7, gy - 7, 14, 14);
  ctx.strokeStyle = surface; ctx.lineWidth = 2; ctx.strokeRect(gx - 7, gy - 7, 14, 14);
  ctx.fillStyle = text; ctx.font = "600 11px system-ui"; ctx.textAlign = "left";
  ctx.fillText("GATEWAY", gx + 11, gy + 4);

  // soldiers
  S.markers = [];
  const order = [...s.soldiers].sort((a, b) => a.threat - b.threat);
  for (const so of order) {
    if (so.readings && !Object.keys(so.readings).length) continue;
    if (so.link === "WAITING") continue;
    const [wx, wy] = soldierPos(so);
    const [x, y] = g.px(wx, wy);
    // evacuation route
    if ((so.state === "EVACUATING") && so.exit_id !== null && s.exits[so.exit_id]) {
      const e = s.exits[so.exit_id]; const [ex, ey] = g.px(e.x, e.y);
      ctx.setLineDash([3, 4]); ctx.strokeStyle = cssVar("--good"); ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(ex, ey); ctx.stroke(); ctx.setLineDash([]);
    }
    if (S.showTruth && so.truth) {   // reported vs true position
      const [rx, ry] = g.px(so.x, so.y);
      ctx.strokeStyle = muted; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(rx, ry); ctx.lineTo(x, y); ctx.stroke();
    }
    const col = levelColor(so.threat);
    if (so.id === S.selected) {
      ctx.strokeStyle = cssVar("--series-1"); ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x, y, 12, 0, Math.PI * 2); ctx.stroke();
    }
    if (so.link === "OFFLINE") {
      ctx.setLineDash([3, 3]); ctx.strokeStyle = col; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x, y, 7, 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = text; ctx.font = "700 10px system-ui"; ctx.textAlign = "center"; ctx.fillText("?", x, y + 3.5);
    } else {
      ctx.fillStyle = col; ctx.beginPath(); ctx.arc(x, y, 7, 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = surface; ctx.lineWidth = 2; ctx.stroke();
      if (so.threat === 5) { ctx.strokeStyle = col; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(x, y, 9.5, 0, Math.PI * 2); ctx.stroke(); }
    }
    if (so.man_down) {
      ctx.strokeStyle = cssVar("--on-critical"); ctx.lineWidth = 2; ctx.beginPath();
      ctx.moveTo(x - 3.5, y - 3.5); ctx.lineTo(x + 3.5, y + 3.5); ctx.moveTo(x + 3.5, y - 3.5); ctx.lineTo(x - 3.5, y + 3.5); ctx.stroke();
    }
    ctx.font = "600 11px system-ui"; ctx.textAlign = "left";
    const label = short(so.callsign);
    ctx.lineWidth = 3; ctx.strokeStyle = surface; ctx.strokeText(label, x + 10, y - 7);
    ctx.fillStyle = text; ctx.fillText(label, x + 10, y - 7);
    S.markers.push({ id: so.id, x, y });
  }
}

function renderLegend() {
  const items = LEVELS.map((n, i) => `<span class="item"><span class="sw" style="background:${levelColor(i)}"></span>${n}</span>`).join("");
  setHTML($("map-legend"), `${items}
    <span class="item"><span class="ramp"></span>gas hazard, log scale (mid-tone ≈ danger threshold)</span>
    <span class="item">▲ leak · ■ <span style="color:var(--good)">exit</span> · ■ <span style="color:var(--series-1)">gateway</span></span>
    <span class="item">◌? lost contact · ✕ man down · dashed line = evacuation route</span>`);
}

function renderLeaks(s) {
  const sig = s.leaks.map((l) => `${l.id}:${l.active}:${l.started}`).join(",");
  const box = $("leaks");
  if (sig !== S.leakSig) {
    S.leakSig = sig;
    box.innerHTML = s.leaks.length ? s.leaks.map((l) => `
      <span class="leak-chip ${l.active ? "" : "stopped"}">
        <b>${GAS_LABEL[l.gas]} #${l.id}</b> <span data-leak="${l.id}"></span>
        ${l.active ? `<button class="btn small" data-stop="${l.id}">Stop</button>` : ""}
      </span>`).join("") : `<span class="muted small">No leaks. Pick a gas above and click inside the area.</span>`;
  }
  for (const l of s.leaks) {
    const el = box.querySelector(`[data-leak="${l.id}"]`);
    if (el) setText(el, l.started ? `${l.level.toFixed(l.unit === "ppm" ? 0 : 1)} ${l.unit} at source · ⌀ ${Math.round(l.radius * 2)} m` : "starting soon");
  }
}

// ------------------------------------------------------------------ soldiers
function cardTemplate() {
  return `
    <div class="sc-row"><span class="sc-name" data-f="name"></span><span data-f="badge"></span></div>
    <div class="sc-row" style="margin-top:3px"><span class="chip" data-f="state"></span><span class="chip" data-f="link"></span><span class="chip" data-f="rssi"></span></div>
    <div class="sc-timer"><span class="mono" data-f="timer"></span><span class="muted small" data-f="timer-sub"></span></div>
    <div class="sc-read" data-f="read"></div>
    <div class="sc-ml" data-f="ml"></div>
    <div class="sc-action"><span class="muted" data-f="action"></span><button class="btn small" data-f="evac">Evacuate</button></div>`;
}

function renderSoldiers(s) {
  const list = $("soldiers-list");
  const ids = new Set(s.soldiers.map((x) => x.id));
  for (const [id, el] of S.cards) if (!ids.has(id)) { el.remove(); S.cards.delete(id); }
  const sorted = [...s.soldiers].sort((a, b) =>
    (b.threat - a.threat) || ((a.minutes_remaining ?? 1e9) - (b.minutes_remaining ?? 1e9)) || (a.id - b.id));
  sorted.forEach((so, idx) => {
    let el = S.cards.get(so.id);
    if (!el) {
      el = document.createElement("div"); el.className = "sc"; el.innerHTML = cardTemplate(); el.dataset.id = so.id;
      el.addEventListener("click", (e) => { if (!e.target.closest("button")) select(so.id); });
      el.querySelector('[data-f="evac"]').addEventListener("click", () => api("/api/evacuate", { node_id: so.id }));
      S.cards.set(so.id, el);
    }
    if (list.children[idx] !== el) list.insertBefore(el, list.children[idx] || null);
    const f = (k) => el.querySelector(`[data-f="${k}"]`);
    el.className = `sc t${so.threat}${so.id === S.selected ? " selected" : ""}`;
    setText(f("name"), so.callsign);
    setHTML(f("badge"), badge(so.threat));
    const st = f("state"); setText(st, so.state);
    st.className = "chip" + (so.state === "DOWN" ? " bad" : so.state === "EXTRACTED" ? " good" : so.state === "EVACUATING" ? " warn" : "");
    const ln = f("link");
    setText(ln, so.link === "ONLINE" ? "ONLINE" : so.link === "WAITING" ? "WAITING" : `${so.link} ${Math.round(so.last_seen_s)} s`);
    ln.className = "chip" + (so.link === "OFFLINE" ? " bad" : so.link === "STALE" ? " warn" : "");
    setText(f("rssi"), so.rssi === null ? "RSSI –" : `RSSI ${Math.round(so.rssi)} dBm`);
    setText(f("timer"), so.minutes_remaining === null ? "No limit" : fmtTimer(so.minutes_remaining));
    setText(f("timer-sub"), so.minutes_remaining === null ? "survival timer" : `to incapacitation · ${(so.limiting || "").toUpperCase()}`);
    const r = so.readings || {};
    const v = (x, d = 0) => (x === undefined ? "–" : Number(x).toFixed(d));
    setHTML(f("read"), `
      <span>CO <b>${v(r.co)}</b></span><span>LEL <b>${v(r.lel, 1)}%</b></span>
      <span>NH₃ <b>${v(r.nh3)}</b></span><span>O₂ <b>${v(r.o2, 1)}%</b></span>
      <span>COHb <b>${v(so.cohb, 1)}%</b></span><span>HR <b>${v(r.hr)}</b></span>
      <span>SpO₂ <b>${v(r.spo2)}%</b></span><span>Bat <b>${v(so.battery)}%</b></span>`);
    setText(f("ml"), so.threat_ml !== null && so.threat_ml > so.threat_rule
      ? `ML early warning: ${LEVELS[so.threat_ml]} likely within 60 s` : "");
    setText(f("action"), so.action);
    const evac = f("evac");
    evac.disabled = so.evac_ordered || so.state === "DOWN" || so.state === "EXTRACTED";
    setText(evac, so.evac_ordered ? "Evac ordered" : "Evacuate");
  });
}

function select(id) {
  S.selected = id; S.history = []; S.historyFor = null; S.hoverT = null; S.lastHistoryFetch = 0;
  render();
}

// ------------------------------------------------------------------ alerts
function renderAlerts(s) {
  const sig = s.alerts.map((a) => a.id + (a.acked ? "a" : "")).join(",");
  if (sig === S.alertSig) return;
  S.alertSig = sig;
  $("alerts").innerHTML = s.alerts.length ? s.alerts.map((a) => `
    <li class="${a.severity}${a.acked ? " acked" : ""}">
      <span class="mono muted">${fmtClock(a.t).slice(2)}</span>
      <span><span class="sev">${a.severity.toUpperCase()}</span>${esc(a.message)}</span>
      ${a.severity !== "info" && !a.acked ? `<button class="btn small" data-ack="${a.id}">Ack</button>` : "<span></span>"}
    </li>`).join("") : `<li class="info"><span></span><span class="muted">No alerts yet.</span><span></span></li>`;
}

// ------------------------------------------------------------------ settings / radio
function renderSettings(s) {
  $("set-autonomous").checked = s.settings.autonomous;
  $("set-auto-evac").checked = s.settings.auto_evacuate;
  $("set-ml").checked = s.settings.ml_enabled;
  $("set-ml").disabled = !s.model;
  const m = s.model;
  setText($("model-info"), m
    ? `Random Forest, ${m.trees} trees, trained on ${m.training_data}. On held-out runs it flags ${Math.round(m.metrics.early_catch_rate * 100)}% of upcoming danger before the readings show it, with ${(m.metrics.false_alarm_rate * 100).toFixed(1)}% false alarms.`
    : "No trained model loaded (rules only). Run: python -m toxiguard.model");
}

function renderRadio(s) {
  const r = s.radio, gw = s.gateway_stats;
  const util = (r.utilization * 100).toFixed(1);
  const rows = [
    ["Link", `LoRa ${r.freq_mhz} MHz · SF${r.sf} · ${r.bw_khz} kHz`],
    ["Uplink / downlink", `${r.uplink_bytes} B (${r.uplink_airtime_ms} ms) / ${r.downlink_bytes} B (${r.downlink_airtime_ms} ms)`],
    ["TDMA slot · cycle", `${r.slot_ms} ms · ${r.cycle_s} s`],
    ["Capacity per gateway", `${r.capacity_nodes} soldiers per ${r.cycle_s} s cycle`],
    ["70 soldiers need", `≥ ${r.cycle_needed_for_70_s} s reporting cycle`],
    ["Channel busy (60 s)", `${util}%`],
    ["sep"],
    ["Packets sent (up + down)", r.tx], ["Delivered", r.delivered], ["Lost (range / noise)", r.lost],
    ["sep"],
    ["Accepted by gateway", gw.accepted], ["Rejected: CRC error", gw.crc_errors],
    ["Rejected: bad signature", gw.auth_failures], ["Rejected: replay", gw.replays],
  ];
  setHTML($("radio"), rows.map((x) => x[0] === "sep" ? `<div class="sep"></div>` : `<dt>${x[0]}</dt><dd>${x[1]}</dd>`).join(""));
}

// ------------------------------------------------------------------ detail
async function maybeFetchHistory() {
  const id = S.selected; if (id === null) return;
  const now = performance.now();
  if (S.historyFor === id && now - S.lastHistoryFetch < 1000) return;
  S.lastHistoryFetch = now;
  try {
    const r = await fetch(`/api/soldiers/${id}/history`);
    if (!r.ok) return;
    const data = await r.json();
    if (S.selected !== id) return;
    S.history = data.history; S.historyFor = id;
    renderCharts();
  } catch { /* server restarting */ }
}

function renderDetail(s) {
  const so = s.soldiers.find((x) => x.id === S.selected);
  if (!so) return;
  setHTML($("detail-title"), `${esc(so.callsign)} ${badge(so.threat)}`);
  const radioOn = so.truth ? so.truth.radio_enabled : true;
  setHTML($("detail-actions"), `
    <button class="btn small" data-act="evac" ${so.evac_ordered || so.state === "DOWN" || so.state === "EXTRACTED" ? "disabled" : ""}>Evacuate</button>
    <button class="btn small" data-act="clear">All clear</button>
    <button class="btn small" data-act="radio" data-on="${radioOn}">${radioOn ? "Cut radio (test lost contact)" : "Restore radio"}</button>`);

  // wearable display = the node's own state (what its screen shows)
  const t = so.truth || {}; const d = t.display || {};
  const level = d.threat ?? 0;
  const ago = d.t === null || d.t === undefined ? null : s.t - d.t;
  const lines = [];
  if (t.mode === "down") lines.push("MAN DOWN · BEACON ACTIVE");
  else if (t.mode === "extracted") lines.push("AT RALLY POINT · SAFE AIR");
  else if (t.mode === "evacuate") lines.push(`EVACUATE → EXIT ${(t.exit_id ?? d.exit ?? 0) + 1}`);
  if (t.local_alarm) lines.push(`LOCAL ALARM: ${t.alarm_reason}`);
  lines.push(ago === null ? "NO GATEWAY MESSAGE YET" : ago > 15 ? `NO GATEWAY LINK (${Math.round(ago)} s)` : `gateway msg ${Math.round(ago)} s ago`);
  const wear = $("wearable");
  wear.classList.toggle("alarm", level >= 3 || !!t.local_alarm);
  setHTML(wear, `
    <div class="w-line">${esc(so.callsign)} · BAT ${so.battery}%</div>
    <div class="w-level">${LEVELS[level]}</div>
    <div class="w-timer">${d.seconds_left === null || d.seconds_left === undefined ? "NO LIMIT" : fmtTimer(d.seconds_left / 60)}</div>
    ${lines.map((l) => `<div class="w-line">${esc(l)}</div>`).join("")}`);

  // ML outlook
  const probs = so.ml_probs;
  setHTML($("ml-bars"), probs ? probs.map((p, i) => `
    <div class="ml-row"><span>${LEVELS[i]}</span><span class="ml-track"><span class="ml-fill" style="display:block;width:${(p * 100).toFixed(1)}%"></span></span><span class="mono">${Math.round(p * 100)}%</span></div>`).join("")
    : `<div class="muted small">ML disabled or no reading yet.</div>`);

  maybeFetchHistory();
  if (S.historyFor === so.id) renderCharts();
}

const CHARTS = [
  { key: "co", title: "Carbon monoxide", unit: "ppm", limit: 200, limitLabel: "alarm 200", dec: 0 },
  { key: "lel", title: "Methane", unit: "% LEL", limit: 20, limitLabel: "alarm 20%", dec: 1 },
  { key: "nh3", title: "Ammonia", unit: "ppm", limit: 50, limitLabel: "alarm 50", dec: 0 },
  { key: "o2", title: "Oxygen", unit: "%", limit: 19.5, limitLabel: "low 19.5%", dec: 1, floor: 17, ceil: 21.5 },
  { key: "cohb", title: "COHb (estimated)", unit: "%", limit: 30, limitLabel: "incapacitation 30%", dec: 1 },
  { key: "minutes", title: "Survival timer", unit: "min", limit: 15, limitLabel: "HIGH < 15 min", dec: 1, cap: 60 },
];

function niceMax(v) {
  const p = Math.pow(10, Math.floor(Math.log10(v))); const m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
}

function renderCharts() {
  const box = $("charts"); const h = S.history || [];
  if (!box.children.length) {
    box.innerHTML = CHARTS.map((c) => `<div class="chart" data-k="${c.key}"><h3><span>${c.title} <span class="muted">(${c.unit})</span></span><span class="val"></span></h3><svg></svg></div>`).join("");
    for (const svg of box.querySelectorAll("svg")) {
      svg.addEventListener("mousemove", (e) => {
        const r = svg.getBoundingClientRect(); const hh = S.history; if (!hh.length) return;
        const t0 = hh[0].t, t1 = hh[hh.length - 1].t; const L = 34, R = 8;
        const f = Math.min(1, Math.max(0, (e.clientX - r.left - L) / (r.width - L - R)));
        S.hoverT = t0 + f * (t1 - t0); renderCharts();
      });
      svg.addEventListener("mouseleave", () => { S.hoverT = null; renderCharts(); });
    }
  }
  const t0 = h.length ? h[0].t : 0, t1 = h.length ? h[h.length - 1].t : 1;
  let hi = h.length - 1;
  if (S.hoverT !== null && h.length) {
    hi = 0; for (let i = 0; i < h.length; i++) if (Math.abs(h[i].t - S.hoverT) < Math.abs(h[hi].t - S.hoverT)) hi = i;
  }
  for (const c of CHARTS) {
    const el = box.querySelector(`[data-k="${c.key}"]`); const svg = el.querySelector("svg");
    const W = svg.clientWidth || 260, H = 96, L = 34, R = 8, T = 6, B = 16;
    const vals = h.map((p) => (p[c.key] === null || p[c.key] === undefined ? null : c.cap ? Math.min(p[c.key], c.cap) : p[c.key]));
    const finite = vals.filter((v) => v !== null);
    let lo = c.floor !== undefined ? Math.min(c.floor, ...finite) : 0;
    let top = c.ceil !== undefined ? c.ceil : niceMax(Math.max(c.limit * 1.25, ...(finite.length ? finite : [0])) || 1);
    if (c.cap) top = c.cap;
    const X = (t) => L + ((t - t0) / Math.max(t1 - t0, 1)) * (W - L - R);
    const Y = (v) => T + (1 - (v - lo) / (top - lo || 1)) * (H - T - B);
    let path = "", pen = false;
    vals.forEach((v, i) => {
      if (v === null) { pen = false; return; }
      path += `${pen ? "L" : "M"}${X(h[i].t).toFixed(1)},${Y(v).toFixed(1)}`; pen = true;
    });
    const ticks = [lo, (lo + top) / 2, top];
    const fmtTick = (v) => (Math.abs(v) >= 100 ? v.toFixed(0) : Number(v.toFixed(1)).toString());
    let html = `<g class="axis">${ticks.map((v) => `<line class="gridline" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 4}" y="${Y(v) + 3}" text-anchor="end">${fmtTick(v)}</text>`).join("")}`;
    if (h.length) html += `<text x="${L}" y="${H - 3}">${fmtClock(t0)}</text><text x="${W - R}" y="${H - 3}" text-anchor="end">${fmtClock(t1)}</text>`;
    html += `</g>`;
    if (c.limit >= lo && c.limit <= top) {
      html += `<line class="limit" x1="${L}" x2="${W - R}" y1="${Y(c.limit)}" y2="${Y(c.limit)}"/><text class="limit-label" x="${W - R}" y="${Y(c.limit) - 3}" text-anchor="end">${c.limitLabel}</text>`;
    }
    html += `<path class="line" d="${path}"/>`;
    const cur = vals[hi];
    if (h.length && S.hoverT !== null) html += `<line class="xhair" x1="${X(h[hi].t)}" x2="${X(h[hi].t)}" y1="${T}" y2="${H - B}"/>`;
    if (h.length && cur !== null && cur !== undefined) html += `<circle class="dot" r="4" cx="${X(h[hi].t)}" cy="${Y(cur)}"/>`;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    if (svg._h !== html) { svg.innerHTML = html; svg._h = html; }
    const raw = h.length ? h[hi][c.key] : null;
    const valTxt = raw === null || raw === undefined ? (c.key === "minutes" && h.length ? "no limit" : "–")
      : `${Number(raw).toFixed(c.dec)}${c.cap && raw > c.cap ? "" : ""} ${c.unit}`;
    setText(el.querySelector(".val"), `${S.hoverT !== null && h.length ? fmtClock(h[hi].t) + " · " : ""}${valTxt}`);
  }
  if (S.showTable) renderTable();
}

function renderTable() {
  const rows = (S.history || []).slice(-30).reverse();
  setHTML($("history-table"), `<table><thead><tr><th>Time</th><th>CO ppm</th><th>LEL %</th><th>NH₃ ppm</th><th>O₂ %</th><th>HR</th><th>SpO₂</th><th>COHb %</th><th>Timer</th><th>Threat</th></tr></thead><tbody>${
    rows.map((r) => `<tr><td>${fmtClock(r.t)}</td><td>${r.co.toFixed(0)}</td><td>${r.lel.toFixed(1)}</td><td>${r.nh3.toFixed(0)}</td><td>${r.o2.toFixed(2)}</td><td>${r.hr.toFixed(0)}</td><td>${r.spo2.toFixed(0)}</td><td>${r.cohb.toFixed(1)}</td><td>${r.minutes === null ? "no limit" : fmtTimer(r.minutes)}</td><td>${LEVELS[r.threat]}</td></tr>`).join("")
  }</tbody></table>`);
}

// ------------------------------------------------------------------ events
function bind() {
  $("restart").addEventListener("click", async () => {
    const n = Math.max(1, Math.min(70, Number($("soldiers").value) || 8));
    await api("/api/scenario", { name: $("scenario").value, soldiers: n });
    delete $("scenario").dataset.dirty; S.selected = null; S.heat = null;
  });
  $("scenario").addEventListener("change", () => ($("scenario").dataset.dirty = "1"));
  $("speed").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) api("/api/speed", { speed: Number(b.dataset.speed) }); });
  $("pause").addEventListener("click", () => api("/api/pause", { paused: !S.snap.paused }));
  $("evac-all").addEventListener("click", () => api("/api/evacuate", { node_id: null }));
  $("clear-all").addEventListener("click", () => api("/api/all_clear", { node_id: null }));
  $("ack-all").addEventListener("click", () => api("/api/alerts/ack_all"));
  $("spoof").addEventListener("click", async () => { if (await api("/api/spoof")) toast("Sent a packet signed with the wrong key: the gateway should reject it."); });
  $("alerts").addEventListener("click", (e) => { const b = e.target.closest("[data-ack]"); if (b) api(`/api/alerts/${b.dataset.ack}/ack`); });
  $("leaks").addEventListener("click", (e) => { const b = e.target.closest("[data-stop]"); if (b) api(`/api/leak/${b.dataset.stop}/stop`); });
  $("detail-actions").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b || S.selected === null) return;
    if (b.dataset.act === "evac") api("/api/evacuate", { node_id: S.selected });
    if (b.dataset.act === "clear") api("/api/all_clear", { node_id: S.selected });
    if (b.dataset.act === "radio") api(`/api/soldiers/${S.selected}/radio`, { enabled: b.dataset.on !== "true" });
  });
  $("place").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    S.placeGas = b.dataset.gas;
    for (const x of $("place").querySelectorAll("button")) x.classList.toggle("on", x === b);
  });
  $("place").querySelector("button").classList.add("on");
  $("show-truth").addEventListener("change", (e) => { S.showTruth = e.target.checked; drawMap(); });
  const setting = (id, key) => $(id).addEventListener("change", (e) => api("/api/settings", { [key]: e.target.checked }));
  setting("set-autonomous", "autonomous"); setting("set-auto-evac", "auto_evacuate"); setting("set-ml", "ml_enabled");
  $("toggle-table").addEventListener("click", () => {
    S.showTable = !S.showTable; $("history-table").hidden = !S.showTable;
    setText($("toggle-table"), S.showTable ? "Hide table" : "Show as table");
    if (S.showTable) renderTable();
  });

  const canvas = $("map"), tip = $("tooltip");
  canvas.addEventListener("click", (e) => {
    const r = canvas.getBoundingClientRect(); const px = e.clientX - r.left, py = e.clientY - r.top;
    if (S.placeGas) {
      const g = mapGeom(); const [x, y] = g.world(px, py);
      if (x < 0 || y < 0 || x > S.snap.area.w || y > S.snap.area.h) { toast("Place leaks inside the operating area."); return; }
      api("/api/leak", { gas: S.placeGas, x: Math.round(x), y: Math.round(y) });
      return;
    }
    const m = nearestMarker(px, py); if (m) select(m.id);
  });
  canvas.addEventListener("mousemove", (e) => {
    const r = canvas.getBoundingClientRect(); const px = e.clientX - r.left, py = e.clientY - r.top;
    const m = nearestMarker(px, py);
    if (!m) { tip.hidden = true; return; }
    const so = S.snap.soldiers.find((x) => x.id === m.id); const rd = so.readings || {};
    tip.innerHTML = `<div class="t-title">${esc(so.callsign)} ${badge(so.threat)}</div>
      <table>
        <tr><td>Survival timer</td><td>${so.minutes_remaining === null ? "no limit" : fmtTimer(so.minutes_remaining)}</td></tr>
        <tr><td>CO</td><td>${(rd.co ?? 0).toFixed(0)} ppm</td></tr><tr><td>Methane</td><td>${(rd.lel ?? 0).toFixed(1)} % LEL</td></tr>
        <tr><td>NH₃</td><td>${(rd.nh3 ?? 0).toFixed(0)} ppm</td></tr><tr><td>O₂</td><td>${(rd.o2 ?? 0).toFixed(1)} %</td></tr>
        <tr><td>Heart rate / SpO₂</td><td>${(rd.hr ?? 0).toFixed(0)} / ${(rd.spo2 ?? 0).toFixed(0)}%</td></tr>
        <tr><td>State · link</td><td>${so.state} · ${so.link}</td></tr>
      </table><div class="muted" style="margin-top:4px">Click to select</div>`;
    tip.hidden = false;
    const wrap = canvas.getBoundingClientRect(); const tw = tip.offsetWidth;
    tip.style.left = `${Math.min(px + 14, wrap.width - tw - 4)}px`; tip.style.top = `${py + 14}px`;
  });
  canvas.addEventListener("mouseleave", () => (tip.hidden = true));
  window.addEventListener("resize", () => { if (S.snap) { drawMap(); renderCharts(); } });
  window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => render());
}

function nearestMarker(px, py) {
  let best = null, bd = 14 * 14;
  for (const m of S.markers) { const d = (m.x - px) ** 2 + (m.y - py) ** 2; if (d < bd) { bd = d; best = m; } }
  return best;
}

bind();
connect();
