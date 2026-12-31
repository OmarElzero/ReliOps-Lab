const logEl = document.getElementById("log");
const fbStatusEl = document.getElementById("fb-status");
const runByEl = document.getElementById("run-by");

function appendLog(line) {
  logEl.textContent += line;
  logEl.scrollTop = logEl.scrollHeight;
}

function setFbStatus(text) {
  fbStatusEl.textContent = "Firebase: " + text;
  fbStatusEl.title = "Firebase: " + text;   // the pill truncates long messages; the tooltip has them whole
  fbStatusEl.className = "pill" + (text.startsWith("connected") ? " ok" : /failed|error/i.test(text) ? " warn" : "");
}

// "Your name" is a per-viewer convenience, not an identity: just labels Firestore rows so a
// shared-key team can tell whose run is whose. Kept in this browser's localStorage only — never
// sent anywhere except as the plain "run_by" field on /api/run.
try {
  runByEl.value = localStorage.getItem("reliops_lab_run_by") || "";
} catch (e) { /* private window or blocked storage — just start blank */ }
runByEl.addEventListener("change", () => {
  try { localStorage.setItem("reliops_lab_run_by", runByEl.value.trim()); } catch (e) { /* ignore */ }
});

// The config label and run class are also per-viewer conveniences (remembered between sessions).
const configLabelEl = document.getElementById("config-label");
const runClassEl = document.getElementById("run-class");
try {
  configLabelEl.value = localStorage.getItem("reliops_lab_config_label") || "";
  runClassEl.value = localStorage.getItem("reliops_lab_run_class") || "exploration";
} catch (e) { /* ignore */ }
configLabelEl.addEventListener("change", () => {
  try { localStorage.setItem("reliops_lab_config_label", configLabelEl.value.trim()); } catch (e) { /* ignore */ }
});
runClassEl.addEventListener("change", () => {
  try { localStorage.setItem("reliops_lab_run_class", runClassEl.value); } catch (e) { /* ignore */ }
});

let CONFIG = null;

async function loadConfig() {
  const res = await fetch("/api/config");
  CONFIG = await res.json();

  const agentSel = document.getElementById("agent");
  agentSel.innerHTML = "";
  CONFIG.agents.forEach((a, i) => {
    const opt = document.createElement("option");
    opt.value = i;
    opt.textContent = a.label;
    agentSel.appendChild(opt);
  });
  renderAgentDesc();
  renderVariantPicker();

  const presets = document.getElementById("model-presets");
  presets.innerHTML = "";
  CONFIG.model_presets.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m;
    presets.appendChild(opt);
  });

  const setSel = document.getElementById("problem-set");
  setSel.innerHTML = "";
  CONFIG.problem_sets.forEach((s, i) => {
    const opt = document.createElement("option");
    opt.value = i;
    opt.textContent = s.label;
    setSel.appendChild(opt);
  });
  renderProblemSet();

  renderKeyStatus();

  setFbStatus(CONFIG.firebase_status);
  appendLog(`\n[Firebase: ${CONFIG.firebase_status}]\n`);
  _lastFbStatus = CONFIG.firebase_status;
  document.getElementById("reliops-dir-hint").textContent =
    "ReliOps clone: " + CONFIG.reliops_dir + " (created automatically on first Setup run)";
}

// Firebase has no "Connect" step any more — this project's own .env is the only source (see
// firebase_sync.py / runner.lab_env_path()). Poll its status periodically so saving a key there
// is picked up on its own within a few seconds, with no page reload needed.
let _lastFbStatus = null;
async function pollFirebaseStatus() {
  try {
    const res = await fetch("/api/firebase-status");
    const data = await res.json();
    setFbStatus(data.status);
    if (data.status !== _lastFbStatus) {
      appendLog(`\n[Firebase: ${data.status}]\n`);
      _lastFbStatus = data.status;
    }
  } catch (e) { /* server not up yet, or a blip — next poll will retry */ }
}
setInterval(pollFirebaseStatus, 10000);

function renderAgentDesc() {
  const agent = selectedAgent();
  document.getElementById("agent-desc").textContent = agent && agent.desc ? agent.desc : "";
}

// ---- Variant picker (Run tab): a ready-made agent + switches, the same list the queue uses ----------
// Choosing one sets the agent dropdown and the config label and remembers the switches, which are sent
// as agent_switches on /api/run. Touching the agent dropdown afterwards goes back to "custom" (no switches).
let VARIANT_SWITCHES = [];

function variantAgentIndex(v) {
  return CONFIG.agents.findIndex((a) => a.id === v.agent_id && (a.action_space || "") === (v.action_space || ""));
}

function renderVariantPicker() {
  const sel = document.getElementById("variant");
  if (!sel) return;
  sel.innerHTML = "";
  const custom = document.createElement("option");
  custom.value = "";
  custom.textContent = "Custom — use the agent below, no switches";
  sel.appendChild(custom);
  let group = null, og = null;
  (CONFIG.variant_presets || []).forEach((v) => {
    if (v.group !== group) {
      group = v.group;
      og = document.createElement("optgroup");
      og.label = group;
      sel.appendChild(og);
    }
    const opt = document.createElement("option");
    opt.value = v.id;
    opt.textContent = v.id;
    if (v.needs_notes || variantAgentIndex(v) < 0) {
      opt.disabled = true;
      opt.textContent = v.id + (v.needs_notes ? " (needs the reviewed Kubernetes notes)" : " (agent not available)");
    }
    og.appendChild(opt);
  });
  sel.value = "";
  VARIANT_SWITCHES = [];
  renderVariantDesc();
}

function renderVariantDesc() {
  const el = document.getElementById("variant-desc");
  if (!el) return;
  const v = (CONFIG.variant_presets || []).find((x) => x.id === document.getElementById("variant").value);
  el.textContent = v
    ? `${v.help}. Switches on: ${v.switches.length ? v.switches.join(", ") : "none"}. The agent and the config label are set for you.`
    : "Pick a ready-made variant to set the agent, its switches and the config label in one go.";
}

document.getElementById("variant").addEventListener("change", () => {
  const v = (CONFIG.variant_presets || []).find((x) => x.id === document.getElementById("variant").value);
  if (!v) { VARIANT_SWITCHES = []; renderVariantDesc(); return; }
  const i = variantAgentIndex(v);
  if (i < 0) return;
  document.getElementById("agent").value = String(i);
  document.getElementById("config-label").value = v.id;
  VARIANT_SWITCHES = v.switches.slice();
  renderAgentDesc();
  renderVariantDesc();
});

function selectedProvider() {
  const sel = document.getElementById("key-provider").value;
  if (sel === "__custom__") {
    return document.getElementById("key-provider-custom").value.trim().toUpperCase();
  }
  return sel;
}

function renderKeyStatus() {
  const isCustom = document.getElementById("key-provider").value === "__custom__";
  document.getElementById("key-provider-custom").hidden = !isCustom;
  const provider = selectedProvider();
  const statusEl = document.getElementById("key-status");
  const customSaved = CONFIG && CONFIG.custom_saved_keys ? CONFIG.custom_saved_keys : [];

  if (isCustom && !provider) {
    statusEl.textContent = customSaved.length
      ? `Type the env var name this key should be saved under. Already saved: ${customSaved.join(", ")}.`
      : "Type the env var name this key should be saved under.";
    return;
  }
  const saved = (CONFIG && CONFIG.saved_providers && CONFIG.saved_providers[provider]) || customSaved.includes(provider);
  statusEl.textContent = saved
    ? `${provider} already has a key saved — Save overwrites it.`
    : `${provider} has no key saved yet.`;
}

function renderProblemSet() {
  const idx = Number(document.getElementById("problem-set").value);
  const set = CONFIG.problem_sets[idx];
  const groupsEl = document.getElementById("problem-groups");
  const customWrap = document.getElementById("custom-problem-wrap");
  const toolbar = document.querySelector(".problem-toolbar");
  groupsEl.innerHTML = "";

  if (set.id === "custom") {
    customWrap.style.display = "block";
    groupsEl.style.display = "none";
    toolbar.style.display = "none";
    return;
  }
  customWrap.style.display = "none";
  groupsEl.style.display = "block";
  toolbar.style.display = "flex";

  // Group by category, in first-seen order, numbered by the set's own `n` (testing order).
  const byCategory = new Map();
  set.problems.forEach((p) => {
    if (!byCategory.has(p.category)) byCategory.set(p.category, []);
    byCategory.get(p.category).push(p);
  });

  byCategory.forEach((problems, category) => {
    const fieldset = document.createElement("fieldset");
    fieldset.className = "problem-group";
    const legend = document.createElement("legend");
    legend.textContent = `${category} (${problems.length})`;
    fieldset.appendChild(legend);

    problems.forEach((p) => {
      const label = document.createElement("label");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = p.id;
      cb.checked = true;
      label.appendChild(cb);
      const n = document.createElement("span");
      n.className = "problem-n";
      n.textContent = p.n;
      label.appendChild(n);
      label.appendChild(document.createTextNode(p.id));
      if (p.difficulty) {
        const diff = document.createElement("span");
        diff.className = "problem-diff diff-" + p.difficulty;
        diff.textContent = p.difficulty;
        label.appendChild(diff);
      }
      fieldset.appendChild(label);
    });
    groupsEl.appendChild(fieldset);
  });
}

function selectedAgent() {
  return CONFIG.agents[Number(document.getElementById("agent").value)];
}

function selectedProblems() {
  const idx = Number(document.getElementById("problem-set").value);
  const set = CONFIG.problem_sets[idx];
  if (set.id === "custom") {
    const v = document.getElementById("custom-problem").value.trim();
    return v ? [v] : [];
  }
  return Array.from(document.querySelectorAll("#problem-groups input:checked")).map((cb) => cb.value);
}

function streamFrom(url, onLine) {
  return new Promise((resolve) => {
    const es = new EventSource(url);
    es.onmessage = (ev) => {
      if (ev.data === "[[DONE]]") {
        es.close();
        resolve();
        return;
      }
      const line = JSON.parse(ev.data);
      appendLog(line);
      if (onLine) onLine(line);
    };
    es.onerror = () => {
      appendLog("\n[stream ended or connection lost]\n");
      es.close();
      resolve();
    };
  });
}

function fmtElapsed(ms) {
  const totalSec = Math.floor(ms / 1000);
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function chunk(arr, size) {
  if (!size || size <= 0 || size >= arr.length) return [arr];
  const out = [];
  for (let i = 0; i < arr.length; i += size) out.push(arr.slice(i, i + size));
  return out;
}

document.getElementById("problem-set").addEventListener("change", renderProblemSet);
document.getElementById("agent").addEventListener("change", () => {
  // picking the agent by hand leaves the ready-made variant: its switches no longer apply
  if (VARIANT_SWITCHES.length || document.getElementById("variant").value) {
    document.getElementById("variant").value = "";
    VARIANT_SWITCHES = [];
    renderVariantDesc();
  }
  renderAgentDesc();
});
document.getElementById("key-provider").addEventListener("change", renderKeyStatus);
document.getElementById("key-provider-custom").addEventListener("input", renderKeyStatus);

document.getElementById("select-all").addEventListener("click", () => {
  document.querySelectorAll("#problem-groups input[type=checkbox]").forEach((cb) => (cb.checked = true));
});
document.getElementById("select-none").addEventListener("click", () => {
  document.querySelectorAll("#problem-groups input[type=checkbox]").forEach((cb) => (cb.checked = false));
});

document.getElementById("run-doctor").addEventListener("click", async () => {
  const verdictEl = document.getElementById("doctor-verdict");
  const detailsEl = document.getElementById("doctor-details");
  const notesEl = document.getElementById("doctor-notes");
  verdictEl.textContent = "checking…";
  verdictEl.className = "pill";
  const res = await fetch("/api/doctor");
  const d = await res.json();

  verdictEl.textContent = d.verdict;
  verdictEl.className = "pill" + (/blocked/.test(d.verdict) ? " warn" : /struggle/.test(d.verdict) ? " warn" : " ok");

  detailsEl.hidden = false;
  detailsEl.innerHTML = "";
  const rows = [
    ["CPU cores", d.cpu_cores ?? "unknown"],
    ["RAM", d.ram_gb != null ? d.ram_gb + " GB" : "unknown"],
    ["Free disk", d.disk_free_gb != null ? d.disk_free_gb + " GB" : "unknown"],
    ["Docker", d.docker_running ? "running" : "not running"],
    ["kubectl", d.tools.kubectl || "missing"],
    ["helm", d.tools.helm || "missing"],
    ["kind", d.tools.kind || "missing"],
    ["uv", d.tools.uv || "missing"],
  ];
  rows.forEach(([label, value]) => {
    const dt = document.createElement("div");
    dt.className = "doctor-k";
    dt.textContent = label;
    const dd = document.createElement("div");
    dd.className = "doctor-v";
    dd.textContent = value;
    detailsEl.appendChild(dt);
    detailsEl.appendChild(dd);
  });

  notesEl.innerHTML = "";
  (d.notes || []).forEach((n) => {
    const li = document.createElement("li");
    li.textContent = n;
    notesEl.appendChild(li);
  });

  appendLog(`\n[machine check: ${d.verdict}]\n`);
});

document.getElementById("save-key").addEventListener("click", async () => {
  const isCustom = document.getElementById("key-provider").value === "__custom__";
  const provider = selectedProvider();
  const value = document.getElementById("key-value").value.trim();
  if (!provider) {
    appendLog("\n[pick a provider, or type a name in the Custom… field, first]\n");
    return;
  }
  if (!value) return;
  const res = await fetch("/api/key", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider, value }),
  });
  const data = await res.json();
  document.getElementById("key-value").value = "";
  if (data.ok) {
    appendLog(`\n[${data.message}]\n`);
    if (CONFIG) {
      if (isCustom) {
        CONFIG.custom_saved_keys = CONFIG.custom_saved_keys || [];
        if (!CONFIG.custom_saved_keys.includes(provider)) CONFIG.custom_saved_keys.push(provider);
      } else {
        CONFIG.saved_providers = CONFIG.saved_providers || {};
        CONFIG.saved_providers[provider] = true;
      }
      renderKeyStatus();
    }
  } else {
    appendLog(`\n[ERROR: ${data.message}]\n`);
  }
});

document.getElementById("run-setup").addEventListener("click", () => {
  appendLog("\n[starting setup — clone + patches + cluster build; first run can take ~10 min]\n");
  streamFrom("/api/setup");
});

document.getElementById("run-demo").addEventListener("click", () => {
  appendLog("\n[starting demo mode — simulated output, no cluster needed]\n");
  streamFrom("/api/demo");
});

// ---- Code branch: which branch of ReliOps this machine runs (backend/branches.py) ----------------------
let PICKED_BRANCH = null;   // what the person chose in the list; a refresh still in flight must not undo it

async function loadBranches(fetchRemote) {
  const select = document.getElementById("branch-select");
  const status = document.getElementById("branch-status");
  const pill = document.getElementById("branch-pill");
  if (fetchRemote) status.textContent = "asking GitHub for the branches…";
  let data;
  try {
    data = await (await fetch("/api/branches?fetch=" + (fetchRemote ? "true" : "false"))).json();
  } catch (e) {
    status.textContent = "could not read the branch list";
    return;
  }
  select.innerHTML = "";
  data.branches.forEach((b) => {
    const opt = document.createElement("option");
    opt.value = b.name;
    const distance = b.name === "main" ? "" : ` · ${b.ahead_of_main} ahead, ${b.behind_main} behind main`;
    opt.textContent = `${b.name} · ${b.date} · ${b.author}${distance}`;
    select.appendChild(opt);
  });
  const stillThere = data.branches.some((b) => b.name === PICKED_BRANCH);
  select.value = stillThere ? PICKED_BRANCH : data.checked_out || data.chosen;
  pill.textContent = "branch: " + (data.checked_out || data.chosen);
  status.textContent = data.error
    || (data.checked_out ? `this machine runs ${data.checked_out} at ${data.commit}` : "");
}

async function useBranch() {
  const branch = document.getElementById("branch-select").value;
  if (!branch) return;
  const button = document.getElementById("branch-use");
  button.disabled = true;
  try {
    const res = await fetch("/api/branches/switch", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ branch }),
    });
    const data = await res.json();
    if (!res.ok) {
      alert(data.error || "could not switch");
      return;
    }
    appendLog(`\n[switching this machine to ${branch}]\n`);
    await streamFrom("/api/job/stream?offset=0");
    CONFIG.agent_switches = (await (await fetch("/api/config")).json()).agent_switches;
    PICKED_BRANCH = null;
    await loadBranches(false);
  } finally {
    button.disabled = false;
  }
}

document.getElementById("branch-select").addEventListener("change", (e) => { PICKED_BRANCH = e.target.value; });
document.getElementById("branch-refresh").addEventListener("click", () => loadBranches(true));
document.getElementById("branch-use").addEventListener("click", useBranch);
document.getElementById("branch-pill").addEventListener("click", () => {
  showTab("run");
  loadBranches(true);
});
loadBranches(false);

// Set by the Stop button, read by the run-test loop below. A plain module-level flag is enough:
// this GUI only ever drives one run at a time from one browser tab.
let stopRequested = false;

document.getElementById("stop-test").addEventListener("click", async () => {
  stopRequested = true;
  const stopBtn = document.getElementById("stop-test");
  stopBtn.disabled = true;
  stopBtn.textContent = "stopping after current problem…";
  appendLog("\n[stop requested — letting the current problem finish and recording its result, then stopping]\n");
  try {
    await fetch("/api/stop", { method: "POST" });
  } catch (e) { /* server not reachable — nothing more to do here */ }
});

document.getElementById("run-test").addEventListener("click", async () => {
  const agent = selectedAgent();
  const model = document.getElementById("model").value.trim();
  const judgeModel = document.getElementById("judge-model").value.trim();
  const problems = selectedProblems();
  const forceBuild = document.getElementById("force-build").checked;
  const runBy = runByEl.value.trim();
  const batchSize = Number(document.getElementById("batch-size").value) || 0;
  const repeatN = Math.max(1, Number(document.getElementById("repeat-n").value) || 1);

  if (!problems.length) {
    appendLog("\n[pick at least one problem first]\n");
    return;
  }

  const batches = chunk(problems, batchSize);
  const runButton = document.getElementById("run-test");
  const stopButton = document.getElementById("stop-test");
  runButton.disabled = true;
  runButton.textContent = "Running…";
  stopButton.disabled = false;
  stopButton.textContent = "Stop after current";
  stopRequested = false;

  // One row per problem (not one bar for the whole run) — a problem can take 30+ minutes, and a
  // single aggregate percentage can't tell "the whole run is stuck" apart from "problem #7 is
  // just slow". Each row tracks its own repeat count via runner.stream_campaign()'s per-run
  // "===== [i/N] problem=... repeat=r/R =====" banner and "recorded result for ..." line.
  const progressWrap = document.getElementById("progress-wrap");
  const summaryEl = document.getElementById("progress-summary");
  const rowsEl = document.getElementById("progress-rows");
  progressWrap.hidden = false;
  rowsEl.innerHTML = "";
  const rows = new Map();
  problems.forEach((p) => {
    const row = document.createElement("div");
    row.className = "progress-row";
    row.innerHTML = '<span class="p-dot"></span><span class="p-name"></span>'
      + '<span class="p-state">queued</span><span class="p-time"></span>';
    row.querySelector(".p-name").textContent = p;
    rowsEl.appendChild(row);
    rows.set(p, {
      el: row,
      stateEl: row.querySelector(".p-state"),
      timeEl: row.querySelector(".p-time"),
      startedAt: null,
      completed: 0,
    });
  });

  let totalCompleted = 0;
  const totalRuns = problems.length * repeatN;
  const updateSummary = () => { summaryEl.textContent = `${totalCompleted} of ${totalRuns} run(s) done`; };
  updateSummary();

  const tickInterval = setInterval(() => {
    rows.forEach((r) => {
      if (r.startedAt) r.timeEl.textContent = fmtElapsed(Date.now() - r.startedAt);
    });
  }, 1000);

  const startedRe = /\[(\d+)\/(\d+)\] problem=(\S+)(?: repeat=(\d+)\/(\d+))?/;
  const doneRe = /recorded result for (\S+): (parsed row found|no row parsed[^(]*)/;
  const onLine = (line) => {
    const started = startedRe.exec(line);
    if (started) {
      const [, , , problem, rep, repTotal] = started;
      const r = rows.get(problem);
      if (r) {
        r.el.className = "progress-row running";
        r.startedAt = Date.now();
        r.stateEl.textContent = rep ? `running ${rep}/${repTotal}` : "running";
      }
      return;
    }
    const done = doneRe.exec(line);
    if (done) {
      const [, problem, note] = done;
      const r = rows.get(problem);
      totalCompleted += 1;
      updateSummary();
      if (!r) return;
      r.completed += 1;
      r.startedAt = null;
      const ok = note.startsWith("parsed row found");
      if (r.completed >= repeatN) {
        r.el.className = "progress-row " + (ok ? "done" : "failed");
        r.stateEl.textContent = repeatN > 1 ? `done ${r.completed}/${repeatN}` : (ok ? "done" : "no row parsed");
        r.timeEl.textContent = "";
      } else {
        r.stateEl.textContent = `done ${r.completed}/${repeatN} — next…`;
      }
    }
  };

  for (let i = 0; i < batches.length; i++) {
    const batch = batches[i];
    const params = new URLSearchParams({
      agent: agent.id,
      model,
      judge_model: judgeModel,
      problems: batch.join(","),
      repeat_n: String(repeatN),
      force_build: forceBuild && i === 0 ? "true" : "false", // only the very first call needs to build the image
    });
    if (agent.action_space) params.set("action_space", agent.action_space);
    if (VARIANT_SWITCHES.length) params.set("agent_switches", VARIANT_SWITCHES.join(","));
    if (runBy) params.set("run_by", runBy);
    const configLabel = configLabelEl.value.trim();
    if (configLabel) params.set("config_label", configLabel);
    const expEl = document.getElementById("experiment-name");
    if (expEl && expEl.value.trim()) params.set("experiment", expEl.value.trim());
    params.set("run_class", runClassEl.value);
    params.set("record_walkthrough", document.getElementById("record-walkthrough").checked ? "true" : "false");

    if (batches.length > 1) {
      appendLog(`\n===== batch ${i + 1}/${batches.length}: ${batch.length} problem(s) =====\n`);
    } else {
      appendLog(`\n[running ${batch.length} problem(s) with ${agent.label}]\n`);
    }
    await streamFrom("/api/run?" + params.toString(), onLine);
    // The backend already stopped mid-batch if asked (see runner.stream_campaign); this check is
    // what keeps a *multi-batch* run from starting the next batch once the current one ends.
    if (stopRequested) break;
  }

  clearInterval(tickInterval);
  summaryEl.textContent = (stopRequested ? "Stopped: " : "Done: ") + `${totalCompleted} of ${totalRuns} run(s)`;

  runButton.disabled = false;
  runButton.textContent = "Run test(s)";
  stopButton.disabled = true;
  stopButton.textContent = "Stop after current";
  if (stopRequested) {
    appendLog(`\n[stopped by user — ${totalCompleted}/${totalRuns} run(s) recorded, rest skipped]\n`);
  } else if (batches.length > 1) {
    appendLog(`\n===== all ${batches.length} batches done (${problems.length} problem(s) total) =====\n`);
  }
  // So the Results tab doesn't show stale data if the user flips over right after a run.
  loadResults();
});

document.getElementById("clear-log").addEventListener("click", () => {
  logEl.textContent = "";
});

// ---- Tabs ------------------------------------------------------------------
const TAB_LOADERS = {};  // tab name -> function called each time the tab is opened (v2.js registers its own)
let resultsLoadedOnce = false;

function showTab(name) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.id !== "tab-" + name; });
  if (TAB_LOADERS[name]) TAB_LOADERS[name]();
}
document.querySelectorAll(".tab-btn").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---- Results dashboard ------------------------------------------------------
function fmtWhen(iso) {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  } catch (e) { return iso; }
}

function passCell(value) {
  const td = document.createElement("td");
  if (value === true) { td.textContent = "✓ pass"; td.className = "r-pass"; }
  else if (value === false) { td.textContent = "✗ fail"; td.className = "r-fail"; }
  else { td.textContent = "—"; td.className = "r-unknown"; }
  return td;
}

function timeCell(seconds) {
  const td = document.createElement("td");
  td.textContent = typeof seconds === "number" ? `${seconds.toFixed(0)}s` : "—";
  return td;
}

function logCell(logFile) {
  const td = document.createElement("td");
  if (logFile) {
    const a = document.createElement("a");
    a.href = "/api/log/" + encodeURIComponent(logFile);
    a.target = "_blank";
    a.rel = "noopener";
    a.className = "log-link";
    a.textContent = "log";
    td.appendChild(a);
  } else {
    td.textContent = "—";
  }
  return td;
}

// ---- Detail panel (diagnosis text, judge verdict, story) -------------------------
const detailCard = document.getElementById("run-detail");
const detailTitle = document.getElementById("detail-title");
const detailBody = document.getElementById("detail-body");
document.getElementById("detail-close").addEventListener("click", () => { detailCard.hidden = true; });

function showDetail(title, text, extraEl) {
  detailTitle.textContent = title;
  const extra = document.getElementById("detail-extra");
  extra.innerHTML = "";
  if (extraEl) extra.appendChild(extraEl);
  detailBody.textContent = text;
  detailCard.hidden = false;
  detailCard.scrollIntoView({ behavior: "smooth", block: "start" });
}

function linkButton(text, onClick, title) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "link-btn";
  b.textContent = text;
  if (title) b.title = title;
  b.addEventListener("click", onClick);
  return b;
}

function diagnosisDetail(r) {
  const parts = [];
  parts.push("DIAGNOSIS THE AGENT SUBMITTED\n" + (r.diagnosis_text || "(not stored for this run)"));
  const scores = ["diagnosis_d1", "diagnosis_d2", "diagnosis_d3"].map((k, i) =>
    `D${i + 1}=${typeof r[k] === "number" ? r[k] : "?"}`).join("  ");
  parts.push(`JUDGE (${r.judge_model_id || "judge model not recorded"})\n${scores}`);
  if (r.judge_reasoning) parts.push("Reasoning: " + r.judge_reasoning);
  if (r.judge_checklist) {
    try {
      const items = JSON.parse(r.judge_checklist);
      parts.push("Checklist:\n" + items.map((q) => `  ${q.id}: ${q.answer}${q.evidence ? " — " + q.evidence : ""}`).join("\n"));
    } catch (e) { /* leave it out if it is not valid JSON */ }
  }
  return parts.join("\n\n");
}

function textCell(r) {
  const td = document.createElement("td");
  if (r.diagnosis_text || r.judge_reasoning) {
    td.appendChild(linkButton("text", () => showDetail(`${r.problem_id} — diagnosis and judge verdict`, diagnosisDetail(r),
      window.buildReviewForm ? window.buildReviewForm(r) : null),
      "what the agent submitted and how the judge scored it, plus a form to tag the failure"));
  } else {
    td.textContent = "—";
    td.title = "no diagnosis text stored for this run (it was recorded before the Lab kept it, or the run did not reach diagnosis)";
  }
  return td;
}

function storyCell(r) {
  const td = document.createElement("td");
  if (r.has_story && r.run_id) {
    td.appendChild(linkButton("story", async () => {
      showDetail(`${r.problem_id} — story`, "loading…", window.buildReviewForm ? window.buildReviewForm(r) : null);
      try {
        const res = await fetch("/api/story/" + encodeURIComponent(r.run_id));
        detailBody.textContent = await res.text();
      } catch (e) { detailBody.textContent = "could not load the story — is the server running?"; }
    }, "step-by-step: what the agent thought, did and saw, with the cluster timeline"));
  } else {
    td.textContent = "—";
    td.title = "no story: only reliops_v1 runs write a transcript, and older runs were not recorded";
  }
  return td;
}

function fillLabelPresets(runs) {
  const dl = document.getElementById("config-label-presets");
  dl.innerHTML = "";
  Array.from(new Set(runs.map((r) => r.config_label).filter(Boolean))).sort().forEach((l) => {
    const o = document.createElement("option"); o.value = l; dl.appendChild(o);
  });
}

// ---- Summary (Wilson + bootstrap per configuration) and paired comparison ----------
const pct = (x) => (typeof x === "number" ? `${(x * 100).toFixed(0)}%` : "—");
const interval = (lo, hi) => (typeof lo === "number" && typeof hi === "number" ? `${pct(lo)} – ${pct(hi)}` : "—");
let SUMMARY_GROUPS = [];

function costText(g) {
  if (typeof g.mean_tokens !== "number") return "—";
  const k = (x) => (x >= 1000 ? `${(x / 1000).toFixed(1)}k` : String(Math.round(x)));
  let t = `${k(g.mean_tokens)} tok/run`;
  if (typeof g.mean_llm_calls === "number") t += ` · ${g.mean_llm_calls.toFixed(1)} calls`;
  if (typeof g.tokens_per_resolved === "number") t += ` · ${k(g.tokens_per_resolved)} tok/fix`;
  return t;
}

function tagText(g) {
  const parts = Object.entries(g.failure_tags || {}).map(([t, n]) => `${t} ×${n}`);
  if (g.failures_untagged) parts.push(`untagged ×${g.failures_untagged}`);
  return parts.length ? parts.join(", ") : "—";
}

function groupName(g) {
  return `${g.config_label !== "-" ? g.config_label : "(no label)"} · ${g.agent_id} · ${g.model_id} · ${g.action_space} · judge ${g.judge_model_id} · ${g.run_class}`;
}

// Called by the dashboard with the groups it computed, so Compare and Standing audit use the same keys.
function applyGroups(groups, metric) {
  SUMMARY_GROUPS = groups || [];
  if (window.loadStanding) window.loadStanding(metric);
  ["cmp-a", "cmp-b"].forEach((id, idx) => {
    const sel = document.getElementById(id);
    const prev = sel.value;
    sel.innerHTML = "";
    SUMMARY_GROUPS.forEach((g) => {
      const o = document.createElement("option");
      o.value = g.key; o.textContent = groupName(g);
      sel.appendChild(o);
    });
    if (prev && SUMMARY_GROUPS.some((g) => g.key === prev)) sel.value = prev;
    else if (SUMMARY_GROUPS[idx]) sel.value = SUMMARY_GROUPS[idx].key;
  });
}
window.applyGroups = applyGroups;

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

document.getElementById("cmp-go").addEventListener("click", async () => {
  const out = document.getElementById("cmp-out");
  const a = document.getElementById("cmp-a").value;
  const b = document.getElementById("cmp-b").value;
  const metric = document.getElementById("sum-metric").value;
  out.hidden = false;
  out.innerHTML = "";
  if (!a || !b || a === b) {
    out.appendChild(el("p", "Pick two different configurations.", "hint"));
    return;
  }
  let r;
  try {
    r = await (await fetch("/api/compare?" + new URLSearchParams({ a, b, metric }).toString())).json();
  } catch (e) {
    out.appendChild(el("p", "could not compare — is the server running?", "hint"));
    return;
  }
  const nameOf = (k) => { const g = SUMMARY_GROUPS.find((x) => x.key === k); return g ? groupName(g) : k; };
  out.appendChild(el("p", `${r.pairs} matched (problem, repeat) pairs`, "cmp-head"));
  const t = el("table", undefined, "results-table");
  const head = el("tr");
  ["Configuration", "Rate", "95% Wilson"].forEach((h) => head.appendChild(el("th", h)));
  t.appendChild(head);
  [[nameOf(a), r.a_rate, r.a_wilson], [nameOf(b), r.b_rate, r.b_wilson]].forEach(([name, rate, w]) => {
    const tr = el("tr");
    tr.appendChild(el("td", name));
    tr.appendChild(el("td", pct(rate)));
    tr.appendChild(el("td", w ? interval(w[0], w[1]) : "—", "r-interval"));
    t.appendChild(tr);
  });
  const wrap = el("div", undefined, "results-table-wrap");
  wrap.appendChild(t);
  out.appendChild(wrap);
  out.appendChild(el("p",
    `Only A passed: ${r.only_a} · only B passed: ${r.only_b} · both: ${r.both} · neither: ${r.neither}` +
    ` · exact McNemar p = ${typeof r.p_value === "number" ? r.p_value.toFixed(3) : "—"}`, "cmp-stat"));
  (r.warnings || []).forEach((w) => out.appendChild(el("p", "⚠ " + w, "cmp-warn")));
  if (r.by_problem && r.by_problem.length) {
    const pt = el("table", undefined, "results-table");
    const ph = el("tr");
    ["Problem", "Pairs", "A passes", "B passes"].forEach((h) => ph.appendChild(el("th", h)));
    pt.appendChild(ph);
    r.by_problem.forEach((p) => {
      const tr = el("tr");
      tr.appendChild(el("td", p.problem, "r-problem"));
      [p.pairs, p.a_pass, p.b_pass].forEach((v) => tr.appendChild(el("td", String(v))));
      pt.appendChild(tr);
    });
    const pw = el("div", undefined, "results-table-wrap");
    pw.appendChild(pt);
    out.appendChild(pw);
  }
});

// "Coverage" groups the same runs by problem+agent+model, so the team can see at a glance which
// combos have barely been tested (or not at all) — that's what to run next — instead of having to
// scan the full run-by-run table and count by eye. Computed client-side from the same /api/results
// data loadResults() already fetched; no separate backend call.
function renderCoverage(runs) {
  const tbody = document.getElementById("coverage-tbody");
  const emptyEl = document.getElementById("coverage-empty");
  tbody.innerHTML = "";
  emptyEl.hidden = runs.length > 0;

  const groups = new Map();
  runs.forEach((r) => {
    const key = [r.problem_id || "—", r.agent_id || "—", r.model_id || "—"].join("\u0000");
    if (!groups.has(key)) {
      groups.set(key, {
        problem: r.problem_id || "—", agent: r.agent_id || "—", model: r.model_id || "—",
        total: 0,
        diagPass: 0, diagKnown: 0,
        mitPass: 0, mitKnown: 0,
        e2ePass: 0, e2eKnown: 0,
      });
    }
    const g = groups.get(key);
    g.total += 1;
    if (r.diagnosis_pass === true || r.diagnosis_pass === false) {
      g.diagKnown += 1; if (r.diagnosis_pass) g.diagPass += 1;
    }
    if (r.mitigation_pass === true || r.mitigation_pass === false) {
      g.mitKnown += 1; if (r.mitigation_pass) g.mitPass += 1;
    }
    if (r.e2e_pass === true || r.e2e_pass === false) {
      g.e2eKnown += 1; if (r.e2e_pass) g.e2ePass += 1;
    }
  });

  const rate = (pass, known) => (known ? `${pass}/${known}` : "—");
  Array.from(groups.values())
    .sort((a, b) => a.total - b.total || a.problem.localeCompare(b.problem))
    .forEach((g) => {
      const tr = document.createElement("tr");
      [g.problem, g.agent, g.model, String(g.total)].forEach((text) => {
        const td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      });
      [[g.diagPass, g.diagKnown], [g.mitPass, g.mitKnown], [g.e2ePass, g.e2eKnown]].forEach(([p, k]) => {
        const td = document.createElement("td");
        td.textContent = rate(p, k);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
}

// Coverage and the config-label suggestions use every recorded run, not the filtered view.
async function loadResults() {
  let data;
  try { data = await (await fetch("/api/results?limit=5000")).json(); } catch (e) { return; }
  renderCoverage(data.runs);
  fillLabelPresets(data.runs);
}
document.querySelector("details.classic").addEventListener("toggle", (e) => { if (e.target.open) loadResults(); });

loadConfig();
