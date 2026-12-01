// ReliOps Lab — Simulator tab: start replay-simulator batches (ReliOps sim/sim_batch.py) and read them.
// A batch runs the agent's diagnosis stage against recorded snapshots for several versions (switch sets) on several
// problems and judges every diagnosis. Screening only: it says whether a change made the model see the evidence and name
// the fault; the cluster decides. Loaded after app.js and v2.js (uses jsonGet and TAB_LOADERS).

(() => {
  const root = document.getElementById("sim-root");
  if (!root) return;

  // ---- small helpers -------------------------------------------------------
  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v == null) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k === "style") n.setAttribute("style", v);
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    kids.flat().forEach((c) => { if (c != null && c !== false) n.append(c.nodeType ? c : document.createTextNode(String(c))); });
    return n;
  }
  const svg = (tag, attrs, ...kids) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v != null) n.setAttribute(k, v);
    kids.flat().forEach((c) => { if (c != null) n.append(c.nodeType ? c : document.createTextNode(String(c))); });
    return n;
  };
  const pct = (v, d = 0) => (v == null ? "—" : `${(100 * v).toFixed(d)}%`);
  const pts = (v) => (v == null ? "—" : `${v >= 0 ? "+" : "−"}${Math.abs(100 * v).toFixed(0)}`);
  const pref = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage blocked */ } },
  };
  const me = () => ((document.getElementById("run-by") || {}).value || "").trim();
  // problem id without its app suffix; the app is kept when two problems would otherwise get the same name
  const APP_RE = /_(hotel_reservation|social_network)$/;
  const shortP = (p) => {
    const bare = p.replace(APP_RE, ""), app = (p.match(APP_RE) || [])[1];
    const twin = app && ((status && status.problems) || []).some((q) => q.id !== p && q.id.replace(APP_RE, "") === bare);
    return bare.replace(/_/g, " ") + (twin ? (app === "hotel_reservation" ? " (hotel)" : " (social)") : "");
  };
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });
    let j = {}; try { j = await r.json(); } catch (e) { /* empty */ }
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }
  // colour of a pass rate: red (0) to amber to green (1), mixed from the theme tokens
  const rateBg = (r) => (r == null ? "var(--surface-2)"
    : r < 0.5 ? `color-mix(in srgb, var(--bad-soft) ${100 - r * 200}%, var(--warn-soft))`
      : `color-mix(in srgb, var(--ok-soft) ${(r - 0.5) * 200}%, var(--warn-soft))`);
  const rateInk = (r) => (r == null ? "var(--muted)" : r < 0.34 ? "var(--bad)" : r < 0.67 ? "var(--warn)" : "var(--ok)");

  // ---- state ---------------------------------------------------------------
  let status = null;            // /api/sim/status
  let jobs = [];
  let openId = pref.get("lab_sim_open", "");
  let openJob = null;
  let baseArm = "";
  let expanded = new Set();
  let formMsg = "";
  let form = null;              // {name, agent, arms:[{label, switches:Set}], problems:Set, repeats, slots, model, filter}
  let timer = null;

  function defaultForm() {
    const agent = (status.agents[0] || {}).dir || "";
    const known = new Set(((status.agents[0] || {}).switches || []).map((s) => s.name));
    const preset = (status.presets.find((p) => p.name.startsWith("Current base")) || status.presets[0] || { switches: [] });
    const base = new Set(preset.switches.filter((s) => known.has(s)));
    return { name: "", agent, arms: [{ label: "base", switches: base }, { label: "candidate", switches: new Set(base) }],
             problems: new Set(), repeats: 10, slots: 4, model: "gemini/gemini-3.5-flash-lite", filter: "" };
  }
  const agentInfo = () => (status.agents.find((a) => a.dir === form.agent) || { switches: [] });

  // ---- loading -------------------------------------------------------------
  async function load() {
    try { status = await jsonGet("/api/sim/status"); } catch (e) { status = null; }
    try { jobs = (await jsonGet("/api/sim/jobs")).jobs || []; } catch (e) { jobs = []; }
    if (status && !form) form = defaultForm();
    if (openId) await loadJob(false);
    render();
    schedule();
  }
  async function loadJob(draw = true) {
    if (!openId) { openJob = null; return; }
    try {
      const r = await fetch(`/api/sim/job/${encodeURIComponent(openId)}${baseArm ? `?base=${encodeURIComponent(baseArm)}` : ""}`);
      openJob = r.ok ? await r.json() : null;
      if (!openJob) { openId = ""; pref.set("lab_sim_open", ""); }
    } catch (e) { openJob = null; }
    if (draw) render();
  }
  function schedule() {
    clearTimeout(timer);
    const live = jobs.some((j) => ["running", "starting"].includes(j.state));
    const visible = !document.getElementById("tab-sim").hidden;
    if (live && visible) timer = setTimeout(async () => {
      try { jobs = (await jsonGet("/api/sim/jobs")).jobs || []; } catch (e) { /* keep */ }
      if (openId) await loadJob(false);
      render(); schedule();
    }, 8000);
    const badge = document.getElementById("sim-badge");
    if (badge) { badge.hidden = !live; badge.textContent = live ? "●" : ""; badge.title = live ? "A simulator batch is running" : ""; }
  }

  // ---- render --------------------------------------------------------------
  function render() {
    root.replaceChildren();
    root.append(headCard());
    if (!status) return;
    if (openJob) root.append(resultView());
    root.append(h("div", { class: "sim-grid" }, formCard(), jobsCard()));
  }

  function headCard() {
    const checks = status ? status.checks : [];
    return h("section", { class: "card sim-head" },
      h("div", { class: "sim-title" },
        h("h2", {}, "Simulator"),
        h("span", { class: "sim-flag" }, "Screening, not a result")),
      h("p", { class: "hint" },
        "Runs the agent's diagnosis stage against recorded cluster snapshots instead of a live cluster, for several versions on several problems, "
        + "and judges each diagnosis with SREGym's judge. Use it to sort ideas fast: did this change make the model see the evidence and name the fault? "
        + "It cannot measure fixes and it can miss a difference; the cluster decides. Its data is kept apart from the real runs."),
      status ? h("div", { class: "sim-checks" }, checks.map((c) => h("span", { class: `chip ${c.ok ? "sim-ok" : "sim-bad"}`, title: c.ok ? c.detail : `${c.detail}\n${c.fix}` },
        c.ok ? "✓" : "✗", " ", c.name, c.ok ? "" : ` — ${c.fix}`)))
        : h("p", { class: "hint" }, "The Lab did not answer."));
  }

  // ---- new batch form ------------------------------------------------------
  function formCard() {
    const ag = agentInfo();
    const help = Object.fromEntries(ag.switches.map((s) => [s.name, s.help]));
    const base = form.arms[0] ? form.arms[0].switches : new Set();
    const est = estimate();
    const card = h("section", { class: "card sim-form" }, h("h2", {}, "New batch"),
      h("p", { class: "hint" }, "The first version is the base every other version is compared with. Switches that differ from the base are highlighted."));

    card.append(h("div", { class: "sim-row" },
      h("label", { class: "sim-field" }, h("span", {}, "Name"),
        h("input", { value: form.name, placeholder: "e.g. baseline marks against current base", oninput: (e) => { form.name = e.target.value; } })),
      h("label", { class: "sim-field" }, h("span", {}, "Agent folder"),
        h("select", { onchange: (e) => { form.agent = e.target.value; const k = new Set(agentInfo().switches.map((s) => s.name));
          form.arms.forEach((a) => { a.switches = new Set([...a.switches].filter((s) => k.has(s))); }); render(); } },
          status.agents.map((a) => h("option", { value: a.dir, selected: a.dir === form.agent }, `${a.name} (${a.switches.length} switches)`))))));

    form.arms.forEach((arm, i) => {
      const box = h("div", { class: `sim-arm ${i === 0 ? "is-base" : ""}` });
      box.append(h("div", { class: "sim-arm-head" },
        h("span", { class: "sim-arm-tag" }, i === 0 ? "Base" : `Version ${i + 1}`),
        h("input", { class: "sim-arm-label", value: arm.label, "aria-label": "Version name", oninput: (e) => { arm.label = e.target.value; } }),
        h("select", { "aria-label": "Start from a preset", onchange: (e) => {
          const p = status.presets.find((x) => x.name === e.target.value); const k = new Set(ag.switches.map((s) => s.name));
          if (p) { arm.switches = new Set(p.switches.filter((s) => k.has(s))); render(); } } },
          h("option", { value: "" }, "Start from…"), status.presets.map((p) => h("option", { value: p.name }, p.name))),
        i > 0 ? h("button", { type: "button", class: "ghost small", onclick: () => { arm.switches = new Set(base); render(); } }, "Copy base") : null,
        h("span", { class: "hint sim-count" }, `${arm.switches.size} on`),
        form.arms.length > 1 && i > 0 ? h("button", { type: "button", class: "ghost small", title: "Remove this version",
          onclick: () => { form.arms.splice(i, 1); render(); } }, "Remove") : null));
      const grid = h("div", { class: "sim-switches" });
      ag.switches.filter((s) => s.name !== "NULL_AGENT").forEach((s) => {
        const on = arm.switches.has(s.name);
        const diff = i > 0 && on !== base.has(s.name);
        grid.append(h("button", { type: "button", class: `sim-sw ${on ? "on" : ""} ${diff ? (on ? "added" : "removed") : ""}`,
          title: `${s.name}: ${help[s.name] || ""}`, "aria-pressed": on ? "true" : "false",
          onclick: () => { on ? arm.switches.delete(s.name) : arm.switches.add(s.name); render(); } }, s.name));
      });
      box.append(grid);
      if (i > 0) {
        const added = [...arm.switches].filter((s) => !base.has(s)); const removed = [...base].filter((s) => !arm.switches.has(s));
        box.append(h("p", { class: "hint" }, added.length || removed.length
          ? ["Against the base: ", added.length ? h("b", {}, `+ ${added.join(", ")}`) : null, added.length && removed.length ? "; " : "",
             removed.length ? h("b", {}, `− ${removed.join(", ")}`) : null]
          : "Same switches as the base (a repeat of the base: useful to see the noise)."));
      }
      card.append(box);
    });
    if (form.arms.length < 6) card.append(h("button", { type: "button", class: "secondary small",
      onclick: () => { form.arms.push({ label: `v${form.arms.length + 1}`, switches: new Set(base) }); render(); } }, "+ Add a version"));

    // problems
    const probs = status.problems.filter((p) => !form.filter || p.id.toLowerCase().includes(form.filter.toLowerCase()));
    const pbox = h("div", { class: "sim-problems" });
    probs.forEach((p) => {
      const on = form.problems.has(p.id);
      pbox.append(h("button", { type: "button", class: `sim-pb ${on ? "on" : ""} ${p.reference ? "" : "noref"}`, "aria-pressed": on ? "true" : "false",
        title: `${p.id}${p.reference ? "" : "\nno reference answer: runs are not judged"}${p.marker ? "\nhas an evidence marker: 'saw the evidence' is measured" : ""}`,
        onclick: () => { on ? form.problems.delete(p.id) : form.problems.add(p.id); render(); } },
        shortP(p.id), p.marker ? h("span", { class: "sim-eye", "aria-label": "evidence marker" }, " ◉") : null));
    });
    card.append(h("div", { class: "sim-sub" }, h("h3", {}, `Problems (${form.problems.size} of ${status.problems.length})`),
      h("div", { class: "sim-row tight" },
        h("input", { placeholder: "filter", value: form.filter, oninput: (e) => { form.filter = e.target.value; render(); setTimeout(() => {
          const f = root.querySelector(".sim-sub input"); if (f) { f.focus(); f.setSelectionRange(f.value.length, f.value.length); } }, 0); } }),
        h("button", { type: "button", class: "ghost small", onclick: () => { probs.filter((p) => p.reference).forEach((p) => form.problems.add(p.id)); render(); } }, "Select shown (judged)"),
        h("button", { type: "button", class: "ghost small", onclick: () => { form.problems.clear(); render(); } }, "None")),
      pbox, h("p", { class: "hint" }, "◉ = 'saw the evidence' can be measured on this problem. Faded = no reference answer (not judged).")));

    card.append(h("div", { class: "sim-row" },
      h("label", { class: "sim-field small" }, h("span", {}, "Runs per version and problem"),
        h("input", { type: "number", min: 1, max: status.limits.repeats, value: form.repeats, oninput: (e) => { form.repeats = +e.target.value || 1; updEst(); } })),
      h("label", { class: "sim-field small" }, h("span", {}, "Parallel slots"),
        h("input", { type: "number", min: 1, max: status.limits.slots, value: form.slots, oninput: (e) => { form.slots = +e.target.value || 1; updEst(); } })),
      h("label", { class: "sim-field" }, h("span", {}, "Model (agent and judge)"),
        h("input", { value: form.model, oninput: (e) => { form.model = e.target.value; } }))));
    card.append(h("p", { class: "sim-est", id: "sim-est" }, estText(est)));
    const go = h("button", { type: "button", class: "primary", disabled: !status.ready || !!status.running || !form.problems.size,
      onclick: startBatch }, "Start batch");
    card.append(h("div", { class: "sim-row" }, go,
      status.running ? h("span", { class: "hint" }, `Batch ${status.running} is running; one at a time.`) : null,
      formMsg ? h("span", { class: "sim-msg" }, formMsg) : null));
    return card;
  }
  function estimate() {
    const runs = form.problems.size * form.arms.length * form.repeats;
    const hours = runs * status.per_run_min_slot / Math.max(1, form.slots) / 60;
    return { runs, hours, usd: runs * status.usd_per_run };
  }
  const estText = (e) => (e.runs ? `${e.runs} runs · about ${e.hours < 1 ? `${Math.round(e.hours * 60)} min` : `${e.hours.toFixed(1)} h`} · about $${e.usd.toFixed(2)} in model calls`
    + (e.runs > status.limits.runs ? ` — more than the limit of ${status.limits.runs}` : "") : "Pick problems to see the size and time.");
  function updEst() { const el = document.getElementById("sim-est"); if (el) el.textContent = estText(estimate()); }
  async function startBatch() {
    formMsg = "";
    try {
      const r = await post("/api/sim/start", { name: form.name, agent_dir: form.agent, repeats: form.repeats, slots: form.slots, model: form.model,
        created_by: me(), problems: [...form.problems], arms: form.arms.map((a) => ({ label: a.label.trim(), switches: [...a.switches] })) });
      openId = r.id; pref.set("lab_sim_open", openId); baseArm = ""; expanded = new Set();
      await load();
    } catch (e) { formMsg = e.message; render(); }
  }

  // ---- batch list ----------------------------------------------------------
  const STATE = { running: "running", starting: "starting", done: "done", stopped: "stopped", interrupted: "interrupted", failed: "failed" };
  function jobsCard() {
    const card = h("section", { class: "card sim-jobs" }, h("h2", {}, "Batches"));
    if (!jobs.length) { card.append(h("p", { class: "hint" }, "No batch yet.")); return card; }
    jobs.forEach((j) => {
      const frac = j.planned ? Math.min(1, j.judged / j.planned) : 0;
      card.append(h("button", { type: "button", class: `sim-job ${j.id === openId ? "open" : ""}`,
        onclick: async () => { openId = j.id; pref.set("lab_sim_open", j.id); baseArm = ""; expanded = new Set(); await loadJob(); window.scrollTo({ top: 0, behavior: "smooth" }); } },
        h("div", { class: "sim-job-top" }, h("span", { class: "sim-job-name" }, j.name || j.id),
          h("span", { class: `pill sim-st-${j.state}` }, j.stopping ? "stopping" : (STATE[j.state] || j.state))),
        h("div", { class: "sim-bar" }, h("span", { style: `width:${(100 * frac).toFixed(1)}%` })),
        h("div", { class: "hint" }, `${j.judged}/${j.planned} judged · ${j.arms.join(" vs ")} · ${j.problems} problems × ${j.repeats} · ${(j.agent_dir || "").replace("agent/", "")}`
          + (j.created_by ? ` · ${j.created_by}` : ""))));
    });
    return card;
  }

  // ---- results -------------------------------------------------------------
  function resultView() {
    const j = openJob, rep = j.report, spec = j.spec, prog = j.progress;
    const wrap = h("section", { class: "sim-result" });
    const live = ["running", "starting"].includes(prog.state);
    const frac = prog.planned ? Math.min(1, (prog.judged || 0) / prog.planned) : 0;
    wrap.append(h("div", { class: "card sim-rhead" },
      h("div", { class: "sim-title" }, h("h2", {}, spec.name || j.id),
        h("span", { class: `pill sim-st-${prog.state}` }, prog.stopping ? "stopping" : prog.state),
        h("span", { class: "sim-flag" }, "Screening, not a result")),
      h("p", { class: "hint" }, `${(spec.agent_dir || "").replace("agent/", "")} · ${spec.model} · ${spec.problems.length} problems × ${spec.repeats} runs per version · started ${(spec.created || "").replace("T", " ").replace("Z", " UTC")}`),
      h("div", { class: "sim-bar big" }, h("span", { style: `width:${(100 * frac).toFixed(1)}%` })),
      h("p", { class: "hint" }, `${prog.judged || 0} of ${prog.planned || "?"} runs judged`
        + (prog.failed_attempts ? ` · ${prog.failed_attempts} runs ended in a model failure and were re-run` : "")
        + (prog.given_up ? ` · ${prog.given_up} runs given up` : "")),
      h("div", { class: "sim-row" },
        live ? h("button", { type: "button", class: "secondary small", onclick: async () => { await post(`/api/sim/job/${j.id}/stop`); await load(); } }, "Stop after current runs") : null,
        live ? h("button", { type: "button", class: "ghost small", onclick: async () => { if (confirm("Stop now? Runs in progress are lost.")) { await post(`/api/sim/job/${j.id}/stop?now=true`); await load(); } } }, "Stop now") : null,
        h("a", { class: "small", href: `/api/sim/job/${j.id}?format=md${baseArm ? `&base=${encodeURIComponent(baseArm)}` : ""}` }, "Download report (.md)"),
        h("a", { class: "small", href: `/api/sim/job/${j.id}?format=csv` }, "Download table (.csv)"),
        spec.arms.length > 2 ? h("label", { class: "sim-inline" }, "Compare with ",
          h("select", { onchange: async (e) => { baseArm = e.target.value; await loadJob(); } },
            spec.arms.map((a) => h("option", { value: a.label, selected: a.label === rep.base }, a.label)))) : null,
        h("button", { type: "button", class: "ghost small", onclick: () => { openId = ""; openJob = null; pref.set("lab_sim_open", ""); render(); } }, "Close"))));

    if (!rep.judged_total) {
      wrap.append(h("div", { class: "card" }, h("p", { class: "hint" }, live ? "Waiting for the first judged runs (each process first restores its snapshot, about 4 minutes)." : "No judged runs.")),
        logBox(j.log));
      return wrap;
    }
    // per-version tiles
    wrap.append(h("div", { class: "sim-kpis" }, rep.arms.map((a) => h("div", { class: `card sim-kpi ${a.arm === rep.base ? "is-base" : ""}` },
      h("div", { class: "sim-kpi-name" }, a.arm, a.arm === rep.base ? h("span", { class: "chip" }, "base") : null),
      h("div", { class: "sim-kpi-big", style: `color:${rateInk(a.rate)}` }, pct(a.rate)),
      h("div", { class: "hint" }, `diagnosis passes ${a.passes}/${a.n} · 95% CI ${pct(a.lo)}–${pct(a.hi)}`),
      h("div", { class: "sim-kpi-meta" },
        h("span", { title: "Share of runs whose reads reached the fault line (problems with an evidence marker only)" }, `saw evidence ${pct(a.saw_macro)}`),
        h("span", { title: "Reads the replay could not answer (limit 10%)", class: a.na_rate > 0.1 ? "warn" : "" }, `unanswered reads ${pct(a.na_rate, 1)}`),
        h("span", {}, a.tokens ? `${Math.round(a.tokens / 1000)}k tokens/run` : ""),
        a.no_submit ? h("span", { class: "warn" }, `${a.no_submit} no submit`) : null)))));

    // verdicts + forest plots
    rep.comparisons.forEach((c) => wrap.append(verdictCard(c)));

    // heatmap table
    wrap.append(heatmap(rep, spec));
    if (rep.min_clear_gap) wrap.append(h("p", { class: "hint sim-note" },
      `How to read one problem: with ${rep.typical_n} runs per version, a single problem needs a gap of at least ${rep.min_clear_gap} of ${rep.typical_n} `
      + "(for example 0 against " + rep.min_clear_gap + ") to be clear on its own (Fisher p < 0.05). The mean over problems is the better signal."));
    if (rep.warnings.length) wrap.append(h("div", { class: "card sim-warn" }, h("h3", {}, "Read with care"),
      h("ul", {}, rep.warnings.map((w) => h("li", {}, w.text)))));
    wrap.append(logBox(j.log));
    return wrap;
  }

  function verdictCard(c) {
    const card = h("div", { class: `card sim-verdict tone-${c.tone}` });
    card.append(h("div", { class: "sim-v-top" },
      h("div", {},
        h("div", { class: "sim-v-title" }, `${c.arm} against ${c.base}`),
        h("div", { class: "sim-v-text" }, c.verdict)),
      h("div", { class: "sim-v-num" },
        h("div", { class: "sim-v-big" }, c.mean_diff == null ? "—" : `${pts(c.mean_diff)} pts`),
        h("div", { class: "hint" }, c.lo == null ? "" : `95% CI ${pts(c.lo)} to ${pts(c.hi)}`))));
    card.append(h("div", { class: "sim-v-facts" },
      h("span", { class: "chip" }, `better on ${c.up}`), h("span", { class: "chip" }, `worse on ${c.down}`), h("span", { class: "chip" }, `equal on ${c.same}`),
      h("span", { class: "chip", title: "Problems whose own difference is clear (Fisher p < 0.05)" }, `clear alone: ${c.clear_up} up, ${c.clear_down} down`),
      h("span", { class: "chip", title: "Exact sign test on problems better against worse" }, `sign test p = ${c.sign_p.toFixed(3)}`),
      c.saw_mean_diff != null ? h("span", { class: "chip", title: "Mean difference in how often the runs read the fault line" }, `saw evidence ${pts(c.saw_mean_diff)} pts`) : null));
    card.append(forest(c));
    card.append(h("p", { class: "hint" }, "Mean of per-problem differences in diagnosis pass rate (each problem counts once); interval from 2,000 bootstrap resamples of the problems. "
      + "Each row: that problem's difference with a 95% interval (Newcombe). Filled dot = clear on its own."));
    return card;
  }

  function forest(c) {
    const rows = [...c.per_problem].sort((a, b) => b.diff - a.diff);
    const W = 820, L = 230, R = 120, rowH = 22, top = 26, H = top + rowH * (rows.length + 1) + 22;
    const x = (v) => L + ((v + 1) / 2) * (W - L - R);
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "sim-forest", role: "img", "aria-label": `Per-problem differences, ${c.arm} against ${c.base}` });
    [-1, -0.5, 0, 0.5, 1].forEach((t) => {
      s.append(svg("line", { x1: x(t), x2: x(t), y1: top - 6, y2: H - 20, class: t === 0 ? "zero" : "grid" }));
      s.append(svg("text", { x: x(t), y: H - 6, "text-anchor": "middle", class: "tick" }, `${t > 0 ? "+" : ""}${t * 100}`));
    });
    s.append(svg("text", { x: x(-1), y: 14, class: "tick" }, `← ${c.base} better`));
    s.append(svg("text", { x: x(1), y: 14, "text-anchor": "end", class: "tick" }, `${c.arm} better →`));
    rows.forEach((r, i) => {
      const y = top + rowH * i + rowH / 2;
      const cls = r.diff > 1e-9 ? "up" : r.diff < -1e-9 ? "down" : "flat";
      s.append(svg("text", { x: L - 10, y: y + 4, "text-anchor": "end", class: "lab" }, shortP(r.problem)));
      s.append(svg("line", { x1: x(Math.max(-1, r.lo)), x2: x(Math.min(1, r.hi)), y1: y, y2: y, class: `ci ${cls}` }));
      s.append(svg("circle", { cx: x(r.diff), cy: y, r: 5, class: `dot ${cls} ${r.clear ? "clear" : ""}` },
        svg("title", {}, `${r.problem}: ${r.arm_k}/${r.arm_n} against ${r.base_k}/${r.base_n} (${pts(r.diff)} pts, p = ${r.p.toFixed(3)})`)));
      s.append(svg("text", { x: W - R + 8, y: y + 4, class: "val" }, `${r.arm_k}/${r.arm_n} · ${r.base_k}/${r.base_n}`));
    });
    if (c.mean_diff != null) {
      const y = top + rowH * rows.length + rowH / 2;
      s.append(svg("line", { x1: 8, x2: W - 8, y1: y - rowH / 2, y2: y - rowH / 2, class: "grid" }));
      s.append(svg("text", { x: L - 10, y: y + 4, "text-anchor": "end", class: "lab strong" }, "mean over problems"));
      if (c.lo != null) s.append(svg("line", { x1: x(c.lo), x2: x(c.hi), y1: y, y2: y, class: "ci mean" }));
      s.append(svg("rect", { x: x(c.mean_diff) - 6, y: y - 6, width: 12, height: 12, class: `mean ${c.tone}`, transform: `rotate(45 ${x(c.mean_diff)} ${y})` }));
    }
    return h("div", { class: "sim-forest-wrap" }, s);
  }

  function heatmap(rep, spec) {
    const arms = spec.arms.map((a) => a.label);
    const cell = Object.fromEntries(rep.cells.map((c) => [`${c.problem}|${c.arm}`, c]));
    const diffs = Object.fromEntries(rep.comparisons.map((c) => [c.arm, Object.fromEntries(c.per_problem.map((x) => [x.problem, x]))]));
    const order = [...spec.problems].sort((a, b) => {
      const c0 = rep.comparisons[0]; if (!c0) return a.localeCompare(b);
      return ((diffs[c0.arm][b] || {}).diff ?? -9) - ((diffs[c0.arm][a] || {}).diff ?? -9);
    });
    const tbl = h("table", { class: "sim-heat" });
    tbl.append(h("thead", {}, h("tr", {}, h("th", {}, "Problem"), arms.map((a) => h("th", {}, a, a === rep.base ? " (base)" : "")),
      rep.comparisons.map((c) => h("th", { class: "num" }, `${c.arm} − ${c.base}`)))));
    const body = h("tbody");
    order.forEach((p) => {
      const tr = h("tr", { class: "sim-hrow", tabindex: 0, title: "Open the runs of this problem",
        onclick: () => { expanded.has(p) ? expanded.delete(p) : expanded.add(p); render(); },
        onkeydown: (e) => { if (e.key === "Enter") { expanded.has(p) ? expanded.delete(p) : expanded.add(p); render(); } } },
        h("td", { class: "sim-pname" }, expanded.has(p) ? "▾ " : "▸ ", shortP(p)));
      arms.forEach((a) => {
        const c = cell[`${p}|${a}`];
        tr.append(c ? h("td", { class: "sim-c", style: `background:${rateBg(c.rate)}`, title: `${c.passes}/${c.n} pass · 95% CI ${pct(c.lo)}–${pct(c.hi)}`
            + (c.saw != null ? ` · saw the evidence ${c.saw}/${c.saw_n}` : "") + ` · unanswered reads ${pct(c.na_rate, 1)}` },
          h("div", { class: "sim-c-main", style: `color:${rateInk(c.rate)}` }, c.n ? `${c.passes}/${c.n}` : "—"),
          h("div", { class: "sim-c-sub" }, c.saw != null ? `saw ${c.saw}/${c.saw_n}` : "", c.na_rate > 0.1 ? h("span", { class: "warn" }, " ⚠ gaps") : null))
          : h("td", { class: "sim-c empty" }, "…"));
      });
      rep.comparisons.forEach((c) => {
        const d = diffs[c.arm][p];
        tr.append(h("td", { class: `num sim-d ${d ? (d.diff > 0 ? "up" : d.diff < 0 ? "down" : "") : ""}` },
          d ? [h("b", {}, pts(d.diff)), d.clear ? h("span", { class: "sim-star", title: "clear on its own (p < 0.05)" }, " ●") : null] : "—"));
      });
      body.append(tr);
      if (expanded.has(p)) {
        const det = h("td", { colspan: 1 + arms.length + rep.comparisons.length, class: "sim-detail" });
        det.append(h("div", { class: "sim-detail-grid" }, arms.map((a) => {
          const c = cell[`${p}|${a}`];
          return h("div", {}, h("h4", {}, a), !c ? h("p", { class: "hint" }, "no runs yet")
            : h("ol", { class: "sim-runs" }, c.runs_list.map((r) => h("li", { class: r.pass === true ? "ok" : r.pass === false ? "bad" : "" },
              h("span", { class: "sim-mark" }, r.pass === true ? "✓" : r.pass === false ? "✗" : "?"),
              r.saw === true ? h("span", { class: "chip sim-ok", title: "read the fault line" }, "saw") : r.saw === false ? h("span", { class: "chip" }, "did not see") : null,
              h("span", { class: "sim-diag" }, r.diagnosis || `(no diagnosis: ${r.termination || "?"})`)))));
        })));
        body.append(h("tr", {}, det));
      }
    });
    tbl.append(body);
    return h("div", { class: "card" }, h("h3", { class: "sim-h3" }, "Diagnosis passes per problem"),
      h("p", { class: "hint" }, "Cell = passes of judged runs; colour from red (0%) to green (100%); 'saw' = runs that read the fault line. Click a problem to read its diagnoses."),
      h("div", { class: "results-table-wrap sim-heat-wrap" }, tbl));
  }

  function logBox(lines) {
    return h("details", { class: "card sim-log" }, h("summary", {}, "Batch log"), h("pre", {}, (lines || []).join("\n") || "(empty)"));
  }

  TAB_LOADERS.sim = load;
  // the badge shows a running batch even before the tab is opened
  jsonGet("/api/sim/jobs").then((r) => { jobs = r.jobs || []; schedule(); }).catch(() => {});
})();
