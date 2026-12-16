/* Shared helpers and components for all views. No build step. */
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const money = (x, d = 2) => x == null ? "n/a" : (x < 0 ? "-" : "") + "$" + Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (x, d = 2) => x == null ? "n/a" : (x >= 0 ? "+" : "") + (x * 100).toFixed(d) + "%";
const cls = x => x == null ? "mut" : x > 0 ? "pos" : x < 0 ? "neg" : "mut";
const arrow = x => x == null ? "" : x > 0 ? "▲" : x < 0 ? "▼" : "■";
const ts = s => s ? new Date(s).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "numeric", minute: "2-digit", hour12: true }) + " IST" : "";
const ago = s => { const m = (Date.now() - Date.parse(s)) / 60000; return m < 1 ? "just now" : m < 90 ? Math.round(m) + " min ago" : m < 2880 ? Math.round(m / 60) + " h ago" : "a while ago"; };
const ret = d => d.equity / d.start_equity - 1;
const spyRet = d => (d.spy_now && d.spy_start) ? d.spy_now / d.spy_start - 1 : null;
const COLORS = ["var(--s1)", "var(--s2)", "#00b894", "#f2a600", "#6a4ce2", "#ee7fac"];

/* theme */
(function () { const t = localStorage.getItem("theme") || (matchMedia("(prefers-color-scheme:dark)").matches ? "dark" : "light"); document.documentElement.dataset.theme = t; })();
function toggleTheme() { const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; document.documentElement.dataset.theme = t; localStorage.setItem("theme", t); document.dispatchEvent(new Event("themechange")); $("#themebtn").textContent = t === "dark" ? "☀" : "☾"; }

async function load() {
  const base = window.DATA_URL || "";
  for (const u of [base + "?t=" + Date.now()]) { try { const r = await fetch(u, { cache: "no-store" }); if (r.ok) return await r.json(); } catch (e) { } }
  window.__offline = true; setTimeout(() => location.reload(), 30000); return null;
}

const LOGO = `<svg viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#257de0"/><path d="M16 6v14m-6-3c0 5 6 9 6 9s6-4 6-9" stroke="#fff" stroke-width="2.4" fill="none" stroke-linecap="round"/><circle cx="16" cy="7.5" r="2" fill="#fff"/></svg>`;
function shell(active, tabs, d) {
  const fam = (d && d.representative_family) || "F07";
  document.body.insertAdjacentHTML("afterbegin", `<header class="bar"><div class="bar-in">
    <a class="logo" href="/">${LOGO}<span>Anchorline<small>NEWS-DRIVEN PILOT · PAPER</small></span></a>
    <div class="live" id="live"><span class="dot off"></span><span>connecting…</span></div>
    <nav class="views"><a href="/karthik" class="${active === "karthik" ? "on" : ""}">Karthik</a><a href="/family/${fam}" class="${active === "family" ? "on" : ""}">Family</a><a href="/owner" class="${active === "owner" ? "on" : ""}">Mr Anand</a></nav>
    <button class="theme" id="themebtn" onclick="toggleTheme()" aria-label="Toggle dark mode">${document.documentElement.dataset.theme === "dark" ? "☀" : "☾"}</button></div>
    ${tabs ? `<nav class="tabs" id="tabs">${tabs.map(([k, n]) => `<a href="#${k}" data-k="${k}">${n}</a>`).join("")}</nav>` : ""}</header>
    <main id="app"><div class="card empty">Loading live data…</div></main>
    <footer>Learning exercise using a paper account. Not investment advice.<br><span id="fresh"></span></footer>`);
  if (window.__offline) $("#app").innerHTML = `<div class="card empty"><b>📡</b>The data feed is unreachable right now. Retrying in 30 seconds…</div>`;
}
function heartbeat(d) {
  const m = (Date.now() - Date.parse(d.generated_at)) / 60000;
  const st = m < 12 ? ["", "Engine live"] : m < 40 ? ["stale", "Updating…"] : ["off", "No recent update"];
  $("#live").innerHTML = `<span class="dot ${st[0]}"></span><span>${st[1]} · ${ago(d.generated_at)}</span>`;
  $("#fresh").textContent = "Data from the database, reconciled with Alpaca. Updated " + ts(d.generated_at) + ".";
}
function tabs(defaultTab) {
  const go = () => { const k = (location.hash || "#" + defaultTab).slice(1); const ok = $(`.sec[data-k="${k}"]`) ? k : defaultTab; $$(".sec").forEach(s => s.classList.toggle("on", s.dataset.k === ok)); $$("#tabs a").forEach(a => a.classList.toggle("on", a.dataset.k === ok)); scrollTo({ top: 0 }); document.dispatchEvent(new Event("tabshown")); };
  addEventListener("hashchange", go); go();
}

/* interactive line/area chart with crosshair tooltip. series: [{name,color,pts:[[t,v]]}] */
function lineChart(el, series, o = {}) {
  const fmt = o.fmt || (v => v.toFixed(0)), H = o.h || 230, W = 720, L = 46, R = 12, T = 12, B = 26;
  const all = series.flatMap(s => s.pts);
  if (all.length < 2) { el.innerHTML = `<div class="empty">Chart appears once there are a few data points.</div>`; return; }
  const xs = all.map(p => p[0]), ys = all.map(p => p[1]);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const padY = (y1 - y0) * .15 || y1 * .001; y0 -= padY; y1 += padY;
  const X = x => L + (x - x0) / ((x1 - x0) || 1) * (W - L - R), Y = y => T + (1 - (y - y0) / (y1 - y0)) * (H - T - B);
  const grid = [0, 1, 2, 3].map(i => { const v = y0 + (y1 - y0) * i / 3; return `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${fmt(v)}</text>`; }).join("");
  const xt = [0, .5, 1].map(f => { const t = x0 + (x1 - x0) * f; return `<text x="${X(t)}" y="${H - 6}" text-anchor="${f == 0 ? "start" : f == 1 ? "end" : "middle"}">${new Date(t).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true })}</text>`; }).join("");
  const lines = series.map((s, i) => { const pts = s.pts.map(p => X(p[0]).toFixed(1) + "," + Y(p[1]).toFixed(1)).join(" ");
    const area = i === 0 ? `<polygon points="${X(s.pts[0][0])},${H - B} ${pts} ${X(s.pts.at(-1)[0])},${H - B}" fill="${s.color}" opacity=".10"/>` : "";
    return area + `<polyline fill="none" stroke="${s.color}" stroke-width="2.2" stroke-linejoin="round" points="${pts}"/>`; }).join("");
  const leg = series.length > 1 ? `<div class="legend">${series.map(s => `<span><b style="background:${s.color}"></b>${esc(s.name)}</span>`).join("")}</div>` : "";
  el.innerHTML = `<div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.label || "chart")}"><g class="grid">${grid}</g>${xt}${lines}<line id="cx" y1="${T}" y2="${H - B}" stroke="var(--mut)" stroke-dasharray="3 3" opacity="0"/>${series.map((s, i) => `<circle class="pt" r="5" fill="${s.color}" stroke="var(--surface)" stroke-width="2" opacity="0"/>`).join("")}<rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent" class="hit"/></svg><div class="tip"></div></div>${leg}`;
  const svg = $("svg", el), tip = $(".tip", el), cx = $("#cx", el), pts = $$(".pt", el);
  const move = e => { const r = svg.getBoundingClientRect(), px = ((e.touches ? e.touches[0].clientX : e.clientX) - r.left) / r.width * W, t = x0 + (px - L) / (W - L - R) * (x1 - x0);
    const near = series.map(s => s.pts.reduce((a, b) => Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a));
    cx.setAttribute("x1", X(near[0][0])); cx.setAttribute("x2", X(near[0][0])); cx.setAttribute("opacity", 1);
    near.forEach((p, i) => { pts[i].setAttribute("cx", X(p[0])); pts[i].setAttribute("cy", Y(p[1])); pts[i].setAttribute("opacity", 1); });
    tip.innerHTML = `<b>${ts(new Date(near[0][0]).toISOString())}</b><br>` + near.map((p, i) => `<span style="color:${series[i].color}">●</span> ${esc(series[i].name)}: ${fmt(p[1], true)}`).join("<br>");
    tip.style.left = Math.max(70, Math.min(r.width - 70, X(near[0][0]) / W * r.width)) + "px"; tip.style.top = Y(near[0][1]) / H * r.height + "px"; tip.style.opacity = 1; };
  const out = () => { tip.style.opacity = 0; cx.setAttribute("opacity", 0); pts.forEach(p => p.setAttribute("opacity", 0)); };
  const hit = $(".hit", el); hit.addEventListener("mousemove", move); hit.addEventListener("touchmove", move, { passive: true }); hit.addEventListener("mouseleave", out); hit.addEventListener("touchend", out);
}
function curves(d) {
  const c = d.curve || [], e0 = c[0]?.equity || d.start_equity, s0 = c.find(p => p.spy)?.spy;
  return [{ name: "Portfolio", color: "var(--s1)", pts: c.map(p => [Date.parse(p.ts), p.equity]) },
          { name: "SPY, same start (rebased)", color: "var(--s2)", pts: s0 ? c.filter(p => p.spy).map(p => [Date.parse(p.ts), e0 * p.spy / s0]) : [] }].filter(s => s.pts.length > 1);
}
const eqFmt = (v, full) => full ? money(v) : "$" + Math.round(v).toLocaleString();

/* allocation bar: positions + cash */
function allocBar(d) {
  const eq = d.equity, pos = d.positions, used = pos.reduce((a, p) => a + p.value, 0), cash = Math.max(0, eq - used);
  const parts = pos.map((p, i) => ({ n: p.symbol, v: p.value, c: COLORS[i % COLORS.length] })).concat([{ n: "Cash", v: cash, c: "var(--line)" }]);
  return `<div class="alloc">${parts.map(p => `<i title="${esc(p.n)} ${money(p.v)}" style="width:${p.v / eq * 100}%;background:${p.c}"></i>`).join("")}</div>
  <div class="legend">${parts.map(p => `<span><b style="background:${p.c}"></b>${esc(p.n)} ${(p.v / eq * 100).toFixed(1)}%</span>`).join("")}</div>`;
}
/* stop → entry → target gauge with current price */
function gauge(t, price) {
  if (!t.stop_price || !t.target_price) return "";
  const lo = t.stop_price, hi = t.target_price, f = v => Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100));
  const now = price || t.exit_price || t.entry_price;
  return `<div class="gauge"><div class="m" style="left:0"><span>stop</span><em>${money(lo)}</em></div><div class="m" style="left:${f(t.entry_price || lo)}%"><span>entry</span><em>${t.entry_price ? money(t.entry_price) : ""}</em></div><div class="m" style="left:100%"><span>target</span><em>${money(hi)}</em></div>${now ? `<div class="now" style="left:${f(now)}%" title="${money(now)}"></div>` : ""}</div>`;
}
function ring(value, max, label, sub) {
  const r = 40, c = 2 * Math.PI * r, f = Math.max(0, Math.min(1, value / max));
  return `<div style="display:flex;align-items:center;gap:14px"><svg class="ring" viewBox="0 0 100 100"><circle cx="50" cy="50" r="${r}" fill="none" stroke="var(--surface-2)" stroke-width="10"/><circle cx="50" cy="50" r="${r}" fill="none" stroke="var(--accent)" stroke-width="10" stroke-linecap="round" stroke-dasharray="${c * f} ${c}" transform="rotate(-90 50 50)"/><text x="50" y="56" text-anchor="middle" font-size="22" font-weight="700" fill="var(--ink)">${label}</text></svg><div>${sub}</div></div>`;
}
const priceOf = (d, sym) => { const p = d.positions.find(x => x.symbol === sym); return p ? p.value / p.qty : null; };
const statusChip = s => ({ open: `<span class="chip blue">● open</span>`, closed: `<span class="chip good">✓ closed</span>`, failed: `<span class="chip bad">✕ not filled</span>`, pending_entry: `<span class="chip warn">… pending</span>` }[s] || `<span class="chip">${esc(s)}</span>`);
const exitText = r => r ? String(r).replace(/order_rejected.*/, "order rejected by broker (no money moved)").replace(/_/g, " ") : "";
