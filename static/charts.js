"use strict";
// Small SVG charts. Post text is untrusted: everything goes in as textContent, never as HTML.
const SVG = "http://www.w3.org/2000/svg";

function svg(name, attrs = {}, ...children) {
  const node = document.createElementNS(SVG, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children);
  return node;
}

const tip = document.getElementById("tip");

function showTip(x, y, title, rows) {
  tip.replaceChildren();
  const head = document.createElement("b");
  head.textContent = title;
  tip.append(head);
  for (const [value, name] of rows) {
    const line = document.createElement("div"), strong = document.createElement("b");
    strong.textContent = value;
    line.append(strong, " " + name);
    tip.append(line);
  }
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - box.width - 8)) + "px";
  tip.style.top = (y + box.height + 24 > innerHeight ? Math.max(8, y - box.height - 12) : y + 14) + "px";
}

function item(d, ...children) {
  const g = svg("g", {class: "item", tabindex: 0, role: d.href ? "link" : "img",
    "aria-label": `${d.title}: ${d.tip.map(r => r.join(" ")).join(", ")}`}, ...children);
  g.addEventListener("pointermove", e => showTip(e.clientX, e.clientY, d.title, d.tip));
  g.addEventListener("pointerleave", () => tip.hidden = true);
  g.addEventListener("focus", () => {
    const b = g.getBoundingClientRect();
    showTip(b.left + b.width / 2, b.top + b.height / 2, d.title, d.tip);
  });
  g.addEventListener("blur", () => tip.hidden = true);
  if (d.href) {
    g.dataset.href = d.href;
    const open = () => { tip.hidden = true; location.hash = d.href; };
    g.addEventListener("click", open);
    g.addEventListener("keydown", e => { if (e.key === "Enter") open(); });
  }
  return g;
}

function ticks(max, count = 4) {
  if (max <= 0) return [0, 1];
  const raw = max / count, unit = 10 ** Math.floor(Math.log10(raw));
  let step = [1, 2, 5, 10].map(m => m * unit).find(s => s >= raw);
  step = Math.max(1, step);
  const out = [];
  for (let v = 0; v < max + step; v += step) out.push(v);
  return out;
}

const shorten = (text, n) => text.length > n ? text.slice(0, n - 1).trimEnd() + "…" : text;
const barPath = (x, y, w, h) => {
  const r = Math.min(4, w, h / 2);
  return `M${x},${y}h${w - r}q${r},0 ${r},${r}v${h - 2 * r}q0,${r} ${-r},${r}h${-(w - r)}z`;
};
const columnPath = (x, y, w, h) => {
  const r = Math.min(4, w / 2, h);
  return `M${x},${y + h}v${-(h - r)}q0,${-r} ${r},${-r}h${w - 2 * r}q${r},0 ${r},${r}v${h - r}z`;
};

// data: [{title, value, label, tip, href}]
function barChart(data, name) {
  const left = 270, width = 1040, row = 32, height = data.length * row + 4;
  const top = Math.max(1, ...data.map(d => d.value)), scale = (width - left - 70) / top;
  const chart = svg("svg", {class: "chart", viewBox: `0 0 ${width} ${height}`, role: "group", "aria-label": name});
  data.forEach((d, i) => {
    const y = i * row, w = d.value * scale;
    const parts = [svg("rect", {class: "hit", x: 0, y, width, height: row}),
      svg("text", {class: "ink", x: left - 12, y: y + 20, "text-anchor": "end"}, shorten(d.title, 34))];
    if (w > 0) parts.push(svg("path", {class: "mark", d: barPath(left, y + 7, Math.max(2, w), 18)}));
    parts.push(svg("text", {class: "ink", x: left + w + 8, y: y + 20}, d.label ?? String(d.value)));
    chart.append(item(d, ...parts));
  });
  chart.append(svg("line", {class: "axis", x1: left, x2: left, y1: 0, y2: height}));
  return chart;
}

// data: [{title, x, y, size, tip, href}]; the first few get a name beside them when it fits
function bubbleChart(data, xName, yName, name) {
  const W = 1040, H = 440, L = 56, R = 30, T = 28, B = 52;
  const xs = ticks(Math.max(...data.map(d => d.x))), ys = ticks(Math.max(...data.map(d => d.y)));
  const px = v => L + v / xs.at(-1) * (W - L - R), py = v => H - B - v / ys.at(-1) * (H - T - B);
  const most = Math.max(1, ...data.map(d => d.size)), radius = d => 6 + 20 * Math.sqrt(d.size / most);
  const chart = svg("svg", {class: "chart", viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": name});
  for (const v of ys) chart.append(svg("line", {class: v ? "grid" : "axis", x1: L, x2: W - R, y1: py(v), y2: py(v)}),
    svg("text", {x: L - 10, y: py(v) + 4, "text-anchor": "end"}, String(v)));
  for (const v of xs) chart.append(svg("text", {x: px(v), y: H - B + 20, "text-anchor": "middle"}, String(v)));
  chart.append(svg("text", {x: (L + W - R) / 2, y: H - 8, "text-anchor": "middle"}, xName),
    svg("text", {x: 4, y: 14}, yName));
  // Same place, same evidence: spread bubbles sideways a little so each can be reached.
  const at = {};
  const dots = data.map(d => {
    const k = `${d.x}/${d.y}`, n = at[k] = (at[k] ?? -1) + 1;
    return {d, r: radius(d), cx: px(d.x) + (n % 2 ? 1 : -1) * Math.ceil(n / 2) * 16, cy: py(d.y)};
  });
  for (const {d, r, cx, cy} of [...dots].sort((a, b) => b.r - a.r)) {
    chart.append(item(d, svg("circle", {class: "bubble", cx, cy, r}),
      svg("circle", {class: "hit", cx, cy, r: Math.max(r, 13)})));
  }
  const placed = [];
  for (const {d, r, cx, cy} of dots) {
    if (placed.length === 6) break;
    const text = shorten(d.title, 30), w = text.length * 7, x = cx + r + 6 + w < W ? cx + r + 6 : cx - r - 6 - w;
    const box = [x, cy - 10, x + w, cy + 8];
    const hits = placed.some(b => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])
      || dots.some(o => o.d !== d && o.cx + o.r > box[0] && o.cx - o.r < box[2] && o.cy + o.r > box[1] && o.cy - o.r < box[3]);
    if (hits || x < L) continue;
    placed.push(box);
    chart.append(svg("text", {class: "ink", x, y: cy + 4, "pointer-events": "none"}, text));
  }
  return chart;
}

// months: {"2026-01": 3}; quarters when there are too many months to tell apart
function timeChart(months, name) {
  const keys = Object.keys(months);
  if (!keys.length) return null;
  const all = [];
  let [y, m] = keys[0].split("-").map(Number);
  const last = keys.at(-1);
  for (let k = keys[0]; k <= last; ) {
    all.push(k);
    if (++m > 12) { m = 1; y++; }
    k = `${y}-${String(m).padStart(2, "0")}`;
  }
  const long = all.length > 26, sums = new Map();
  for (const k of all) {
    const label = long ? `${k.slice(0, 4)} Q${Math.ceil(+k.slice(5) / 3)}` : k;
    sums.set(label, (sums.get(label) ?? 0) + (months[k] ?? 0));
  }
  const data = [...sums], W = 500, H = 220, L = 38, B = 28, T = 8;
  const ys = ticks(Math.max(...data.map(d => d[1])), 3), py = v => H - B - v / ys.at(-1) * (H - T - B);
  const slot = (W - L) / data.length, w = Math.min(24, slot - 2);
  const chart = svg("svg", {class: "chart small", viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": name});
  for (const v of ys) chart.append(svg("line", {class: v ? "grid" : "axis", x1: L, x2: W, y1: py(v), y2: py(v)}),
    svg("text", {x: L - 8, y: py(v) + 4, "text-anchor": "end"}, String(v)));
  const every = Math.ceil(data.length / 5);
  data.forEach(([label, n], i) => {
    const x = L + i * slot, parts = [svg("rect", {class: "hit", x, y: T, width: slot, height: H - T - B})];
    if (n) parts.push(svg("path", {class: "mark", d: columnPath(x + (slot - w) / 2, py(n), w, py(0) - py(n))}));
    chart.append(item({title: label, tip: [[n, n === 1 ? "complaint" : "complaints"]]}, ...parts));
    if (i % every === 0) chart.append(svg("text", {x: x + slot / 2, y: H - 8, "text-anchor": i || slot > 60 ? "middle" : "start"}, label));
  });
  return chart;
}
