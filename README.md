# ReliOps Lab

[![Status](https://img.shields.io/badge/status-v2%20%E2%80%94%20not%20yet%20run%20on%20a%20live%20cluster-orange)](#what-it-does-not-do-yet)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](requirements.txt)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Part of ReliOps](https://img.shields.io/badge/part%20of-ReliOps-15675A)](https://github.com/OmarElzero/ReliOps)

A small local GUI around [ReliOps](https://github.com/OmarElzero/ReliOps)'s SREGym setup: pick a
test environment, an agent, a model and a set of problems, add your own API key, click **Run**,
and watch the log stream live, right in the browser — no terminal juggling, no remembering which
flags `quickstart.sh` wants today. Results are saved locally and, if this project's own `.env` has
Firebase credentials in it, mirrored to the same `runs` collection the full console
(`docs/plan/05-platform-spec.md` in the main repo) will use later — this is that spec's v0, running
on one laptop with no cloud project required.

**This tool isn't a copy of ReliOps — it drives one.** ReliOps Lab is just this GUI (`backend/` +
`frontend/`); it has none of the actual benchmark, agent or SREGym code in it. The first time you
click **Run setup**, it clones `OmarElzero/ReliOps` for you into `~/reliops-lab-workdir/ReliOps`
(a separate folder, not this one) and runs everything from there. So this tool can't do anything
useful standing completely alone — it needs that clone — but you never have to set the clone up
yourself; Setup does it. The one thing to know because of this: **this project's own `.env`**
(next to `backend/` and `frontend/` — the one you have open) **is where your keys go**, not any
`.env` inside that separate clone; see "Keys" below for why.

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Run it](#run-it)
- [How it fits with the main repo](#how-it-fits-with-the-main-repo)
- [Access and security](#access-and-security)
- [What it does *not* do yet](#what-it-does-not-do-yet)
- [Contributing](#contributing)
- [License](#license)

## Features

- **Run queue.** The Queue tab is where most work happens. A queue is an ordered list of steps; a
  step is one configuration (agent, model, judge, config label, run class) on a set of problems with
  a repeat count. Example: *ReliOps v1 typed on the 30 problems × 3*, then *typed + guarded shell on
  the same 30 × 3*, then one of them on a dev set. Reorder, duplicate, switch steps off, save queues
  (shared through Firestore when connected) and press **Run queue**. Each step shows its pass, fail,
  incomplete and still-to-run counts from the recorded runs, and every problem × repeat cell.
  Running the queue again only fills cells with no result, so a stopped or crashed queue resumes.
  Frozen steps use a frozen campaign (manifest) and keep its enforcement. A problem selection can be
  saved as a named set (for example the dev set) and reused in any step.
- **Runs outlive the browser tab.** Runs and queues are driven by a server thread. Closing the tab,
  reloading, or a sleeping screen does not stop them; reopening the Lab re-attaches to the live log.
  One job at a time (one cluster). A status pill in the header shows what is running on every tab,
  with a stop button (it finishes the run in progress, records it, then stops).
- **Pinned sets and run purposes.** `experiments/pins.json` in the ReliOps repo pins the frozen 30 and the
  dev 12 by hash; the Lab warns if a set file changed. Every run has a purpose (experiment, dev or
  final), set automatically from the pins or marked by hand, and the Results tab never mixes them
  without saying so. Problems can be selected by fault category.
- **Results dashboard.** Filter by anything (purpose, category, person, agent, model, judge, tag,
  dates, ...) and get the summary with intervals, a category table, a problem × configuration
  matrix, failure tags, a per-person view and a "what these numbers are based on" panel, plus a
  Markdown report of the current view.
- **Key health and optional rotation.** The Lab marks a key dead or resting when a run shows the
  provider's error. Rotating several keys is off by default (`RELIOPS_KEY_POOL` in `.env`); the team
  rule is still one key per person from their own account, see the note under Prerequisites.
- **One form, one run.** Pick environment → agent → model → problem set, paste a key, hit Run.
- **Live log streaming** over SSE — no refreshing a page or tailing a file to see what the agent
  is doing right now.
- **Demo mode** — see the whole flow play back at a realistic pace with no cluster, no key, and no
  risk of touching real infrastructure. Good for a first look or a sponsor demo.
- **Problem sets are discovered automatically** from any `ReliOps/experiments/*.csv` with a
  `problem_id` column — add a new set in the main repo, it just shows up here.
- **Results with statistics (v1).** The Results tab shows a pass rate per configuration (agent +
  model + action space + config label + judge + run class) with a Wilson 95% interval and a
  problem-level bootstrap interval, and a paired comparison of any two configurations (exact McNemar
  on matched problem/repeat pairs). Runs that crashed or never finished are shown as *incomplete*,
  never counted as failures. Exploration and frozen runs are never mixed.
- **Stores the text, not just the scores (v1).** Each run keeps the diagnosis the agent submitted,
  the judge's reasoning, checklist and D1-D3 scores, the judge model, a free-text config label, and
  the path to the agent transcript, so a run can be re-judged later by a stronger judge.
- **Story view (v1).** For `reliops_v1` runs, each result has a step-by-step story: what the agent
  thought, did and saw, interleaved with a cluster timeline recorded during the run (needs the main
  repo's `scripts/replay_trace.py` and `scripts/cluster_recorder.py`; `git pull` the ReliOps clone).
  Stories live on the machine that ran the test.
- **Problem cards (v1.1).** Click a problem to see what it injects, what a correct diagnosis must say,
  and the attempt log for it.
- **Failure tagging (v1.1).** Tag each failed run (blamed-wrong-service, wrong-mechanism,
  anchored-on-first-claim, stopped-early, ...), the first wrong step and a note; tag counts appear in the
  per-configuration table.
- **Shared stories (v1.1).** With Firebase configured, stories are uploaded so teammates can read runs
  made on another machine.
- **Frozen campaigns (v2).** Create a manifest (agent commit, model, action space, judge, label, hashed
  problem set, repeat count); the grid shows done / missing cells and resumes; laptop *k* of *n* takes
  every n-th missing cell so five laptops split one campaign without overlap. Uncommitted `agent/` or
  `scripts/` changes are refused.
- **Judge audit (v2).** Hand-label diagnoses blind to the judge's verdict, re-judge stored diagnosis text
  with another judge model, and read agreement (Wilson interval and Cohen's kappa), including
  judge-against-judge.
- **Standing audit (v2).** A dumb-baseline floor and no-fault controls are shown beside every
  configuration; "not clearly above the floor" is flagged.
- **Cost columns (v2)**: mean tokens, LLM calls, time, and tokens per resolved incident (reliops_v1 runs).
- **Export (v2)**: runs and summary as CSV, and a summary figure as SVG.
- **Optional, local-only Firebase sync** — nothing leaves your machine unless this project's own
  `.env` has credentials in it; the status pill at the top reflects `.env` automatically, no
  "Connect" step.

### Simulator (screening, not results)

The **Simulator** tab runs the agent's diagnosis stage against recorded cluster snapshots (ReliOps `sim/sim_batch.py`,
replay mode) instead of a live cluster: pick an agent folder, two to six versions (switch sets; the first is the base),
problems and runs per version, and start. Every diagnosis is judged with SREGym's judge as it ends. The page shows, per
version, the diagnosis pass rate with a 95% interval, how often the runs read the fault line ("saw the evidence") and the
reads the replay could not answer; per comparison, the mean difference over problems with a bootstrap interval, a forest
plot of each problem's difference (Newcombe interval, Fisher exact p) and a plain verdict; a heatmap of problems by
versions whose rows open the diagnoses. Reports download as Markdown or CSV.

It answers "did this change make the model see the evidence and name the fault", fast and cheap. It does not measure
fixes and can miss a difference: the cluster decides. Its data is kept apart from the real runs
(`reliops-lab-workdir/lab-simulator/`), never synced and never shown in Results. It runs on the machine that holds the
snapshots (the cloud machine); set `RELIOPS_SIM_REPO`, `RELIOPS_SIM_PYTHON`, `RELIOPS_SIM_SNAPSHOTS` and
`RELIOPS_SIM_CASSETTE` in the Lab's `.env` if they are not in the default places (`simulator.py` lists the defaults).
One batch at a time.

### Analysis (versions side by side, failure patterns, outside analyses)

The **Analysis** tab opens one experiment (cluster runs) or one simulator batch and shows: the rates per version side by
side with 95% intervals; every run in one general failure category computed from what was recorded (passed, right cause
but not fixed, fixed without naming the cause, saw the evidence but named the wrong cause, did not see the evidence, wrong
cause with seeing not measured, did not submit, not counted); a raw-data export as one Markdown file for Claude, Gemini or
a person, ending in a fixed request and a small JSON block; and their replies imported back (pasted or loaded as `.md`),
saved with the experiment or batch, rendered on the page, charted against the Lab's own counts when they carry the JSON
block, readable two at a time side by side, and searchable across every target. Imported analyses are opinions about the
data and are shown as such; a simulator batch stays an indicator. They are stored like the other Lab records
(`results/gui_analyses.jsonl`, mirrored to Firestore when connected).

## Requirements

- Python 3.10+, Docker running, `kubectl`/`helm`/`uv` (the GUI's Setup button installs `kind` for
  you; see `ReliOps/docs/MANUAL-SETUP.md` §0–2 for the rest).
- **GitHub access to `OmarElzero/ReliOps`.** That repo is currently **private**, so **Run setup**'s
  clone needs two things, each a one-time setup per machine, not per run:
  1. Be added as a **Collaborator** on it (ask Omar: `github.com/OmarElzero/ReliOps/settings/access`).
  2. Git credentials that don't need an interactive prompt (this GUI can't show you one). Easiest:
     install the [GitHub CLI](https://cli.github.com) and run `gh auth login` once. If you're on
     WSL, run it **inside WSL** — Windows' own git credentials don't carry over, since WSL has its
     own separate git install. (Alternative without installing anything new: a Personal Access
     Token from `github.com/settings/tokens` + `git config --global credential.helper store`, then
     one manual `git clone` by hand to get prompted for it once.)
  If Setup's clone step fails with an auth-looking error, the log now explains this same thing —
  this bullet exists so you see it *before* hitting that error.
- Your own model API key (one key per person — never share/rotate one key across the team, see
  `ReliOps/docs/plan/01-review-and-answers.md` §3.4).
- Optional: a Firebase service-account JSON (Firebase console → Project settings → Service
  accounts → Generate new private key) if you want results mirrored to Firestore.

A tab-by-tab guide, with where everything is saved, is in [`docs/GUIDE.md`](docs/GUIDE.md).

## Run it

One command (creates the virtualenv on first use, starts the server, opens the browser):

```bash
bash start.sh          # Linux / WSL / macOS;   on Windows double-click start.cmd (it runs start.sh inside WSL)
```

`PORT=9000 bash start.sh` changes the port; `LAB_NO_BROWSER=1` skips opening the browser. By hand:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd backend && uvicorn app:app --host 127.0.0.1 --port 8765 --reload
```

**Windows (WSL2): memory.** The cluster runs inside WSL, so the memory WSL has is what the runs use; Windows keeps the rest (it needs
roughly 4 GB). The machine check at the top of the Setup tab shows how much WSL has. If it shows 10 GB or more, leave it alone. If it
shows less (WSL often gets only half by default), create `%UserProfile%\.wslconfig`, run `wsl --shutdown` in PowerShell and reopen the
Lab. Never set more than your laptop has:

```ini
[wsl2]
memory=11GB      # 16 GB laptop (about 5 GB left for Windows); 24 GB laptop: 16GB; 32 GB laptop: 24GB
swap=8GB
```

How much a run really needs on a 16 GB laptop has not been measured yet (the manual setup lists 16 GB of machine RAM as the minimum, and
its tested laptop had 32 GB). If runs end as "app failed to deploy" or get killed, memory is the first suspect: close the browser's
heavy tabs and other apps during runs. Also stop Windows from sleeping (`powercfg /change standby-timeout-ac 0` from an admin
PowerShell, lid open). Details: `ReliOps/docs/MANUAL-SETUP.md` §1.

**What the machine check will say before the first Setup.** `missing from PATH: kind` is expected: **Run setup** downloads `kind` 0.30.0 from
GitHub (to `/usr/local/bin` with sudo, or to `~/.local/bin` when there is no passwordless sudo). If that fails, the check prints the one-line
install command. The check also names the installed kind version: the team's setup uses 0.30.0; another version usually works (SREGym pins its
own Kubernetes node image in `kind-config.yaml`) but is untested. The other tools (`kubectl`, `helm`, `uv`) and Docker must already work; if one of them is listed, install it first (`MANUAL-SETUP.md` §2).

**Where commands run.** The Lab uses its **own** clone of ReliOps, `~/reliops-lab-workdir/ReliOps` (inside WSL on Windows;
`RELIOPS_LAB_WORKDIR` changes it). Any command from the ReliOps docs (`git pull`, `bash scripts/sync_agent.sh`,
`python3 scripts/apply_sregym_patches.py`) must be run **in that folder**. A second clone elsewhere (for example `~/ReliOps`) is never
used by the Lab, so updating it changes nothing. To pick up new agent code: click **Run setup** again (it fetches and fast-forwards
that clone and runs `scripts/quickstart.sh`, which calls `scripts/sync_agent.sh`), or run `git pull --ff-only` and
`bash scripts/sync_agent.sh` in that folder, then tick **Force-build the agent image** for the next run.

Open http://localhost:8765. First time: click **Run setup** (clones ReliOps + SREGym, applies the
3 required patches, builds the kind cluster — ~10 min the first time; make sure the GitHub access
in "Requirements" above is sorted before this step, or the clone will fail). Then pick an agent, a
model, a problem set, save your key, and click **Run test(s)**.

No cluster yet and just want to see how it looks? Click **Demo mode** — it plays back a fake run
at a realistic pace, clearly labelled, and never touches a real cluster.

## How it fits with the main repo

This tool drives a clone of `OmarElzero/ReliOps` that it keeps at `~/reliops-lab-workdir/ReliOps`
(override with `RELIOPS_LAB_WORKDIR`) — a separate folder from this project, created automatically
the first time you click **Run setup**. It does not duplicate SREGym or the agent code — it just
runs the same commands `ReliOps/scripts/quickstart.sh` and `ReliOps/docs/MANUAL-SETUP.md` describe,
from a form instead of a terminal, and streams the output back.

**Two folders, one `.env`.** There are technically two places a `.env` could live: this project's own
root, and the separate cloned-repo folder (`~/reliops-lab-workdir/ReliOps/.env`). The Lab reads **only this
project's own `.env`**, for the "Keys & Firebase" form, the status pill, the delete password and every setting
passed to a run. The clone's `.env` is never read, so an old line left in it cannot change a run. Run setup copies
your saved model keys into the clone's `.env` once, only because `scripts/quickstart.sh` insists on finding that
file; nothing else is copied and nothing reads it back.

**Problem sets** are read live from `ReliOps/experiments/*.csv` — any CSV with a `problem_id`
column shows up as a selectable set automatically, so a new set the team adds there (e.g. a
stress set from `docs/plan/04-harder-envs.md`) appears with no change to this tool.

**Firebase** is entirely optional and local: nothing is sent anywhere until this project's own
`.env` has real credentials in it (there's no GUI field for this on purpose — see "Shared results"
below). Without one, every run is still written to `ReliOps/results/gui_runs.jsonl` on your
machine, and shows up in the GUI's own **Results** tab either way (team-wide via Firestore when
connected, this machine only when not).

### Shared results across the team

To see everyone's runs in one place, point everyone's **own project `.env`** (next to `backend/`
— not the cloned ReliOps folder, see "How it fits with the main repo" above) at the **same**
Firebase project — one person creates the project and generates the key once, then shares that one
JSON file with the team through a safe private channel (never git; it's already covered by
`.gitignore`). Each run also tags itself with whatever you type into **"Your name"** in the header
(saved in your browser only), so the team can tell whose run is whose in the `runs` collection.

**What that one person does, once:**
1. [console.firebase.google.com](https://console.firebase.google.com) → **Add project** (the free
   Spark plan is enough — this is a few hundred small document writes, not production traffic).
2. In that project: **Build → Firestore Database → Create database** — pick **Native mode** and any
   region. (This step is easy to miss: the project existing is not enough, Firestore itself has to
   be created inside it or every write from this tool will fail.)
3. **Project settings (⚙) → Service accounts → Generate new private key.** This downloads one JSON
   file — that's the file everyone shares.
4. Send that file to the team over a private channel — DM, not a public channel or git.

**What every other person does, once, after receiving the file:**
1. Save it anywhere, then add one line to **this project's own `.env`** (create the file next to
   `backend/` and `frontend/` if it doesn't exist yet — same file the model-key Save button
   writes to): `GOOGLE_APPLICATION_CREDENTIALS=/path/to/that/file.json` — or skip the file
   entirely and paste the JSON itself into `.env` as `SERVICE_ACCOUNT_KEY={...}`. Either way,
   saving it as `firebase-service-account.json` right next to this `.env` needs no `.env` line at
   all — that's the one path this tool checks automatically if nothing else is set.
   If you paste the JSON, paste the whole file (first `{` to last `}`). The Lab also copes with a paste that has
   no variable name, one that a chat app turned into `key: value` lines, and one with real line breaks in the
   private key; when it still cannot use what it finds, the status pill names the missing field (never the key).
   Only this project's `.env` is read, never the one inside the cloned ReliOps folder.
2. Open the GUI and type your name at the top. The status pill picks up `.env` on its own within
   a few seconds — nothing else to click.

**Read this before relying on it for anything sensitive:** a Firebase service-account key is an
*admin* credential — it has full read/write/delete access to the whole project, for anyone who has
the file. "Your name" is a self-reported label for convenience, not an authentication system or an
access control: it does not restrict what anyone can do, and nothing stops a person from typing a
different name. This is the deliberate trade-off for v0 — fine for a small team that already trusts
each other with the same data, the same way a shared Google Sheet works. Real per-person identity
and permissions (`members/{uid}` with admin/member/viewer roles, enforced by Firebase
Authentication + Firestore Security Rules) are already designed in
`docs/plan/05-platform-spec.md` for the full v1/v2 platform — that's a bigger build than this local
GUI, not a setting to flip here.

## Access and security

There is no login, on purpose: this is a single-user tool that runs on your own machine and listens only on
`127.0.0.1`. It holds your API keys and can start runs that change a cluster, so it must stay that way:
do not bind it to `0.0.0.0` or put it behind a public tunnel. As a guard against web pages calling it from
your browser, the server answers only requests whose Host is `localhost`, `127.0.0.1` or `[::1]` and
refuses state-changing requests with a foreign Origin (`LAB_ALLOWED_HOSTS=name1,name2` adds names). Who may
see the team's shared data is decided by the Firebase key you hold, see the warning above. A hosted
dashboard for the whole team would use Firebase Authentication with an allow-list and Firestore security
rules (design in `docs/plan/05-platform-spec.md`); that is not built.

## What it does **not** do yet

- Tested on synthetic data and in a browser against demo data; **not yet run against a live SREGym cluster**.
  The first real run will confirm recorder start/stop, transcript lookup, and `scripts/rejudge.py` on the
  real problem registry.
- No in-machine parallel runs (`sregym-dind`); use machine slices instead. No AIOpsLab adapter.
- The agent does not yet emit claim / critic records (proposal R1); the Story view already renders them.
- Stories and rendered Markdown/Mermaid use CDN scripts; without internet the raw text is shown.
- No multi-machine job queue — this is one browser talking to one local server on one laptop.
- No sealed-box key encryption — your key only ever touches your own local `.env`, so this is
  fine for a single person running their own machine, not for handing a key to a sponsor VM.
- Statistics are the basics only (Wilson, problem bootstrap, exact McNemar). No multiple-comparison
  correction, no per-fault-class breakdown, no export of figures yet.
- **One test environment only (SREGym), hardcoded.** `runner.stream_campaign()` shells out straight
  to SREGym's own CLI (`uv run main.py --agent … --problem …`) — there's no abstraction between
  "this tool" and "SREGym specifically" yet. "Any agent" currently only means any agent SREGym's own
  `agents.yaml` already knows how to launch (reliops_v1/v2, STRATUS, mini-sre, Gemini CLI, OpenCode,
  autosubmit) — not a truly pluggable agent either. Adding a second environment (AIOpsLab is next,
  per `docs/envs/which-to-use.md`) means pulling the SREGym-specific bits out behind the
  `EnvAdapter`/`AgentAdapter` contract **already specced** in `docs/plan/05-platform-spec.md` §3.3
  (`setup` / `list_problems` / `run` / `parse`) — reuse that contract instead of inventing a second
  one, so this local tool and the eventual Firebase platform (`05-platform-spec.md` v0–v3) share one
  adapter model instead of diverging. Scoped as a future stage, not started — see that doc for the
  interface to implement against.

## Project structure

```
reliops-lab/
├── backend/
│   ├── app.py            # FastAPI routes + SSE streaming
│   ├── runner.py         # drives the ReliOps clone: setup, demo, campaign runs, result storage
│   ├── stats.py          # Wilson, problem bootstrap, exact McNemar (standard library only)
│   ├── test_stats.py     # python3 -I backend/test_stats.py
│   ├── test_runner_storage.py  # python3 -I backend/test_runner_storage.py
│   ├── test_v2.py        # python3 -I backend/test_v2.py  (API tests need: pip install httpx)
│   ├── store.py          # append-only records: reviews, labels, re-judges, manifests, queues, sets
│   ├── queueplan.py      # queue steps: validation, cell status, what is left to run
│   ├── jobs.py           # background job thread, live output, re-attach
│   ├── test_queue.py     # python3 -I backend/test_queue.py
│   ├── campaign.py       # frozen manifests, grid, slices
│   ├── audit.py          # judge audit, standing audit (floor and controls)
│   ├── export.py         # CSV and SVG export
│   └── firebase_sync.py  # optional, local-only Firestore mirroring
├── frontend/
│   ├── index.html
│   ├── app.js            # form state, SSE client, log rendering, results
│   ├── v2.js             # campaigns, judge audit, problems tabs
│   ├── queue.js          # the Queue tab: steps, step dialog, run, live state
│   └── style.css
├── start.sh / start.cmd  # one-command launcher
├── requirements.txt
├── LICENSE
└── CONTRIBUTING.md
```

## Contributing

Small team, small codebase, no build step — see [`CONTRIBUTING.md`](CONTRIBUTING.md) for setup,
code style, and what a good PR looks like.

## License

[MIT](LICENSE) — see the file for the full text.
