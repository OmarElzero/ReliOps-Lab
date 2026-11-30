// ReliOps Lab — Analysis tab: open an experiment (cluster runs) or a simulator batch and read it version against
// version: rates side by side, failure patterns in general categories, a raw-data export for Claude or Gemini, their
// replies imported back and drawn next to the Lab's own numbers, and a search across every saved analysis.
// Loaded after app.js (uses jsonGet and TAB_LOADERS).

(() => {
  const root = document.getElementById("analysis-root");
  if (!root) return;

  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v == null) continue;
      if (k === "class") n.className = v;
      else if (k === "style") n.setAttribute("style", v);
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    kids.flat().forEach((c) => { if (c != null && c !== false) n.append(c.nodeType ? c : document.createTextNode(String(c))); });
    return n;
  }
  const S = (tag, attrs, ...kids) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v != null) n.setAttribute(k, v);
    kids.flat().forEach((c) => { if (c != null) n.append(c.nodeType ? c : document.createTextNode(String(c))); });
    return n;
  };
  const pct = (v) => (v == null ? "—" : `${Math.round(100 * v)}%`);
  const pref = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage blocked */ } },
  };
  const me = () => ((document.getElementById("run-by") || {}).value || "").trim();
  const shortP = (p) => String(p || "").replace(/_(hotel_reservation|social_network)$/, "").replace(/_/g, " ");
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });
    let j = {}; try { j = await r.json(); } catch (e) { /* empty */ }
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }

  // category colours: good to bad, then the "not measured / not counted" greys
  const CAT_COLOR = {
    passed: "var(--ok)", fixed_unnamed: "color-mix(in srgb, var(--ok) 45%, var(--accent))", right_not_fixed: "var(--warn)",
    saw_wrong: "color-mix(in srgb, var(--warn) 45%, var(--bad))", not_seen: "var(--bad)",
    wrong_unknown: "color-mix(in srgb, var(--bad) 55%, var(--muted))", no_submit: "color-mix(in srgb, var(--muted) 70%, var(--text))",
    not_judged: "color-mix(in srgb, var(--muted) 40%, transparent)", not_counted: "color-mix(in srgb, var(--muted) 25%, transparent)",
  };
  const METRIC = { diag: "Diagnosis", mit: "Mitigation", e2e: "End to end", saw: "Saw the evidence" };
  const METRIC_COLOR = { diag: "var(--accent)", mit: "color-mix(in srgb, var(--accent) 45%, var(--ok))", e2e: "var(--ok)", saw: "color-mix(in srgb, var(--warn) 70%, var(--accent))" };

  // ---- a small, safe Markdown renderer (escapes everything; headings, lists, tables, code, emphasis, links) ----
  function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function inline(s) {
    let t = esc(s);
    t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
    t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
    t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return t;
  }
  function renderMd(md) {
    const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
    const out = []; let i = 0;
    while (i < lines.length) {
      const l = lines[i];
      if (/^```/.test(l)) {
        const lang = l.slice(3).trim(); const buf = []; i++;
        while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
        i++;
        out.push(`<pre class="md-code${lang === "json" ? " md-json" : ""}"><code>${esc(buf.join("\n"))}</code></pre>`); continue;
      }
      const hm = l.match(/^(#{1,6})\s+(.*)$/);
      if (hm) { const lv = Math.min(6, hm[1].length + 1); out.push(`<h${lv}>${inline(hm[2])}</h${lv}>`); i++; continue; }
      if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
        const row = (s) => s.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
        const head = row(l); i += 2; const body = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) body.push(row(lines[i++]));
        out.push(`<div class="md-table"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>${
          body.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`); continue;
      }
      if (/^\s*([-*]|\d+\.)\s+/.test(l)) {
        const ordered = /^\s*\d+\./.test(l); const items = [];
        while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*([-*]|\d+\.)\s+/, ""));
        out.push(`<${ordered ? "ol" : "ul"}>${items.map((x) => `<li>${inline(x)}</li>`).join("")}</${ordered ? "ol" : "ul"}>`); continue;
      }
      if (/^>\s?/.test(l)) {
        const buf = []; while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ""));
        out.push(`<blockquote>${inline(buf.join(" "))}</blockquote>`); continue;
      }
      if (/^\s*(---|\*\*\*)\s*$/.test(l)) { out.push("<hr>"); i++; continue; }
      if (!l.trim()) { i++; continue; }
      const buf = [];
      while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*([-*]|\d+\.)\s|>|\s*\|)/.test(lines[i])) buf.push(lines[i++]);
      if (!buf.length) buf.push(lines[i++]);
      out.push(`<p>${inline(buf.join(" "))}</p>`);
    }
    const div = document.createElement("div"); div.className = "md"; div.innerHTML = out.join("\n");   // every piece is escaped above
    return div;
  }

  // ---- state ----
  let targets = null, cur = null, sel = pref.get("lab_an_target", ""), catOpen = null, openA = new Set(), sideBySide = [];
  let q = "", hits = null, importMsg = "", busy = false;

  async function load() {
    try { targets = await jsonGet("/api/analysis/targets"); } catch (e) { targets = null; }
    if (sel) await loadTarget(false);
    render();
  }
  async function loadTarget(draw = true) {
    const [kind, ...rest] = sel.split(":"); const id = rest.join(":");
    if (!kind || !id) { cur = null; if (draw) render(); return; }
    try {
      const r = await fetch(`/api/analysis/target?kind=${encodeURIComponent(kind)}&id=${encodeURIComponent(id)}`);
      cur = r.ok ? await r.json() : null;
    } catch (e) { cur = null; }
    if (draw) render();
  }
  async function doSearch() {
    if (!q.trim()) { hits = null; render(); return; }
    try { hits = (await jsonGet(`/api/analysis/search?q=${encodeURIComponent(q)}`)).hits || []; } catch (e) { hits = []; }
    render();
  }

  // ---- render ----
  function render() {
    root.replaceChildren(head());
    if (!targets) return;
    if (hits) root.append(hitList());
    if (cur) {
      root.append(versionsCard(), patternsCard());
      if (cur.compare.columns.length > 1 || cur.compare.own.length) root.append(compareCard());
      root.append(h("div", { class: "an-grid" }, exportCard(), importCard()), analysesCard());
    } else {
      root.append(h("section", { class: "card" }, h("p", { class: "hint" }, "Pick an experiment or a simulator batch above.")));
    }
  }

  function head() {
    const opt = (t) => h("option", { value: `${t.kind}:${t.id}`, selected: sel === `${t.kind}:${t.id}` },
      `${t.title}${t.runs != null ? ` · ${t.runs} runs` : ""}${t.analyses ? ` · ${t.analyses} analyses` : ""}${t.state && t.state !== "done" ? ` · ${t.state}` : ""}`);
    const card = h("section", { class: "card an-head" },
      h("div", { class: "an-title" }, h("h2", {}, "Analysis"),
        cur ? h("span", { class: `an-kind ${cur.kind}` }, cur.kind === "sim" ? "Simulator batch · indicator, not a result" : "Cluster experiment") : null),
      h("p", { class: "hint" }, "Read one experiment or simulator batch version against version, export its raw data for Claude or Gemini, "
        + "bring their analyses back and compare them with the Lab's own numbers."),
      targets ? h("div", { class: "an-row" },
        h("label", { class: "an-field grow" }, h("span", {}, "Experiment or simulator batch"),
          h("select", { onchange: async (e) => { sel = e.target.value; pref.set("lab_an_target", sel); catOpen = null; openA = new Set(); sideBySide = []; await loadTarget(); } },
            h("option", { value: "" }, "Choose…"),
            targets.experiments.length ? h("optgroup", { label: "Experiments (cluster runs)" }, targets.experiments.map(opt)) : null,
            targets.sims.length ? h("optgroup", { label: "Simulator batches (indicators)" }, targets.sims.map(opt)) : null)),
        h("label", { class: "an-field grow" }, h("span", {}, "Search every saved analysis"),
          h("input", { type: "search", value: q, placeholder: "e.g. anchoring, webhook, retry", oninput: (e) => { q = e.target.value; },
            onkeydown: (e) => { if (e.key === "Enter") doSearch(); } })),
        h("button", { type: "button", class: "secondary", onclick: doSearch }, "Search"))
        : h("p", { class: "hint" }, "The Lab did not answer."));
    return card;
  }

  function hitList() {
    const card = h("section", { class: "card an-hits" }, h("div", { class: "an-title" }, h("h3", {}, `${hits.length} analyses match “${q}”`),
      h("button", { type: "button", class: "ghost small", onclick: () => { hits = null; render(); } }, "Close")));
    if (!hits.length) card.append(h("p", { class: "hint" }, "Nothing found. Every word must appear in the analysis."));
    hits.forEach((x) => card.append(h("button", { type: "button", class: "an-hit", onclick: async () => {
      sel = `${x.kind}:${x.target_id}`; pref.set("lab_an_target", sel); openA = new Set([x.analysis_id]); hits = null; await loadTarget();
      const el = document.getElementById(`an-${x.analysis_id}`); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); } },
      h("div", { class: "an-hit-top" }, h("span", { class: `chip src-${x.source}` }, x.source), h("b", {}, x.name),
        h("span", { class: "hint" }, `${x.target_title} · ${x.kind === "sim" ? "simulator" : "experiment"} · ${(x.created || "").slice(0, 10)}`)),
      h("div", { class: "hint an-snip" }, x.snippet))));
    return card;
  }

  // versions side by side: grouped bars with Wilson intervals
  function versionsCard() {
    const b = cur.builtin, ms = b.metrics, vs = b.versions;
    const W = Math.max(520, 130 + vs.length * (ms.length * 34 + 40)), H = 270, L = 46, T = 18, B = 58, plotH = H - T - B;
    const y = (v) => T + plotH * (1 - v);
    const s = S("svg", { viewBox: `0 0 ${W} ${H}`, class: "an-bars", role: "img", "aria-label": "Rates per version" });
    [0, 0.25, 0.5, 0.75, 1].forEach((t) => { s.append(S("line", { x1: L, x2: W - 10, y1: y(t), y2: y(t), class: t === 0 ? "axis" : "grid" }));
      s.append(S("text", { x: L - 8, y: y(t) + 4, "text-anchor": "end", class: "tick" }, `${t * 100}%`)); });
    const groupW = ms.length * 34 + 40;
    vs.forEach((v, gi) => {
      const gx = L + 20 + gi * groupW;
      ms.forEach((m, mi) => {
        const r = v[m]; if (!r || r.rate == null) return;
        const x = gx + mi * 34, bw = 26;
        s.append(S("rect", { x, y: y(r.rate), width: bw, height: Math.max(0, y(0) - y(r.rate)), rx: 3, style: `fill:${METRIC_COLOR[m]}` },
          S("title", {}, `${v.arm} · ${METRIC[m]}: ${r.k}/${r.n} (${pct(r.rate)}, 95% CI ${pct(r.lo)}–${pct(r.hi)})`)));
        s.append(S("line", { x1: x + bw / 2, x2: x + bw / 2, y1: y(r.hi), y2: y(r.lo), class: "whisk" }));
        s.append(S("line", { x1: x + bw / 2 - 5, x2: x + bw / 2 + 5, y1: y(r.hi), y2: y(r.hi), class: "whisk" }));
        s.append(S("line", { x1: x + bw / 2 - 5, x2: x + bw / 2 + 5, y1: y(r.lo), y2: y(r.lo), class: "whisk" }));
        s.append(S("text", { x: x + bw / 2, y: y(r.rate) - 6, "text-anchor": "middle", class: "val" }, pct(r.rate)));
      });
      s.append(S("text", { x: gx + (ms.length * 34) / 2 - 4, y: H - B + 20, "text-anchor": "middle", class: "lab" }, v.arm.length > 22 ? v.arm.slice(0, 21) + "…" : v.arm));
      s.append(S("text", { x: gx + (ms.length * 34) / 2 - 4, y: H - B + 36, "text-anchor": "middle", class: "tick" }, `${v.runs} runs`));
    });
    const legend = h("div", { class: "an-legend" }, ms.map((m) => h("span", {}, h("i", { style: `background:${METRIC_COLOR[m]}` }), METRIC[m])),
      h("span", { class: "hint" }, "bars: pass rate · whiskers: 95% interval (Wilson)"));
    const tbl = h("table", { class: "an-table" }, h("thead", {}, h("tr", {}, h("th", {}, "Version"), h("th", {}, "Runs"),
      ms.map((m) => h("th", {}, METRIC[m])), h("th", {}, "Tokens / run"), h("th", {}, "Model calls / run"))),
      h("tbody", {}, vs.map((v) => h("tr", {}, h("td", {}, v.arm), h("td", { class: "num" }, v.runs),
        ms.map((m) => h("td", { class: "num" }, v[m].n ? `${v[m].k}/${v[m].n} (${pct(v[m].rate)})` : "—")),
        h("td", { class: "num" }, v.tokens ? `${Math.round(v.tokens / 1000)}k` : "—"), h("td", { class: "num" }, v.calls ? v.calls.toFixed(1) : "—")))));
    return h("section", { class: "card" }, h("h3", { class: "an-h3" }, "Versions side by side"),
      cur.kind === "sim" ? h("p", { class: "hint" }, "A simulator batch has no fix stage: diagnosis and whether a read reached the fault line only.") : null,
      h("div", { class: "an-scroll" }, s), legend, h("div", { class: "results-table-wrap" }, tbl),
      cur.kind === "sim" ? h("p", { class: "hint" }, "Per-problem differences with intervals are in the Simulator tab for this batch.") : null);
  }

  // failure patterns: one 100% bar per version, segments by category
  function patternsCard() {
    const b = cur.builtin, cats = b.categories;
    const card = h("section", { class: "card" }, h("h3", { class: "an-h3" }, "Failure patterns (computed by the Lab)"),
      h("p", { class: "hint" }, "Every run in one general category from what was recorded. Click a segment to read its runs."));
    b.versions.forEach((v) => {
      const tot = v.runs || 1;
      const bar = h("div", { class: "an-stack" });
      cats.forEach((c) => {
        const n = v.categories[c.key]; if (!n) return;
        const on = catOpen && catOpen.arm === v.arm && catOpen.cat === c.key;
        bar.append(h("button", { type: "button", class: `an-seg ${on ? "on" : ""}`, style: `flex:${n};background:${CAT_COLOR[c.key]}`,
          title: `${c.label}: ${n} of ${v.runs} (${pct(n / tot)})`, onclick: () => { catOpen = on ? null : { arm: v.arm, cat: c.key }; render(); } },
          n / tot >= 0.07 ? String(n) : ""));
      });
      card.append(h("div", { class: "an-stack-row" }, h("div", { class: "an-stack-name" }, v.arm, h("span", { class: "hint" }, ` ${v.runs} runs`)), bar));
    });
    card.append(h("div", { class: "an-legend wrap" }, cats.map((c) => h("span", { title: c.help }, h("i", { style: `background:${CAT_COLOR[c.key]}` }), c.label))));
    if (catOpen) {
      const rs = cur.runs.filter((x) => x.arm === catOpen.arm && x.category === catOpen.cat);
      const lab = (cats.find((c) => c.key === catOpen.cat) || {}).label;
      const byP = {}; rs.forEach((x) => { (byP[x.problem] = byP[x.problem] || []).push(x); });
      card.append(h("div", { class: "an-runs" }, h("h4", {}, `${lab} · ${catOpen.arm} · ${rs.length} runs`),
        h("ul", {}, Object.entries(byP).sort((a, b2) => b2[1].length - a[1].length).map(([p, xs]) => h("li", {},
          h("b", {}, `${shortP(p)} `), h("span", { class: "chip" }, `${xs.length}×`),
          h("div", { class: "hint an-snip" }, xs[0].diagnosis ? `“${xs[0].diagnosis}”` : `(no diagnosis${xs[0].end ? `: ${xs[0].end}` : ""})`))))));
    }
    if (cur.kind === "experiment") card.append(h("p", { class: "hint" },
      "“Saw the evidence” is not recorded for cluster runs yet, so wrong diagnoses show as “seeing not measured”; simulator batches measure it."));
    return card;
  }

  // the Lab's categories next to each analyst's, plus their own pattern names
  function compareCard() {
    const cols = cur.compare.columns, cats = cur.builtin.categories.filter((c) => cols.some((col) => col.counts[c.key]));
    const card = h("section", { class: "card" }, h("h3", { class: "an-h3" }, "The Lab against the analysts"),
      h("p", { class: "hint" }, "Runs per category over all versions: the Lab's own count, then the numbers each imported analysis put in its JSON block."));
    const max = Math.max(1, ...cats.flatMap((c) => cols.map((col) => col.counts[c.key] || 0)));
    const shade = (i) => (i === 0 ? "var(--text)" : ["var(--accent)", "var(--warn)", "var(--ok)", "var(--bad)"][(i - 1) % 4]);
    card.append(h("div", { class: "an-legend" }, cols.map((col, i) => h("span", {}, h("i", { style: `background:${shade(i)}` }), col.source))));
    const grid = h("div", { class: "an-cmp" });
    cats.forEach((c) => {
      grid.append(h("div", { class: "an-cmp-lab", title: c.help }, h("i", { style: `background:${CAT_COLOR[c.key]}` }), c.label));
      grid.append(h("div", { class: "an-cmp-bars" }, cols.map((col, i) => {
        const n = col.counts[c.key] || 0;
        return h("div", { class: "an-cmp-bar" }, h("span", { style: `width:${(100 * n / max).toFixed(1)}%;background:${shade(i)}` }), h("em", {}, n));
      })));
    });
    card.append(grid);
    cur.compare.own.forEach((o) => {
      const m = Math.max(1, ...o.patterns.map((p) => p.count));
      card.append(h("div", { class: "an-own" }, h("h4", {}, `${o.source}: its own patterns`, h("span", { class: "hint" }, ` (${o.name})`)),
        o.patterns.map((p) => h("div", { class: "an-own-row", title: p.description },
          h("div", { class: "an-own-name" }, p.name), h("div", { class: "an-cmp-bar" }, h("span", { style: `width:${(100 * p.count / m).toFixed(1)}%` }), h("em", {}, p.count)),
          h("div", { class: "hint" }, p.description)))));
    });
    return card;
  }

  function exportCard() {
    const url = (d) => `/api/analysis/raw.md?kind=${encodeURIComponent(cur.kind)}&id=${encodeURIComponent(cur.id)}&detail=${d}`;
    const msg = h("span", { class: "hint" });
    return h("section", { class: "card" }, h("h3", { class: "an-h3" }, "Export for Claude or Gemini"),
      h("p", { class: "hint" }, "One Markdown file: context, counting rules, the tables, one line per run, and a fixed request for the reply, "
        + "ending in a small JSON block so the Lab can chart the analyst's numbers. Give it to the analyst, then import the reply here."),
      h("div", { class: "an-row" },
        h("a", { class: "button primary small", href: url("full") }, "Download (full)"),
        h("a", { class: "button secondary small", href: url("compact") }, "Download (compact)"),
        h("button", { type: "button", class: "ghost small", onclick: async () => {
          try { const t = await (await fetch(url("full"))).text(); await navigator.clipboard.writeText(t); msg.textContent = `Copied (${Math.round(t.length / 1000)} KB).`; }
          catch (e) { msg.textContent = "Copy failed: use the download."; } } }, "Copy to clipboard"), msg),
      h("p", { class: "hint" }, "Full keeps each diagnosis (and, for cluster runs, the judge's reasoning). Compact is shorter for long experiments."));
  }

  function importCard() {
    const form = { source: pref.get("lab_an_src", "Claude"), model: "", name: "", md: "" };
    const ta = h("textarea", { rows: 7, placeholder: "Paste the analyst's Markdown reply here, or load a .md file.", oninput: (e) => { form.md = e.target.value; } });
    const file = h("input", { type: "file", accept: ".md,.markdown,.txt,text/markdown,text/plain", onchange: async (e) => {
      const f = e.target.files[0]; if (!f) return; form.md = await f.text(); ta.value = form.md; if (!form.name) { form.name = f.name.replace(/\.(md|markdown|txt)$/i, ""); nameIn.value = form.name; } } });
    const nameIn = h("input", { placeholder: "e.g. Gemini on plan 36 stage D", oninput: (e) => { form.name = e.target.value; } });
    return h("section", { class: "card" }, h("h3", { class: "an-h3" }, "Import an analysis"),
      h("div", { class: "an-row" },
        h("label", { class: "an-field" }, h("span", {}, "Source"), h("select", { onchange: (e) => { form.source = e.target.value; pref.set("lab_an_src", form.source); } },
          targets.sources.map((s) => h("option", { value: s, selected: s === form.source }, s)))),
        h("label", { class: "an-field" }, h("span", {}, "Model (optional)"), h("input", { placeholder: "e.g. Claude Opus 5.5", oninput: (e) => { form.model = e.target.value; } })),
        h("label", { class: "an-field grow" }, h("span", {}, "Name"), nameIn)),
      ta, h("div", { class: "an-row" }, file,
        h("button", { type: "button", class: "primary", disabled: busy, onclick: async () => {
          importMsg = ""; busy = true;
          try {
            const r = await post("/api/analysis/import", { kind: cur.kind, target_id: cur.id, source: form.source, model: form.model, author: me(), name: form.name, markdown: form.md });
            importMsg = r.parsed ? "Saved, with numbers the Lab can chart." : "Saved. It has no JSON block, so it is shown as text only.";
            openA = new Set([r.analysis_id]); await loadTarget(false);
          } catch (e) { importMsg = e.message; }
          busy = false; render(); } }, "Save analysis"),
        importMsg ? h("span", { class: "hint" }, importMsg) : null));
  }

  function analysesCard() {
    const as = cur.analyses;
    const card = h("section", { class: "card" }, h("div", { class: "an-title" }, h("h3", { class: "an-h3" }, `Analyses of this ${cur.kind === "sim" ? "batch" : "experiment"} (${as.length})`),
      as.length > 1 ? h("span", { class: "hint" }, "Tick two to read them side by side.") : null));
    if (!as.length) { card.append(h("p", { class: "hint" }, "None yet. Export the raw data, give it to an analyst, then import the reply.")); return card; }
    if (sideBySide.length === 2) {
      const pair = sideBySide.map((id) => as.find((a) => a.analysis_id === id)).filter(Boolean);
      card.append(h("div", { class: "an-side" }, pair.map((a) => h("div", { class: "an-col" },
        h("div", { class: "an-a-head" }, h("span", { class: `chip src-${a.source}` }, a.source), h("b", {}, a.name)), renderMd(a.markdown)))),
        h("button", { type: "button", class: "ghost small", onclick: () => { sideBySide = []; render(); } }, "Close side by side"));
    }
    as.forEach((a) => {
      const open = openA.has(a.analysis_id);
      const p = a.parsed || {};
      card.append(h("article", { class: "an-a", id: `an-${a.analysis_id}` },
        h("div", { class: "an-a-head" },
          h("input", { type: "checkbox", "aria-label": "Read side by side", checked: sideBySide.includes(a.analysis_id), onchange: (e) => {
            sideBySide = e.target.checked ? [...sideBySide, a.analysis_id].slice(-2) : sideBySide.filter((x) => x !== a.analysis_id); render(); } }),
          h("span", { class: `chip src-${a.source}` }, a.source), h("b", {}, a.name),
          h("span", { class: "hint" }, [a.model, a.author, (a.created || "").replace("T", " ").slice(0, 16)].filter(Boolean).join(" · ")),
          a.parsed ? h("span", { class: "chip sim-ok", title: "Has a JSON block the Lab charts" }, "numbers") : h("span", { class: "chip" }, "text only"),
          h("span", { class: "an-sp" }),
          h("button", { type: "button", class: "ghost small", onclick: () => { open ? openA.delete(a.analysis_id) : openA.add(a.analysis_id); render(); } }, open ? "Hide" : "Read"),
          h("button", { type: "button", class: "ghost small", onclick: async () => { if (!confirm("Delete this analysis? It stays in the history file.")) return;
            await post(`/api/analysis/${a.analysis_id}/delete?who=${encodeURIComponent(me())}`); await loadTarget(); } }, "Delete")),
        p.verdict ? h("p", { class: "an-verdict" }, p.verdict) : null,
        open ? h("div", { class: "an-body" }, renderMd(a.markdown),
          (p.recommendations || []).length ? h("div", { class: "an-recs" }, h("h4", {}, "Recommendations (from its JSON block)"), h("ul", {}, p.recommendations.map((r) => h("li", {}, r)))) : null) : null));
    });
    return card;
  }

  TAB_LOADERS.analysis = load;
})();
