const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const money = x => x == null ? "n/a" : (x < 0 ? "-" : "") + "$" + Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = (x, d = 2) => x == null ? "n/a" : (x >= 0 ? "+" : "") + (x * 100).toFixed(d) + "%";
const cls = x => x == null ? "" : x >= 0 ? "pos" : "neg";
const ts = s => s ? new Date(s).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }) + " IST" : "";
async function load() {
  const urls = [window.DATA_URL + "?t=" + Date.now(), "/dashboard.json"];
  for (const u of urls) { try { const r = await fetch(u, { cache: "no-store" }); if (r.ok) return await r.json(); } catch (e) {} }
  document.body.insertAdjacentHTML("afterbegin", "<p class='card neg'>Data feed unavailable right now; retrying…</p>");
  return null;
}
function lineChart(series, opts = {}) { // series: [{name,color,pts:[[x,y]]}]
  const W = 700, H = 220, P = 34, all = series.flatMap(s => s.pts);
  if (all.length < 2) return "<p class='mut'>Not enough data yet.</p>";
  const xs = all.map(p => p[0]), ys = all.map(p => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys), yr = (y1 - y0) || 1;
  const X = x => P + (x - x0) / ((x1 - x0) || 1) * (W - P - 8), Y = y => H - P - (y - y0) / yr * (H - 2 * P);
  const paths = series.map(s => `<polyline fill="none" stroke="${s.color}" stroke-width="2" points="${s.pts.map(p => X(p[0]).toFixed(1) + "," + Y(p[1]).toFixed(1)).join(" ")}"/>`).join("");
  const leg = series.map((s, i) => `<text x="${P + i * 150}" y="14" font-size="12" fill="${s.color}">● ${esc(s.name)}</text>`).join("");
  const fmt = opts.fmt || (v => v.toFixed(0));
  return `<svg viewBox="0 0 ${W} ${H}">${leg}<line x1="${P}" y1="${H - P}" x2="${W - 8}" y2="${H - P}" stroke="#ccc"/><text x="2" y="${Y(y1) + 4}" font-size="11" fill="#667">${fmt(y1)}</text><text x="2" y="${Y(y0)}" font-size="11" fill="#667">${fmt(y0)}</text>${paths}</svg>`;
}
function shell(title, sub) {
  document.title = title + " | Anchorline Pilot";
  document.body.insertAdjacentHTML("afterbegin", `<header><h1>${esc(title)}</h1><small>${esc(sub || "")}</small><nav><a href="/karthik">Karthik</a><a href="/family/F07">Family</a><a href="/owner">Owner</a></nav></header>`);
  document.body.insertAdjacentHTML("beforeend", `<footer id="foot">Learning exercise using a paper account. Not investment advice.</footer>`);
}
const ret = d => d.equity / d.start_equity - 1;
const spyRet = d => (d.spy_now && d.spy_start) ? d.spy_now / d.spy_start - 1 : null;
const curves = d => {
  const c = d.curve || [], e0 = c[0]?.equity || d.start_equity, s0 = c[0]?.spy;
  return [{ name: "Portfolio", color: "#1f4e8c", pts: c.map(p => [Date.parse(p.ts), p.equity]) },
          { name: "SPY (rebased)", color: "#b7791f", pts: s0 ? c.filter(p => p.spy).map(p => [Date.parse(p.ts), e0 * p.spy / s0]) : [] }];
};
function fresh(d) { const m = (Date.now() - Date.parse(d.generated_at)) / 60000; $("#foot").insertAdjacentHTML("afterbegin", `Data updated ${ts(d.generated_at)} (${m < 90 ? Math.round(m) + " min ago" : "stale"}). `); }
