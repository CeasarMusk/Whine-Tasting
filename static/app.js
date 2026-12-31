"use strict";
const page = document.getElementById("page"), jobBox = document.getElementById("job");
const UPLOAD = [".txt", ".md", ".html", ".htm", ".csv"];
let state = null, watching = false;

// el("p", {class: "x", onclick: f}, "text", node): strings become text, never HTML
function el(name, attrs = {}, ...children) {
  const node = document.createElement(name);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  node.append(...children.flat().filter(c => c != null && c !== false));
  return node;
}

async function api(path, body) {
  let reply;
  try {
    reply = await fetch("/api/" + path, body && {method: "POST", body: JSON.stringify(body),
      headers: {"Content-Type": "application/json"}});
  } catch {
    throw new Error("The Whine Tasting program is not answering. Is it still running?");
  }
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error);
  return data;
}

const count = (n, one, many = one + "s") => `${n.toLocaleString("en")} ${n === 1 ? one : many}`;
const percent = (part, whole) => whole ? Math.round(100 * part / whole) + "%" : "0%";
const tile = (value, name) => el("div", {class: "tile"}, el("b", {}, String(value)), el("span", {}, name));
const tag = text => el("span", {class: "tag " + text}, text);
const sourceName = s => s === "hackernews" ? "Hacker News" : s === "import" ? "Your files"
  : s.replace(/^stackexchange:/, "Stack Exchange: ").replace(/^forum:/, "").replace(/^reddit:/, "Reddit: r/").replace(/^rss:/, "Feed: ");
const wide = chart => el("div", {class: "table"}, chart);
const card = (title, note, ...body) => el("section", {class: "card"}, el("h2", {}, title),
  note && el("p", {class: "note"}, note), ...body);

function table(heads, rows) {
  const cls = i => heads[i].startsWith("#") ? "n" : null;
  return el("div", {class: "table"}, el("table", {},
    el("thead", {}, el("tr", {}, heads.map((h, i) => el("th", {class: cls(i)}, h.replace("#", ""))))),
    el("tbody", {}, rows.map(r => el("tr", {}, r.map((c, i) => el("td", {class: cls(i)}, c instanceof Node ? c : String(c))))))));
}
const tableView = (heads, rows) => el("details", {}, el("summary", {}, "Show as a table"), table(heads, rows));

function warnings(list) {
  return list?.length ? el("div", {class: "card warn"}, el("h2", {}, "Notes about this scan"),
    el("ul", {}, list.map(w => el("li", {}, w)))) : null;
}

// ---- Starting and watching scans ------------------------------------------

async function start(body, errorBox) {
  errorBox.textContent = "";
  try {
    await api("scan", body);
    watch();
    scrollTo(0, 0);
  } catch (e) {
    errorBox.textContent = e.message;
  }
}

async function watch() {
  if (watching) return;
  watching = true;
  document.querySelectorAll("button.scan").forEach(b => b.disabled = true);
  let job;
  for (;;) {
    try {
      job = await api("job");
    } catch (e) {
      job = {running: false, error: e.message, log: [], title: ""};
    }
    jobBox.hidden = false;
    jobBox.replaceChildren(el("b", {}, job.running ? `Scanning: ${job.title}` : job.error ? "The scan stopped" : `Finished: ${job.title}`),
      job.error ? el("p", {class: "error", role: "alert"}, job.error) : "",
      job.running ? el("ul", {}, job.log.slice(-6).map(l => el("li", {}, l))) : "");
    if (!job.running) break;
    await new Promise(r => setTimeout(r, 1500));
  }
  watching = false;
  document.querySelectorAll("button.scan").forEach(b => b.disabled = false);
  if (job.done) {
    jobBox.hidden = true;
    if (location.hash === `#/scan/${job.done}`) render(); else location.hash = `#/scan/${job.done}`;
  }
}

const scanButton = (text, attrs = {}) => el("button", {class: "scan main", disabled: watching, ...attrs}, text);

function fieldForm(field = "") {
  const error = el("p", {class: "error", role: "alert"});
  const name = el("input", {type: "text", value: field, maxlength: 100, required: true, placeholder: "small accounting firms"});
  const terms = el("input", {type: "text", placeholder: "late invoice, change order"});
  const files = el("input", {type: "file", multiple: true, accept: UPLOAD.join()});
  const ai = el("input", {type: "checkbox", disabled: !state.ai});
  const fresh = el("input", {type: "checkbox"});
  return el("form", {class: "card", onsubmit: async e => {
      e.preventDefault();
      const list = await Promise.all([...files.files].map(async f => ({name: f.name, text: await f.text()})));
      start({kind: "deep", field: name.value, terms: terms.value, ai: ai.checked, new_terms: fresh.checked, files: list}, error);
    }},
    el("h2", {}, "Scan one field"),
    el("p", {class: "note"}, "Narrow fields work better than broad ones. A scan usually takes one to three minutes."),
    el("div", {class: "row"}, el("label", {class: "grow"}, "Field", name),
      el("label", {class: "check"}, ai, state.ai ? "Also use AI (your Claude allowance)" : "AI is not set up"), scanButton("Scan")),
    el("details", {}, el("summary", {}, "Your own search words or saved text"),
      el("div", {class: "row"}, el("label", {class: "grow"}, "Search words, separated by commas", terms),
        el("label", {class: "grow"}, "Files (.txt, .md, .html, .csv)", files)),
      el("label", {class: "check"}, fresh, "Ignore search words saved from an earlier scan"),
      el("p", {class: "note"}, "In text files, put --- on its own line between posts by different people.")),
    error);
}

// ---- Pages ----------------------------------------------------------------

async function overview() {
  const latest = state.scans.find(s => s.kind === "broad");
  const error = el("p", {class: "error", role: "alert"});
  const run = scanButton(latest ? "Scan all industries again" : "Scan all industries",
    {onclick: () => start({kind: "broad"}, error)});
  const top = el("div", {class: "row between"}, el("div", {class: "grow"}, el("h1", {}, "Where do people complain about their work?"),
    el("p", {class: "sub"}, "A quick comparison across industries. Pick one to look closer.")), run);
  if (!latest) return [top, error, card("No comparison yet",
    `This searches ${state.industries.length} industries and takes about two minutes. It uses no AI. You can change the list in config.toml.`),
    recent(), fieldForm()];
  return [top, error, ...broadView(await api(`scan/${latest.id}`)), fieldForm(), recent()];
}

function broadView(scan) {
  const list = [...scan.industries].sort((a, b) => b.complaints / (b.posts || 1) - a.complaints / (a.posts || 1));
  const best = name => scan.problems.find(p => p.industry === name);
  return [
    card("Share of posts that are complaints", `From ${count(list.reduce((n, i) => n + i.posts, 0), "post")}, scanned ${scan.time}. This shows where people complain in the places we can read, not how big a market is.`,
      wide(barChart(list.map(i => ({title: i.name, value: Math.round(100 * i.complaints / (i.posts || 1)), label: percent(i.complaints, i.posts),
        href: `#/field/${encodeURIComponent(i.name)}`,
        tip: [[percent(i.complaints, i.posts), "of posts are complaints"], [i.complaints, `complaints in ${count(i.posts, "post")}`],
          [i.people, "different people"], [i.money, "mention lost money"]]})), "Share of posts that are complaints, by industry")),
      table(["Industry", "#Posts", "#Complaints", "#People", "#Lost money", "#Lost time", "Most common problem"], list.map(i => [
        el("a", {href: `#/field/${encodeURIComponent(i.name)}`}, i.name), i.posts, i.complaints, i.people, i.money, i.time,
        best(i.name) ? el("a", {href: `#/problem/${best(i.name).id}`}, best(i.name).problem) : "None found"]))),
    warnings(scan.warnings)];
}

function recent(kind) {
  const list = state.scans.filter(s => !kind || s.kind === kind);
  return list.length ? card("Earlier scans", null, table(["Scan", "Date"],
    list.map(s => [el("a", {href: `#/scan/${s.id}`}, s.field), s.time]))) : null;
}

const fields = (name = "") => [el("h1", {}, name || "Fields"),
  el("p", {class: "sub"}, "A deeper scan reads whole discussions and sorts the complaints into problems."),
  fieldForm(name), recent("deep")];

function scanPage(scan) {
  if (scan.kind === "broad") return [el("h1", {}, "All industries"), ...broadView(scan)];
  const t = scan.totals, hasAi = scan.problems.some(p => p.made_by === "ai");
  const body = el("div");
  const buttons = [["ai", "AI"], ["rules", "Rules only"]].map(([by, name]) =>
    el("button", {onclick: () => show(by), "data-by": by}, name));
  function show(by) {
    buttons.forEach(b => b.setAttribute("aria-pressed", b.dataset.by === by));
    body.replaceChildren(...problemCharts(scan.problems.filter(p => p.made_by === by), by).filter(Boolean));
  }
  show(hasAi ? "ai" : "rules");
  const time = timeChart(t.months, "Complaints over time");
  const sources = Object.entries(t.sources).sort((a, b) => b[1][1] - a[1][1]);
  return [el("h1", {}, `Problems in: ${scan.field}`), el("p", {class: "sub"}, `Scanned ${scan.time}`),
    el("div", {class: "tiles"}, tile(t.posts.toLocaleString("en"), "posts read"), tile(t.complaints, "look like complaints"),
      tile(t.people, "different people complaining"), tile(t.money, "mention lost money")),
    scan.used_ai && el("div", {class: "row"}, el("span", {class: "note"}, "Sorted into problems by"), buttons),
    body,
    el("div", {class: "two"},
      card("Complaints over time", "By the date each post was written.", time ?? el("p", {}, "No dates known."),
        time && tableView(["Month", "#Complaints"], Object.entries(t.months))),
      card("Where they come from", "Complaints found in each source.",
        table(["Source", "#Complaints", "#Posts"], sources.map(([s, [all, bad]]) => [sourceName(s), bad, all])))),
    warnings(scan.warnings),
    scan.terms?.length ? card("Searched for", null, el("p", {}, scan.terms.join(", "))) : null];
}

function problemCharts(list, by) {
  if (!list.length) return [card("No supported problem found", "That is a real answer. Try a narrower field, other search words, or add saved text from places this group talks.")];
  const n = p => p.numbers, href = p => `#/problem/${p.id}`;
  const info = p => [[p.people, "different people"], [n(p).severity, "severity"], [n(p).money, "mention lost money"], [p.rating, "evidence"]];
  const base = `${count(list.length, "problem")} from ${count(list.reduce((s, p) => s + n(p).posts, 0), "post")}.`;
  return [by === "rules" && el("p", {class: "note"}, "Rules match words, not meaning. Names are key words, and some groups will be wrong: read the quotes."),
    card("Which problems stand out?", `${base} Higher and further right is better supported. Bigger bubbles mention lost money more often. Severity is the average rule score per post.`,
      wide(bubbleChart(list.map(p => ({title: p.problem, x: p.people, y: n(p).severity, size: n(p).money, href: href(p), tip: info(p)})),
        "Different people", "Severity", "Problems by people and severity"))),
    card("Problems by number of people", null,
      wide(barChart([...list].sort((a, b) => b.people - a.people).slice(0, 12).map(p => ({title: p.problem, value: p.people, href: href(p), tip: info(p)})),
        "Different people per problem"))),
    card("All problems", null, table(["Problem", "Evidence", "#People", "#Severity", "#Lost money", "#Workarounds"],
      list.map(p => [el("a", {href: href(p)}, p.problem), tag(p.rating), p.people, n(p).severity, n(p).money, n(p).workarounds])))];
}

const KINDS = [["cost", "Money, time or customers lost"], ["pain", "What people say"],
  ["workaround", "What they do today"], ["against", "Evidence against"]];

function quote(e) {
  const web = /^https?:\/\//.test(e.url);
  return el("blockquote", {}, `“${e.quote}”`, el("footer", {}, `${e.author}, ${e.date || "date unknown"}`,
    e.promo && " · may be promoting something, not counted", web && " · ",
    web && el("a", {href: e.url, target: "_blank", rel: "noopener noreferrer"}, "open post")));
}

function problemPage(p) {
  const n = p.numbers, byRules = p.made_by === "rules", time = timeChart(n.months, "Posts over time");
  return [el("p", {class: "note"}, el("a", {href: `#/scan/${p.scan}`}, `← ${p.kind === "broad" ? "All industries" : p.field}`)),
    el("h1", {}, p.problem),
    el("p", {class: "row"}, tag(p.rating), el("span", {class: "sub"}, `evidence from ${count(p.people, "person", "people")}`)),
    byRules ? el("p", {class: "note"}, "Not reviewed by AI. Grouped by matching words, so check that the quotes describe the same problem.")
      : [el("p", {}, el("b", {}, "Who has it: "), p.who), el("p", {}, p.summary)],
    el("div", {class: "tiles"}, tile(n.posts, "posts"), tile(n.severity, "severity"), tile(n.money, "mention lost money"),
      tile(n.time, "mention lost time"), tile(n.workarounds, "describe a workaround")),
    decisionForm(p),
    el("section", {class: "card"}, KINDS.flatMap(([kind, title]) => {
      const list = p.evidence.filter(e => e.kind === kind);
      const many = list.slice(6).map(quote);
      return [el("h3", {}, title), ...(list.length ? list.slice(0, 6).map(quote)
        : [el("p", {class: "note"}, kind === "against" ? "None found. That does not mean there is none." : "None found.")]),
        many.length ? el("details", {}, el("summary", {}, `${many.length} more`), many) : null];
    })),
    byRules ? card("Why it could fail", "Rules cannot judge this. Before going further, search for existing products and ask people what they already pay for.")
      : card("Why it could fail", "AI opinion", el("ul", {}, p.reasons_it_could_fail.map(r => el("li", {}, r))),
        el("h3", {}, "Cheapest first test"), el("p", {}, p.first_test)),
    time && card("When people wrote about it", null, time, tableView(["Month", "#Posts"], Object.entries(n.months)))];
}

const QUESTIONS = [["reach", "Can I reach these people?"], ["know", "Do I understand this work?"], ["test", "Can I test it cheaply?"]];
const STATUS = [["", "Not on my list"], ["interested", "Interested"], ["interviewing", "Interviewing"], ["dropped", "Dropped"]];

function decisionForm(p) {
  const d = p.decision, said = el("span", {class: "note", role: "status"});
  const pick = (options, value) => el("select", {}, options.map(([v, name]) => el("option", {value: v, selected: String(v) === String(value)}, name)));
  const status = pick(STATUS, d.status);
  const scores = QUESTIONS.map(([key]) => pick([[0, "Not scored"], [1, "1 (no)"], [2, "2"], [3, "3"], [4, "4"], [5, "5 (yes)"]], d[key]));
  const notes = el("textarea", {rows: 3, maxlength: 5000}, d.notes);
  return el("form", {class: "card", onsubmit: async e => {
      e.preventDefault();
      const body = {problem: p.id, status: status.value, notes: notes.value};
      QUESTIONS.forEach(([key], i) => body[key] = +scores[i].value);
      try {
        await api("decision", body);
        said.textContent = status.value ? "Saved. It is on your Decide page." : "Saved. Choose a status to put it on your Decide page.";
      } catch (err) {
        said.textContent = err.message;
      }
    }},
    el("h2", {}, "Your view"), el("p", {class: "note"}, "Kept separate from the evidence above."),
    el("div", {class: "scores"}, el("label", {}, "Status", status), QUESTIONS.map(([, q], i) => el("label", {}, q, scores[i]))),
    el("label", {}, "Notes", notes), el("p"), el("div", {class: "row"}, el("button", {class: "main"}, "Save"), said));
}

function decidePage(list) {
  if (!list.length) return [el("h1", {}, "Decide"), card("Nothing here yet", "Open a problem and set its status to Interested. Then you can compare up to four side by side.")];
  const chosen = new Set(list.filter(p => p.decision.status !== "dropped").slice(0, 4).map(p => p.id));
  const area = el("div"), note = el("p", {class: "note", role: "status"});
  const mine = p => QUESTIONS.map(([k]) => p.decision[k]).filter(Boolean);
  const total = p => mine(p).length ? `${mine(p).reduce((a, b) => a + b)} of ${mine(p).length * 5}` : "Not scored";
  function draw() {
    const show = list.filter(p => chosen.has(p.id));
    const grid = el("div", {class: "compare"});
    grid.style.gridTemplateColumns = `140px repeat(${show.length}, minmax(180px, 1fr))`;
    const line = (name, value) => grid.append(el("div", {class: "note"}, name), ...show.map(p => el("div", {}, value(p))));
    line("Problem", p => el("a", {href: `#/problem/${p.id}`}, p.problem));
    line("Field", p => p.industry || p.field);
    line("Evidence", p => `${p.rating}, ${count(p.people, "person", "people")}`);
    line("Severity", p => String(p.numbers.severity));
    line("Lost money", p => count(p.numbers.money, "post"));
    line("Evidence against", p => count(p.evidence.filter(e => e.kind === "against").length, "quote"));
    line("Sorted by", p => p.made_by === "ai" ? "AI" : "Rules only");
    QUESTIONS.forEach(([k, q]) => line(q, p => p.decision[k] ? `${p.decision[k]} of 5` : "Not scored"));
    line("Your total", total);
    line("Notes", p => p.decision.notes || "None");
    area.replaceChildren(show.length ? el("section", {class: "card table"}, grid) : el("p", {class: "note"}, "Tick a problem below to compare it."));
  }
  draw();
  return [el("h1", {}, "Decide"), el("p", {class: "sub"}, "Compare up to four problems. Complaints are a reason to talk to people, not proof that they will pay."), area, note,
    card("Your list", null, table(["Compare", "Problem", "Status", "Your total"], list.map(p => [
      el("input", {type: "checkbox", checked: chosen.has(p.id), "aria-label": `Compare ${p.problem}`, onchange: e => {
        note.textContent = "";
        if (!e.target.checked) chosen.delete(p.id);
        else if (chosen.size < 4) chosen.add(p.id);
        else { e.target.checked = false; note.textContent = "Untick one first: four is the most that fit."; }
        draw();
      }}), el("a", {href: `#/problem/${p.id}`}, p.problem), p.decision.status, total(p)])))];
}

function libraryPage(lib) {
  const sum = key => lib.sources.reduce((n, s) => n + s[key], 0);
  const at = seconds => new Date(seconds * 1000).toLocaleString([], {weekday: "short", hour: "2-digit", minute: "2-digit"});
  const doing = s => s.problem ? `Waiting: ${s.problem}. Next try ${at(s.next_try)}.`
    : !s.worked ? "Not started yet"
    : s.caught_up < s.lists ? `Reading old posts (${s.caught_up} of ${s.lists} lists finished)`
    : s.threads ? "Reading discussions" : "Up to date, watching for new posts";
  const skipped = lib.services.flatMap(s => s.skipped);
  return [el("h1", {}, "Library"), el("p", {class: "sub"}, "Posts collected in the background. Every scan searches them as well as the live sites."),
    el("div", {class: "tiles"}, tile(sum("posts").toLocaleString("en"), "posts saved"), tile(sum("today").toLocaleString("en"), "added today"),
      tile(lib.sources.length, "places")),
    lib.on ? card("What the collector is doing", null, table(["Site", "Now", "#Discussions to read"],
      lib.services.map(s => [s.name, doing(s), s.threads.toLocaleString("en")])))
      : card("The collector is off", "Turn it on under [harvest] in config.toml, then restart."),
    skipped.length ? card("Trouble with single lists", "These are tried again by themselves.", el("ul", {}, skipped.map(t => el("li", {}, t)))) : null,
    card("Weekly AI scan", lib.weekly.length ? `${lib.when}: ${lib.weekly.join(", ")}.${state.ai ? "" : " AI is not set up, so these will not run."}`
      : "Off. List fields under [auto] in config.toml to turn it on. It uses your Claude allowance."),
    lib.sources.length ? card("Posts by place", null, table(["Place", "#Saved", "#Added today"],
      lib.sources.map(s => [sourceName(s.source), s.posts.toLocaleString("en"), s.today.toLocaleString("en")]))) : null];
}

// ---- Navigation -----------------------------------------------------------

let turn = 0;
async function render() {
  const mine = ++turn, [, name = "", arg = ""] = location.hash.split("/");
  tip.hidden = true;
  let parts;
  try {
    state = await api("state");
    if (name === "fields") parts = fields();
    else if (name === "field") parts = fields(decodeURIComponent(arg));
    else if (name === "scan") parts = scanPage(await api(`scan/${arg}`));
    else if (name === "problem") parts = problemPage(await api(`problem/${arg}`));
    else if (name === "decide") parts = decidePage(await api("decisions"));
    else if (name === "library") parts = libraryPage(await api("library"));
    else parts = await overview();
  } catch (e) {
    parts = [el("h1", {}, "Something went wrong"), el("p", {class: "error"}, e.message)];
  }
  if (mine !== turn) return;      // the reader has already moved on
  page.replaceChildren(...parts.flat().filter(Boolean));
  const tab = ["decide", "library"].includes(name) ? `#/${name}` : ["fields", "field", "scan", "problem"].includes(name) ? "#/fields" : "#/";
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.getAttribute("href") === tab));
  if (state?.job.running) watch();
}
addEventListener("hashchange", () => { render(); scrollTo(0, 0); });
render();
