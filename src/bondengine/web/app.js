// Bond Pricing Engine dashboard. Vanilla JS + SVG, no third-party code (works offline,
// nothing to pin). All text from data goes through textContent, never innerHTML.
"use strict";

// ---------------------------------------------------------------- utilities
const $ = (id) => document.getElementById(id);
const SVGNS = "http://www.w3.org/2000/svg";

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined) n.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return n;
}
function s(tag, attrs = {}, text) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
}
const fmt = {
  n: (x, d = 2) => (x === null || x === undefined || !isFinite(x) ? "–" : Number(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d })),
  pct: (x, d = 4) => `${fmt.n(x, d)}%`,
  int: (x) => Number(x).toLocaleString("en-IN"),
  cr: (x) => `₹${fmt.n(x / 1e7, 0)} Cr`,
  sci: (x) => (x === 0 ? "0" : Math.abs(x).toExponential(1)),
  rate: (x) => (x >= 1e6 ? `${fmt.n(x / 1e6, 1)}M` : x >= 1e5 ? `${fmt.n(x / 1e3, 0)}k` : x >= 1e3 ? `${fmt.n(x / 1e3, 1)}k` : fmt.n(x, 0)),
};
async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}
function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

function tile(label, value, note) {
  return el("div", { class: "tile" }, el("div", { class: "label", text: label }), el("div", { class: "value", text: value }), note ? el("div", { class: "note", text: note }) : null);
}
function table(node, columns, rows, opts = {}) {
  clear(node);
  const head = el("tr");
  columns.forEach((c, i) => {
    const th = el("th", { class: [c.num ? "num" : "", opts.sortable ? "sortable" : ""].join(" ").trim() || null, scope: "col", text: c.label });
    if (opts.sortable) {
      if (opts.sort && opts.sort.i === i) th.setAttribute("aria-sort", opts.sort.dir > 0 ? "ascending" : "descending");
      th.addEventListener("click", () => opts.onSort(i));
    }
    head.append(th);
  });
  node.append(el("thead", {}, head));
  const body = el("tbody");
  rows.forEach((r) => {
    const tr = el("tr");
    columns.forEach((c) => {
      const v = c.render ? c.render(r) : r[c.key];
      const td = el("td", { class: [c.num ? "num" : "", c.cls || ""].join(" ").trim() || null });
      td.append(v instanceof Node ? v : document.createTextNode(v === undefined ? "" : String(v)));
      tr.append(td);
    });
    if (opts.onRow) { tr.addEventListener("click", () => opts.onRow(r)); tr.tabIndex = 0; tr.addEventListener("keydown", (e) => { if (e.key === "Enter") opts.onRow(r); }); }
    body.append(tr);
  });
  node.append(body);
  if (opts.foot) node.append(el("tfoot", {}, opts.foot));
}
function status(ok, text) { return el("span", { class: `status ${ok ? "good" : "critical"}`, text: text ?? (ok ? "Pass" : "Fail") }); }

// ---------------------------------------------------------------- tooltip
const tip = {
  show(evt, title, rows) {
    const t = $("tooltip");
    clear(t);
    t.append(el("div", { class: "tt-title", text: title }));
    for (const r of rows) {
      const key = r.key ? el("span", { class: `${r.keyShape || "key-line"} bg-${r.key}` }) : null;
      t.append(el("div", { class: "tt-row" }, el("span", {}, key, r.label), el("b", { text: r.value })));
    }
    t.hidden = false;
    const pad = 14, w = t.offsetWidth, h = t.offsetHeight;
    let x = evt.clientX + pad, y = evt.clientY + pad;
    if (x + w > window.innerWidth - 8) x = evt.clientX - w - pad;
    if (y + h > window.innerHeight - 8) y = evt.clientY - h - pad;
    t.style.left = `${x}px`;
    t.style.top = `${y}px`;
  },
  hide() { $("tooltip").hidden = true; },
};

// ---------------------------------------------------------------- charts
function niceTicks(lo, hi, count = 5) {
  if (!(hi > lo)) { hi = lo + 1; }
  const raw = (hi - lo) / count, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((st) => st >= raw * 0.75) || 10 * mag;
  const out = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) out.push(+v.toFixed(12));
  return out;
}
function extent(vals, padFrac = 0.06) {
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (lo === hi) { lo -= 1; hi += 1; }
  const p = (hi - lo) * padFrac;
  return [lo - p, hi + p];
}
const charts = new Map();
function mountChart(node, render) {
  charts.set(node, render);
  render();
}
const ro = new ResizeObserver((entries) => entries.forEach((e) => { const r = charts.get(e.target); if (r && e.target.offsetParent) r(); }));

// Generic x/y line chart with crosshair tooltip.
// spec: {series:[{cls, name, pts:[[x,y]], dots, step}], xFmt, yFmt, xTitle, yTitle, hRefs, vRefs, marker, tooltip(x)}
function lineChart(node, spec) {
  ro.observe(node);
  mountChart(node, () => {
    clear(node);
    const W = node.clientWidth, H = node.clientHeight;
    if (!W || !H) return;
    const m = { l: 64, r: 24, t: 14, b: 44 };
    const all = spec.series.flatMap((se) => se.pts);
    const xs = all.map((p) => p[0]).concat((spec.vRefs || []).map((r) => r.x));
    const ys = all.map((p) => p[1]).concat((spec.hRefs || []).map((r) => r.y));
    const [x0, x1] = spec.xDomain || extent(xs, 0.02);
    const [y0, y1] = spec.yDomain || extent(ys, 0.08);
    const X = (v) => m.l + ((v - x0) / (x1 - x0)) * (W - m.l - m.r);
    const Y = (v) => H - m.b - ((v - y0) / (y1 - y0)) * (H - m.t - m.b);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": spec.label || "chart" });
    const grid = s("g", { class: "grid" }), axis = s("g", { class: "axis" });
    const yTicks = niceTicks(y0, y1, Math.max(3, Math.floor((H - 60) / 48))).filter((t) => t >= y0 && t <= y1);
    const yDec = Math.min(4, Math.max(0, ...yTicks.map((t) => (String(t).split(".")[1] || "").length)));
    for (const t of yTicks) {
      grid.append(s("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }));
      axis.append(s("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" }, spec.yFmt(t, yDec)));
    }
    for (const t of niceTicks(x0, x1, Math.max(3, Math.floor((W - 100) / 90)))) {
      if (t < x0 || t > x1) continue;
      axis.append(s("text", { x: X(t), y: H - m.b + 18, "text-anchor": "middle" }, spec.xFmt(t)));
    }
    axis.append(s("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }));
    if (spec.xTitle) axis.append(s("text", { class: "axis-title", x: (m.l + W - m.r) / 2, y: H - 6, "text-anchor": "middle" }, spec.xTitle));
    if (spec.yTitle) axis.append(s("text", { class: "axis-title", transform: `translate(14 ${(m.t + H - m.b) / 2}) rotate(-90)`, "text-anchor": "middle" }, spec.yTitle));
    svg.append(grid, axis);
    for (const r of spec.hRefs || []) {
      svg.append(s("line", { class: "ref", x1: m.l, x2: W - m.r, y1: Y(r.y), y2: Y(r.y) }));
      svg.append(s("text", { class: "ref-label", x: m.l + 6, y: Y(r.y) - 6 }, r.label));
    }
    for (const r of spec.vRefs || []) {
      svg.append(s("line", { class: "ref", x1: X(r.x), x2: X(r.x), y1: m.t, y2: H - m.b }));
      svg.append(s("text", { class: "ref-label", x: X(r.x) + (r.anchor === "end" ? -6 : 6), y: m.t + 12, "text-anchor": r.anchor || "start" }, r.label));
    }
    for (const se of spec.series) {
      let d = "";
      se.pts.forEach((p, i) => {
        if (i === 0) d = `M${X(p[0])},${Y(p[1])}`;
        else if (se.step) d += `H${X(p[0])}V${Y(p[1])}`;
        else d += `L${X(p[0])},${Y(p[1])}`;
      });
      if (se.wash) {
        const base = Y(Math.max(y0, 0) > y0 ? Math.max(y0, 0) : y0);
        svg.append(s("path", { class: "wash", d: `${d}V${base}H${X(se.pts[0][0])}Z` }));
      }
      svg.append(s("path", { class: `line ${se.cls}`, d }));
      if (se.dots) for (const p of se.pts) svg.append(s("circle", { class: `dot ${se.cls.replace("s", "f")}`, cx: X(p[0]), cy: Y(p[1]), r: 4 }));
    }
    if (spec.marker) {
      const mk = spec.marker;
      svg.append(s("circle", { class: "dot f1", cx: X(mk.x), cy: Y(mk.y), r: 5.5 }));
      const right = X(mk.x) < W - 160;
      svg.append(s("text", { class: "label", x: X(mk.x) + (right ? 10 : -10), y: Y(mk.y) - 10, "text-anchor": right ? "start" : "end" }, mk.label));
    }
    // Crosshair: snaps to the nearest x of the snap series.
    const snap = (spec.snapX || spec.series[0].pts.map((p) => p[0])).slice().sort((a, b) => a - b);
    const cross = s("line", { class: "crosshair", y1: m.t, y2: H - m.b, visibility: "hidden" });
    const hit = s("rect", { class: "hit", x: m.l, y: m.t, width: Math.max(0, W - m.l - m.r), height: Math.max(0, H - m.t - m.b) });
    svg.append(cross, hit);
    hit.addEventListener("pointermove", (e) => {
      const rect = svg.getBoundingClientRect();
      const px = ((e.clientX - rect.left) / rect.width) * W;
      const xv = x0 + ((px - m.l) / (W - m.l - m.r)) * (x1 - x0);
      let best = snap[0];
      for (const v of snap) if (Math.abs(v - xv) < Math.abs(best - xv)) best = v;
      cross.setAttribute("x1", X(best)); cross.setAttribute("x2", X(best)); cross.setAttribute("visibility", "visible");
      const t = spec.tooltip(best);
      tip.show(e, t.title, t.rows);
    });
    hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.hide(); });
    node.append(svg);
  });
}

// Horizontal bars, value at the tip.
function barChartH(node, rows, { valueFmt, tooltip }) {
  ro.observe(node);
  node.style.height = `${rows.length * 30 + 24}px`;
  mountChart(node, () => {
    clear(node);
    const W = node.clientWidth, H = node.clientHeight;
    if (!W) return;
    const labelW = Math.min(200, W * 0.35), m = { l: labelW, r: 70, t: 4 };
    const max = Math.max(...rows.map((r) => r.value), 1e-9);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "bar chart" });
    const g = s("g", { class: "axis" });
    g.append(s("line", { x1: m.l, x2: m.l, y1: 0, y2: H - 20 }));
    svg.append(g);
    rows.forEach((r, i) => {
      const y = m.t + i * 30, h = 18, w = Math.max(2, (r.value / max) * (W - m.l - m.r));
      svg.append(s("text", { x: m.l - 10, y: y + 13, "text-anchor": "end" }, r.label));
      const bar = s("path", { class: "bar f1", d: roundEnd(m.l, y, w, h, 4, "right") });
      const hitR = s("rect", { class: "hit", x: 0, y: y - 4, width: W, height: 26 });
      svg.append(bar, s("text", { class: "label", x: m.l + w + 8, y: y + 13 }, valueFmt(r.value)), hitR);
      hitR.addEventListener("pointermove", (e) => { bar.classList.add("active"); const t = tooltip(r); tip.show(e, t.title, t.rows); });
      hitR.addEventListener("pointerleave", () => { bar.classList.remove("active"); tip.hide(); });
    });
    node.append(svg);
  });
}
function roundEnd(x, y, w, h, r, side) {
  r = Math.min(r, w / 2, h / 2);
  if (side === "right") return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`;
  // top
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

// Stacked columns (coupon below, principal above) over a date band scale.
function cashFlowChart(node, flows) {
  ro.observe(node);
  mountChart(node, () => {
    clear(node);
    const W = node.clientWidth, H = node.clientHeight;
    if (!W || !H) return;
    const m = { l: 56, r: 16, t: 14, b: 40 };
    const n = flows.length, band = (W - m.l - m.r) / Math.max(n, 1);
    const bw = Math.max(2, Math.min(24, band * 0.7));
    const max = Math.max(...flows.map((f) => f.amount), 1e-9) * 1.08;
    const Y = (v) => H - m.b - (v / max) * (H - m.t - m.b);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "cash-flow chart" });
    const grid = s("g", { class: "grid" }), axis = s("g", { class: "axis" });
    for (const t of niceTicks(0, max, 4)) {
      if (t > max) continue;
      grid.append(s("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }));
      axis.append(s("text", { x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" }, fmt.n(t, Number.isInteger(t) ? 0 : 1)));
    }
    axis.append(s("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }));
    const every = Math.ceil(n / Math.max(1, Math.floor((W - m.l - m.r) / 80)));
    flows.forEach((f, i) => { if (i % every === 0) axis.append(s("text", { x: m.l + band * (i + 0.5), y: H - m.b + 18, "text-anchor": "middle" }, f.pay_date.slice(0, 7))); });
    svg.append(grid, axis);
    flows.forEach((f, i) => {
      const x = m.l + band * (i + 0.5) - bw / 2;
      const g = s("g", { class: "bar" });
      const yc = Y(f.coupon), yp = Y(f.coupon + f.principal);
      const gap = f.coupon > 0 && f.principal > 0 ? 2 : 0;
      if (f.coupon > 0) g.append(s("path", { class: "f1", d: f.principal > 0 ? `M${x},${H - m.b}V${yc}H${x + bw}V${H - m.b}Z` : roundEnd(x, yc, bw, H - m.b - yc, 4, "top") }));
      if (f.principal > 0) g.append(s("path", { class: "f2", d: roundEnd(x, yp, bw, Math.max(1, yc - yp - gap), 4, "top") }));
      const hit = s("rect", { class: "hit", x: m.l + band * i, y: m.t, width: band, height: H - m.t - m.b });
      svg.append(g, hit);
      hit.addEventListener("pointermove", (e) => {
        g.classList.add("active");
        tip.show(e, f.pay_date, [
          { key: "s1", keyShape: "key-box", label: "Coupon", value: fmt.n(f.coupon, 4) },
          { key: "s2", keyShape: "key-box", label: "Principal", value: fmt.n(f.principal, 4) },
          { label: "Discount factor", value: fmt.n(f.discount_factor, 6) },
          { label: "Present value", value: fmt.n(f.pv, 4) },
        ]);
      });
      hit.addEventListener("pointerleave", () => { g.classList.remove("active"); tip.hide(); });
    });
    node.append(svg);
  });
}

// ---------------------------------------------------------------- state & tabs
const state = { report: null, sheets: null, pricerReady: null };
const TABS = ["overview", "market", "portfolio", "issue", "pricer", "bench"];
function showTab(name) {
  if (!TABS.includes(name)) name = "overview";
  for (const t of TABS) {
    $(`tab-${t}`).hidden = t !== name;
    document.querySelector(`.tabs a[data-tab="${t}"]`).setAttribute("aria-selected", String(t === name));
  }
  window.scrollTo(0, 0);
  // Charts in a hidden tab had no size: render them now.
  requestAnimationFrame(() => charts.forEach((r, n) => { if (n.offsetParent) r(); }));
}
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

// ---------------------------------------------------------------- theme
(function theme() {
  const saved = localStorage.getItem("theme");
  if (saved) document.documentElement.dataset.theme = saved;
  $("theme").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme
      ? document.documentElement.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = dark ? "light" : "dark";
    localStorage.setItem("theme", document.documentElement.dataset.theme);
  });
})();

// ---------------------------------------------------------------- overview
function renderOverview(r) {
  const md = r.market_data, ni = r.new_issue;
  const credit = r.bonds.filter((b) => b.role !== "benchmark").length;
  clear($("meta")).append(
    el("span", { class: "chip" }, "Trade ", el("b", { text: r.trade_date })),
    el("span", { class: "chip" }, "Settle ", el("b", { text: r.settlement_date })),
  );
  clear($("ov-tiles")).append(
    tile("Bonds priced", fmt.int(r.bonds.length), `${r.bonds.length - credit} sovereign · ${credit} credit`),
    tile("Quotes accepted", `${md.accepted} / ${md.rows}`, `${md.rejected.length} bad ticks rejected`),
    tile("Curve repricing error", fmt.sci(r.curve.max_abs_repricing_error), "max |model − market| per 100"),
    tile("New-issue cut-off", fmt.pct(ni.cutoff_yield_pct, 2), `${fmt.n(ni.subscription_x, 2)}× subscribed`),
    tile("Demand elasticity ε", fmt.n(ni.elasticity.epsilon, 1), `±${fmt.n(ni.elasticity.stderr, 1)} (1 s.e.)`),
  );
  const ids = r.curve.repricing.map((c) => c.id);
  const nodes = r.curve.nodes.map((n) => [n.t_years, n.zero_cc_pct]);
  lineChart($("ov-curve"), {
    label: "Zero curve",
    series: [{ cls: "s1", pts: nodes, dots: true }],
    xFmt: (v) => `${fmt.n(v, 0)}y`, yFmt: (v) => `${fmt.n(v, 2)}%`,
    xTitle: "Maturity (years)", yTitle: "Zero rate",
    tooltip: (x) => {
      const i = nodes.findIndex((p) => p[0] === x);
      return { title: ids.length === nodes.length ? ids[i] : `${fmt.n(x, 2)}y`, rows: [
        { label: "Maturity", value: `${fmt.n(x, 3)}y` },
        { key: "s1", label: "Zero rate", value: fmt.pct(nodes[i][1], 4) },
      ] };
    },
  });
  clear($("ov-flow")).append(
    ...[
      ["Ingest term sheets", `${r.bonds.length + md.unquoted_bonds.length} bonds parsed into validated, immutable objects with exact decimal amounts`],
      ["Validate market data", `${md.accepted} quotes accepted, ${md.rejected.length} rejected with reasons`],
      ["Bootstrap the curve", `${r.curve.nodes.length} nodes; benchmarks repriced to ${fmt.sci(r.curve.max_abs_repricing_error)}`],
      ["Price and risk", "Yield, accrued, duration, convexity, DV01 and Z-spread for every quoted bond"],
      ["Build the new-issue book", `Cut-off ${fmt.pct(ni.cutoff_yield_pct, 2)}, ${fmt.cr(ni.allocated)} allocated in whole lots`],
      ["Fit demand elasticity", `Green-shoe ${fmt.cr(ni.greenshoe.size)} clears at ${fmt.pct(ni.greenshoe.yield_to_clear_pct, 2)}`],
    ].map(([a, b]) => el("li", {}, el("b", { text: a }), el("span", { text: b }))),
  );
  const maxDiff = Math.max(...r.bonds.map((b) => Math.abs(b.dirty - b.clean - b.accrued)));
  const benchZ = Math.max(0, ...r.bonds.filter((b) => b.role === "benchmark").map((b) => Math.abs(b.z_spread_bps)));
  const checks = [
    ["Curve reprices its own instruments", r.curve.max_abs_repricing_error < 1e-8, fmt.sci(r.curve.max_abs_repricing_error)],
    ["Dirty = clean + accrued (every bond)", maxDiff < 1e-5, `max ${fmt.sci(maxDiff)}`],
    ["Book never over-allocated", ni.allocated <= ni.size, `${fmt.cr(ni.allocated)} of ${fmt.cr(ni.size)}`],
    ["Benchmarks sit on their own curve", benchZ < 1e-3, `max |Z| ${fmt.sci(benchZ)} bp`],
    ["Every rejected tick has a reason", md.rejected.every((x) => x.reason), `${md.rejected.length} rejections`],
    ["More size needs more yield", ni.greenshoe.yield_to_clear_pct > ni.cutoff_yield_pct, `${fmt.pct(ni.cutoff_yield_pct, 2)} → ${fmt.pct(ni.greenshoe.yield_to_clear_pct, 2)}`],
  ];
  clear($("ov-checks")).append(...checks.map(([name, ok, val]) => el("li", {}, status(ok, name), el("span", { class: "val", text: val }))));
}

// ---------------------------------------------------------------- market data
function renderMarket(r) {
  const md = r.market_data;
  clear($("md-tiles")).append(
    tile("Rows received", fmt.int(md.rows)),
    tile("Accepted", fmt.int(md.accepted)),
    tile("Rejected", fmt.int(md.rejected.length)),
    tile("Unquoted bonds", fmt.int(md.unquoted_bonds.length), md.unquoted_bonds.join(", ") || "none"),
  );
  table($("md-rejected"), [
    { label: "Row", key: "row", num: true },
    { label: "Instrument", key: "id", cls: "mono" },
    { label: "Reason", render: (x) => el("span", { class: "status critical" }, el("span", { class: "reason", text: x.reason })) },
  ], md.rejected);
  table($("md-accepted"), [
    { label: "Instrument", key: "bond_id", cls: "mono" },
    { label: "Bid", num: true, render: (b) => fmt.n(b.bid, 4) },
    { label: "Ask", num: true, render: (b) => fmt.n(b.ask, 4) },
    { label: "Mid (clean)", num: true, render: (b) => fmt.n(b.clean, 4) },
  ], r.bonds);
  table($("md-repricing"), [
    { label: "Benchmark", key: "id", cls: "mono" },
    { label: "Market", num: true, render: (c) => fmt.n(c.market_clean, 4) },
    { label: "Model", num: true, render: (c) => fmt.n(c.model_clean, 4) },
    { label: "Error", num: true, render: (c) => fmt.sci(c.error) },
  ], r.curve.repricing);
}

// ---------------------------------------------------------------- portfolio
function renderPortfolio(r) {
  const cols = [
    { label: "Bond", key: "bond_id", cls: "mono", sort: (b) => b.bond_id },
    { label: "Role", render: (b) => el("span", { class: "tag", text: b.role }), sort: (b) => b.role },
    { label: "Day count", key: "day_count", sort: (b) => b.day_count },
    { label: "Freq", key: "frequency", num: true, sort: (b) => b.frequency },
    { label: "Clean", num: true, render: (b) => fmt.n(b.clean, 4), sort: (b) => b.clean },
    { label: "Accrued", num: true, render: (b) => fmt.n(b.accrued, 6), sort: (b) => b.accrued },
    { label: "Dirty", num: true, render: (b) => fmt.n(b.dirty, 4), sort: (b) => b.dirty },
    { label: "YTM %", num: true, render: (b) => fmt.n(b.yield * 100, 4), sort: (b) => b.yield },
    { label: "Mod dur", num: true, render: (b) => fmt.n(b.modified, 3), sort: (b) => b.modified },
    { label: "Convexity", num: true, render: (b) => fmt.n(b.convexity, 2), sort: (b) => b.convexity },
    { label: "DV01", num: true, render: (b) => fmt.n(b.dv01, 5), sort: (b) => b.dv01 },
    { label: "Z-spread bp", num: true, render: (b) => fmt.n(b.z_spread_bps, 1), sort: (b) => b.z_spread_bps },
  ];
  let sort = { i: 7, dir: 1 };
  const draw = () => {
    const key = cols[sort.i].sort;
    const rows = r.bonds.slice().sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0) * sort.dir);
    table($("pf-table"), cols, rows, {
      sortable: true, sort,
      onSort: (i) => { sort = { i, dir: sort.i === i ? -sort.dir : 1 }; draw(); },
      onRow: (b) => openInPricer(b.bond_id, b.clean),
    });
  };
  draw();
  const credit = r.bonds.filter((b) => b.role !== "benchmark").sort((a, b) => b.z_spread_bps - a.z_spread_bps);
  barChartH($("pf-zspread"), credit.map((b) => ({ label: b.bond_id, value: b.z_spread_bps, b })), {
    valueFmt: (v) => `${fmt.n(v, 0)} bp`,
    tooltip: (x) => ({ title: x.b.bond_id, rows: [
      { key: "s1", keyShape: "key-box", label: "Z-spread", value: `${fmt.n(x.value, 1)} bp` },
      { label: "YTM", value: fmt.pct(x.b.yield * 100, 3) },
      { label: "Mod duration", value: fmt.n(x.b.modified, 3) },
    ] }),
  });
}

// ---------------------------------------------------------------- new issue
function renderIssue(r) {
  const ni = r.new_issue, e = ni.elasticity;
  clear($("ni-tiles")).append(
    tile("Issue size", fmt.cr(ni.size), ni.id),
    tile("Total demand", fmt.cr(ni.total_demand), `${fmt.n(ni.subscription_x, 2)}× subscribed`),
    tile("Cut-off yield", fmt.pct(ni.cutoff_yield_pct, 2), `first coupon ${fmt.n(ni.first_coupon.amount_per_100, 2)} on ${ni.first_coupon.date}`),
    tile("Elasticity ε", fmt.n(e.epsilon, 1), `s.e. ${fmt.n(e.stderr, 1)} · R² ${fmt.n(e.r2, 3)} · n ${e.points}`),
    tile("Per 1 bp lower yield", `−${fmt.n(e.demand_change_per_bp_pct, 1)}%`, "demand change (semi-elasticity)"),
    tile("Green-shoe clears at", fmt.pct(ni.greenshoe.yield_to_clear_pct, 2), `for ${fmt.cr(ni.greenshoe.size)}`),
  );
  $("ni-sub").textContent = `Cumulative bids vs yield, and the fitted constant-elasticity curve ln Q = a + ε ln P (P = clean price of the issue at that yield). ${e.interpretation}.`;
  clear($("ni-legend")).append(
    el("span", {}, el("span", { class: "key-line bg-s1" }), "Order book (cumulative demand)"),
    el("span", {}, el("span", { class: "key-line bg-s2" }), "Fitted demand curve"),
    el("span", {}, el("span", { class: "key-dash" }), "Issue size, green-shoe, cut-off"),
  );
  const cr = (x) => x / 1e7;
  const book = ni.fit_points.map((p) => [p.yield_pct, cr(p.demand)]);
  const fitted = ni.fit_points.map((p) => [p.yield_pct, cr(p.fitted)]);
  const byY = new Map(ni.fit_points.map((p) => [p.yield_pct, p]));
  lineChart($("ni-chart"), {
    label: "Demand curve",
    series: [{ cls: "s1", pts: book, dots: true, step: true }, { cls: "s2", pts: fitted }],
    xFmt: (v) => `${fmt.n(v, 2)}%`, yFmt: (v) => fmt.int(v),
    xTitle: "Bid yield", yTitle: "Demand (₹ Cr)",
    hRefs: [{ y: cr(ni.size), label: `Issue ${fmt.cr(ni.size)}` }, { y: cr(ni.greenshoe.size), label: `Green-shoe ${fmt.cr(ni.greenshoe.size)}` }],
    vRefs: [{ x: ni.cutoff_yield_pct, label: `Cut-off ${fmt.pct(ni.cutoff_yield_pct, 2)}`, anchor: "end" }],
    tooltip: (x) => {
      const p = byY.get(x);
      return { title: `Yield ${fmt.pct(x, 2)}`, rows: [
        { key: "s1", label: "Book", value: fmt.cr(p.demand) },
        { key: "s2", label: "Fitted", value: fmt.cr(p.fitted) },
        { label: "Clean price", value: fmt.n(p.clean, 4) },
      ] };
    },
  });
  const bids = ni.bids;
  const total = bids.reduce((a, b) => a + b.allocated, 0);
  table($("ni-bids"), [
    { label: "Bid", key: "bid_id", cls: "mono" },
    { label: "Investor", key: "investor" },
    { label: "Yield %", num: true, render: (b) => fmt.n(b.yield_pct, 2) },
    { label: "Amount", num: true, render: (b) => fmt.cr(b.amount) },
    { label: "Allocated", num: true, render: (b) => (b.allocated ? fmt.cr(b.allocated) : "–") },
    { label: "Fill", render: (b) => {
      const f = b.amount ? b.allocated / b.amount : 0;
      const fill = el("div", { class: "bar-fill" });
      fill.style.width = `${(f * 100).toFixed(1)}%`;
      return el("div", { class: "bar-cell" }, el("div", { class: "bar-track" }, fill), el("span", { class: "muted", text: `${fmt.n(f * 100, 0)}%` }));
    } },
  ], bids, { foot: el("tr", {}, el("td", { text: "Total" }), el("td"), el("td"), el("td", { class: "num", text: fmt.cr(ni.total_demand) }), el("td", { class: "num", text: fmt.cr(total) }), el("td")) });
}

// ---------------------------------------------------------------- pricer
function setMode(mode) {
  document.querySelector(`#pr-mode input[value="${mode}"]`).checked = true;
  $("pr-input-label").firstChild.textContent = mode === "price" ? "Yield (%)" : "Clean price (per 100)";
}
async function initPricer() {
  state.sheets = await api("/api/term-sheets");
  const sel = clear($("pr-preset"));
  const groups = {};
  for (const ts of state.sheets.term_sheets) (groups[ts.role || "other"] ||= []).push(ts);
  for (const [role, list] of Object.entries(groups)) {
    const og = el("optgroup", { label: role });
    for (const ts of list) og.append(el("option", { value: ts.id, text: `${ts.id}${ts.description ? ` · ${ts.description}` : ""}` }));
    sel.append(og);
  }
  $("pr-settle").value = state.sheets.settlement_date;
  sel.addEventListener("change", () => loadPreset(sel.value));
  document.querySelectorAll('#pr-mode input').forEach((i) => i.addEventListener("change", () => {
    const last = state.lastResult;
    setMode(i.value);
    if (last) $("pr-input").value = i.value === "price" ? (last.yield * 100).toFixed(6) : last.clean.toFixed(6);
  }));
  $("pr-form").addEventListener("submit", (e) => { e.preventDefault(); calculate(); });
  const preferred = state.report.bonds.find((b) => b.role !== "benchmark") || state.report.bonds[0];
  loadPreset(preferred ? preferred.bond_id : state.sheets.term_sheets[0].id);
}
function loadPreset(id, clean) {
  const ts = state.sheets.term_sheets.find((t) => t.id === id);
  if (!ts) return;
  $("pr-preset").value = id;
  $("pr-json").value = JSON.stringify(ts, null, 2);
  const priced = state.report.bonds.find((b) => b.bond_id === id);
  state.lastResult = null;
  if (clean !== undefined) { setMode("yield"); $("pr-input").value = clean; }
  else { setMode("price"); $("pr-input").value = priced ? (priced.yield * 100).toFixed(4) : "7.5"; }
  calculate();
}
function openInPricer(id, clean) {
  location.hash = "#pricer";
  state.pricerReady.then(() => loadPreset(id, clean));
}
async function calculate() {
  const err = $("pr-error");
  err.textContent = "";
  let bond;
  try { bond = JSON.parse($("pr-json").value); } catch (e) { err.textContent = `Term-sheet JSON: ${e.message}`; return; }
  const mode = document.querySelector('#pr-mode input:checked').value;
  const v = Number($("pr-input").value);
  const body = { bond, settle: $("pr-settle").value };
  if (mode === "price") body.yield_pct = v; else body.clean = v;
  const out = $("tab-pricer").querySelector(".pricer-out");
  out.classList.add("stale");
  try {
    const a = await api(mode === "price" ? "/api/price" : "/api/yield", body);
    state.lastResult = a;
    renderPriced(a);
  } catch (e) {
    err.textContent = e.message;
  } finally {
    out.classList.remove("stale");
  }
}
function renderPriced(a) {
  clear($("pr-tiles")).append(
    tile("Clean", fmt.n(a.clean, 6)),
    tile("Dirty", fmt.n(a.dirty, 6)),
    tile("Accrued", fmt.n(a.accrued, 6)),
    tile("Yield", fmt.pct(a.yield * 100, 6), `compounded ${a.yield_frequency}×/yr`),
    tile("Macaulay dur", fmt.n(a.macaulay, 4), "years"),
    tile("Modified dur", fmt.n(a.modified, 4)),
    tile("Convexity", fmt.n(a.convexity, 3)),
    tile("DV01", fmt.n(a.dv01, 6), "per 100, per 1 bp"),
  );
  const py = a.price_yield.map((p) => [p.yield * 100, p.dirty]);
  lineChart($("pr-pycurve"), {
    label: "Price-yield curve",
    series: [{ cls: "s1", pts: py }],
    xFmt: (v) => `${fmt.n(v, 1)}%`, yFmt: (v, d) => fmt.n(v, d),
    xTitle: "Yield", yTitle: "Dirty price",
    marker: { x: a.yield * 100, y: a.dirty, label: `${fmt.n(a.dirty, 3)} @ ${fmt.pct(a.yield * 100, 3)}` },
    tooltip: (x) => {
      const p = py.find((q) => q[0] === x);
      return { title: `Yield ${fmt.pct(x, 3)}`, rows: [
        { key: "s1", label: "Dirty", value: fmt.n(p[1], 4) },
        { label: "Change", value: `${fmt.n(p[1] - a.dirty, 4)}` },
      ] };
    },
  });
  clear($("pr-legend")).append(
    el("span", {}, el("span", { class: "key-box bg-s1" }), "Coupon"),
    el("span", {}, el("span", { class: "key-box bg-s2" }), "Principal"),
  );
  cashFlowChart($("pr-cfchart"), a.cash_flows);
  const sumPv = a.cash_flows.reduce((x, f) => x + f.pv, 0);
  table($("pr-cftable"), [
    { label: "Pay date", key: "pay_date" },
    { label: "Coupon", num: true, render: (f) => fmt.n(f.coupon, 6) },
    { label: "Principal", num: true, render: (f) => fmt.n(f.principal, 6) },
    { label: "Periods", num: true, render: (f) => fmt.n(f.periods, 6) },
    { label: "Discount factor", num: true, render: (f) => fmt.n(f.discount_factor, 8) },
    { label: "PV", num: true, render: (f) => fmt.n(f.pv, 6) },
  ], a.cash_flows, { foot: el("tr", {}, el("td", { text: "Total = dirty price" }), el("td"), el("td"), el("td"), el("td"), el("td", { class: "num", text: fmt.n(sumPv, 6) })) });
}

// ---------------------------------------------------------------- benchmark
function initBench() {
  $("bm-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("bm-run"), st = $("bm-status");
    btn.disabled = true;
    st.textContent = "Running… (compiles cash flows cold, serial and multi-process)";
    $("bm-tiles").classList.add("stale");
    const t0 = performance.now();
    try {
      const b = await api("/api/bench", { size: Number($("bm-size").value) });
      st.textContent = `Done in ${fmt.n((performance.now() - t0) / 1000, 1)} s`;
      renderBench(b);
    } catch (err) {
      st.textContent = err.message;
    } finally {
      btn.disabled = false;
      $("bm-tiles").classList.remove("stale");
    }
  });
}
function renderBench(b) {
  clear($("bm-tiles")).append(
    tile("Batch price", `${fmt.rate(b.batch_price.bonds_per_sec)} bonds/s`, `${fmt.rate(b.batch_price.flows_per_sec)} cash flows/s`),
    tile("Batch yield solve", `${fmt.rate(b.batch_yield_solve.bonds_per_sec)} bonds/s`, `max round-trip error ${fmt.sci(b.batch_yield_solve.max_roundtrip_yield_error)}`),
    tile("Batch full risk", `${fmt.rate(b.batch_risk.bonds_per_sec)} bonds/s`, "duration, convexity, DV01"),
    tile("Compile (serial)", `${fmt.rate(b.compile.bonds_per_sec)} bonds/s`, "term sheet → exact cash flows"),
    tile(`Compile (${b.compile_parallel.workers} processes)`, `${fmt.rate(b.compile_parallel.bonds_per_sec)} bonds/s`, b.compile_parallel.bit_identical_to_serial ? "bit-identical to serial ✓" : "DIFFERS from serial ✗"),
    tile("Scalar price p50 / p99", `${fmt.n(b.scalar_latency_us.price_p50, 0)} / ${fmt.n(b.scalar_latency_us.price_p99, 0)} µs`),
    tile("Scalar yield p50 / p99", `${fmt.n(b.scalar_latency_us.yield_p50, 0)} / ${fmt.n(b.scalar_latency_us.yield_p99, 0)} µs`),
    tile("Parity vs Decimal-50", fmt.sci(b.parity.max_rel_diff_scalar_vs_decimal50), `max relative, ${b.parity.sample} bonds`),
  );
  $("bm-env-card").hidden = false;
  const env = { ...b.environment, bonds: b.universe.bonds, cash_flows: b.universe.cash_flows, seed: b.universe.seed, settle: b.universe.settle };
  table($("bm-env"), [{ label: "Parameter", key: "k" }, { label: "Value", key: "v", cls: "mono" }], Object.entries(env).map(([k, v]) => ({ k: k.replace(/_/g, " "), v })));
}

// ---------------------------------------------------------------- boot
(async function boot() {
  showTab(location.hash.slice(1) || "overview");
  try {
    const r = await api("/api/report");
    state.report = r;
    $("loading").hidden = true;
    renderOverview(r);
    renderMarket(r);
    renderPortfolio(r);
    renderIssue(r);
    initBench();
    state.pricerReady = initPricer();
    await state.pricerReady;
    showTab(location.hash.slice(1) || "overview");
  } catch (e) {
    $("loading").hidden = true;
    const f = $("fatal");
    f.hidden = false;
    f.textContent = `Could not load the report: ${e.message}`;
  }
})();
