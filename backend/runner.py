"""Shells out to a local clone of OmarElzero/ReliOps and streams output line by line.

This is the v0, local-only "runner" from docs/plan/05-platform-spec.md — same job (clone,
patch, build, run, stream logs), just driven by this GUI instead of a human typing commands,
and running on your own machine instead of a sponsor VM. It never talks to the network except
to git-clone ReliOps/SREGym and call model APIs that SREGym itself calls — the GUI server
itself has no cloud dependency, so it works today with no Firebase project, no login.
"""

from __future__ import annotations

import csv
import json
import os
import shlex
import shutil
import subprocess
import platform
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

RELIOPS_REPO_URL = "https://github.com/OmarElzero/ReliOps"
DEFAULT_WORKDIR = Path(os.environ.get("RELIOPS_LAB_WORKDIR", Path.home() / "reliops-lab-workdir"))
RELIOPS_BRANCH = os.environ.get("RELIOPS_BRANCH", "main")   # the default; each machine can pick another one in the Lab (branches.py)


def _branch_file() -> Path:
    return DEFAULT_WORKDIR / "reliops-branch.txt"


def reliops_branch() -> str:
    """The branch this machine runs: the one picked in the Lab, else RELIOPS_BRANCH, else main."""
    try:
        return _branch_file().read_text(encoding="utf-8").strip() or RELIOPS_BRANCH
    except OSError:
        return RELIOPS_BRANCH


def set_reliops_branch(name: str) -> None:
    DEFAULT_WORKDIR.mkdir(parents=True, exist_ok=True)
    _branch_file().write_text(name + "\n", encoding="utf-8")


def branch_switches() -> dict[str, str]:
    import branches      # local import: branches imports this module
    return branches.switches()


def all_switches() -> tuple[str, ...]:
    """The built-in switches, then the ones only the checked-out branch has."""
    return AGENT_SWITCHES + tuple(branch_switches())

# The opt-in switches of agent/react_v2 (agent/react_v2/features.py). Each is passed to the agent as REACT_V1_<NAME>=on;
# every switch not chosen for a step is passed as "off", so a stray line in a .env cannot turn one on.
AGENT_SWITCHES = ("TOKEN_LOG", "EMPTY_SUBMIT_GUARD", "OPTIONAL_ARGS", "BUDGET_AWARE", "FAULT_EXISTS", "SURVEY", "LEDGER",
                  "SELFCHECK", "SOAK", "CATALOGUE_V2", "K8S_KNOWLEDGE",
                  "HEALTH_SWEEP", "CHANGE_DIFF", "OUTPUT_TRIM", "VERIFY_UNDO", "ROUTING", "ROUTE_REVIEW", "ROUTE_MULTI", "FLAT_ARGS", "PROC_V2", "REF", "EXCAP", "FLOW", "NULL_AGENT",
                  # agent/react_v3 only (ReliOps plan 22); reliops_v2 ignores them
                  "EVIDENCE_FIRST", "TRANSACTIONAL_FIX", "T1_DRIVER", "FINAL_MODEL", "DIAG_VOTE",
                  # agent/react_v3_r5 = reliops_v5 only (ReliOps plan 27)
                  "D1_PREDICT", "FIX_FAMILIES", "ADAPTIVE_WAIT",
                  # agent/react_v4 = reliops_v6 only (ReliOps plan 28)
                  "DX_GATE",
                  # reliops_v6 plan 28 variants DG2-DG8 (ReliOps plan 29), each needs DX_GATE
                  "COMPARE", "PROC_STEPS", "CASE_BOARD", "STUBS", "CHALLENGER", "OPENING", "DX_VOTE",
                  # agent/react_v7 = reliops_v7 only (ReliOps plan 31)
                  "WIDE_SCOPE", "FIX_RULES",
                  # agent/react_v8 = reliops_v8 only (ReliOps plan 32)
                  "ADMISSION_DIFF", "ADMISSION_DRYRUN", "EFFECTS_SWEEP", "SWEEP", "SWEEP_UNRANKED", "OBS_CUT",
                  # agent/react_v9 = reliops_v9 only (ReliOps plan 33)
                  "FINISH_GUARD", "FORMAT_REPAIR",
                  # agent/react_v10 = reliops_v10 and the package reliops_agent = reliops_v13 (ReliOps plan 36)
                  "WRITE_TRUTH", "CMD_REPAIR", "QUOTA_NUDGE",
                  # the package reliops_agent = reliops_v13 only (ReliOps plan 40 stage 2); reliops_v13 reads the settings
                  # REACT_V1_ROUTER_MODE, REACT_V1_FORCED_MODE, REACT_V1_ASK_MAX, REACT_V1_CAPABILITY_MAX and REACT_V1_FORCED_MAX from the .env
                  "ROUTER", "ASK_EVIDENCE", "ASK_CAPABILITY", "FORCED_QUESTIONS",
                  # the package reliops_agent = reliops_v13 only (ReliOps plan 42); reliops_v13 also reads REACT_V1_ROUTER_RULES
                  # (r1 or r2) and REACT_V1_FINAL_MODEL_ID from the .env
                  "CHAOS_RESOURCE_CHECK", "OWNER_CHAIN", "TELEMETRY_HEALTH", "LAYER_ATTRIBUTE", "NETWORK_PATH", "CP_HEALTH",
                  "RESIDUAL_SWEEP", "FINAL_MODEL_R2", "EVENTS_NEWEST",
                  # the package reliops_agent = reliops_v13 only (ReliOps plan 42 tier 2, manifest v15); each reads REACT_V1_<SWITCH>_MODE
                  # (advise, the default, or gate) from the .env; FRESH_CHILD_PROOF also reads REACT_V1_FRESH_CHILD_ACTIONS (read or recreate)
                  "STOP_RULE", "PER_FAULT_VERIFY", "MULTI_CAUSE_LEDGER", "CAUSE_OBJECT_FIX", "FRESH_CHILD_PROOF", "WRITE_GUARD",
                  "ESCALATE_PACKET",
                  # the package reliops_agent = reliops_v13 only (ReliOps plan 43, manifest v16): three read-only evidence blocks, no setting
                  "CHANGE_TIMELINE", "BATCH_SCHEDULE_AUDIT", "SECRET_FRESHNESS",
                  # the package reliops_agent = reliops_v13 only (ReliOps plan 43 part b, manifest v17): fix proofs, checks and the restart.
                  # Seven read REACT_V1_<SWITCH>_MODE (advise, the default, or gate) from the .env: REVERT_WATCH, PATH_VERIFY,
                  # GENERATION_PROOF, ADDON_NODE_PROOF, NO_FAULT_GUARD, DECOY_REJECT, RESTART_COMPARE; CAUSAL_ORDER and CLAIM_CHECK_WIRE have no
                  # mode. RESTART_COMPARE also reads REACT_V1_RESTART_MAX, _MIN_ACTIONS, _MIN_S and _BUNDLE_MAX; REACT_V1_ROUTER_RULES may be r3
                  "REVERT_WATCH", "PATH_VERIFY", "GENERATION_PROOF", "ADDON_NODE_PROOF", "CAUSAL_ORDER", "NO_FAULT_GUARD", "DECOY_REJECT",
                  "RESTART_COMPARE", "CLAIM_CHECK_WIRE")
AGENT_SWITCH_HELP = {
    "TOKEN_LOG": "F12: write token totals and cost into the transcript (logging only)",
    "EMPTY_SUBMIT_GUARD": "G0: send an empty diagnosis back (twice at most)",
    "OPTIONAL_ARGS": "pass optional action arguments (previous logs, container, tail) through",
    "BUDGET_AWARE": "F7: show actions used and seconds left after each observation",
    "FAULT_EXISTS": "tell the agent a fault exists, so a healthy-looking cluster is not the answer",
    "SURVEY": "F14: survey-first instruction and a survey action",
    "LEDGER": "F2: hypothesis ledger in each thought, numbered observations",
    "SELFCHECK": "F3: one evidence-closure question before the diagnosis is accepted",
    "SOAK": "F6: wait 60 s and re-read the cluster after a fix before submitting",
    "CATALOGUE_V2": "typed patch_resource, delete_resource, exec_in_pod",
    "K8S_KNOWLEDGE": "F13: append reviewed Kubernetes notes (needs knowledge/k8s_notes.md)",
    "HEALTH_SWEEP": "R2: a read action running the rules of k8sgpt's 14 core analyzers over the cluster",
    "CHANGE_DIFF": "R2: a read action listing every object changed after creation and each Deployment's template diff",
    "OUTPUT_TRIM": "R2: merge repeated lines in long observations, keep head and tail",
    "VERIFY_UNDO": "R2: record objects before each fix; on submit, wait, re-check health, undo if worse or no effect",
    "ROUTE_REVIEW": "R3: needs ROUTING; before the diagnosis is accepted, check it against the procedure's conclusion test; reroute if it fails",
    "FLAT_ARGS": "C-019: accept action arguments written next to \"action\" (or under arguments/parameters/input), not only under \"args\"",
    "PROC_V2": "C-020/C-021: needs ROUTING; procedures v2 (rule-out step 0, IF branches, EXIT, known noise, ready commands, Ingress first), an event-age rule in triage, and the read action inspect_tls_secret",
    "REF": "C-023: needs ROUTING and PROC_V2; reference entries by failure family (knowledge/reference.md), listed under a loaded procedure, read with load_reference (max 3 per run)",
    "EXCAP": "C-024: needs ROUTING; three fixed examples of reasoning moves (start-up noise vs fault, EXIT with a rule-out, evidence before a write)",
    "FLOW": "C-025: output caps per tool, older observations as one-line digests (read action reopen), the loaded procedure pinned, mitigation starts from a hand-off",
    "ROUTE_MULTI": "R3: needs ROUTING; one procedure when the abnormal things are in one place, up to two (max three) when scattered or none",
    "ROUTING": "R3: triage, pick a problem category, follow its general procedure (needs knowledge/procedures.md); writes wait for it",
    "NULL_AGENT": "calibration: a do-nothing agent (no model call); a problem it passes has a check that passes without a fix",
    "EVIDENCE_FIRST": "C-027 (reliops_v3): a fixed read-only collector runs before the first diagnosis turn; its evidence cards open the conversation",
    "TRANSACTIONAL_FIX": "C-029 T1 (reliops_v3): a fix must be proven by re-running the read that showed the fault; restore and retry if not",
    "T1_DRIVER": "C-033 T1 v2 (reliops_v3, needs TRANSACTIONAL_FIX): the driver checks the namespace health after a fix and restores it if worse or no effect",
    "FINAL_MODEL": "C-030 M1 (reliops_v3, exploratory): one call to a stronger model writes the final diagnosis",
    "DIAG_VOTE": "C-031 S1 (reliops_v3): three independent diagnosis drafts, one call picks the best supported",
    "D1_PREDICT": "C-036 (reliops_v5): before the diagnosis is submitted, one prediction is checked by a read the driver runs; keep or revise",
    "FIX_FAMILIES": "C-037 (reliops_v5, needs TRANSACTIONAL_FIX): every restore names the routed procedure's ordered fix families; try the next one",
    "ADAPTIVE_WAIT": "C-038 (reliops_v5, with TRANSACTIONAL_FIX): wait for rollouts to settle (30-180 s) before a proof read or driver verdict",
    "DX_GATE": "C-039 (reliops_v6): numbered observations; the diagnosis is a JSON object the driver checks against them (quotes, location, one alternative ruled out, every anomaly addressed, rule-out reads run) before it is submitted",
    "COMPARE": "C-040 (reliops_v6, needs DX_GATE): after the gate passes, the blamed object is compared with the other objects of its kind; differing shared fields are shown",
    "PROC_STEPS": "C-041 (reliops_v6, needs DX_GATE and ROUTING): a loaded procedure is released one step at a time, after each step's reads",
    "CASE_BOARD": "C-042 (reliops_v6, needs DX_GATE): a board of anomalies, kinds read and missing rule-out reads after every observation",
    "STUBS": "C-043 (reliops_v6, needs DX_GATE): observations older than the last 6 sent as one-line stubs; reopen(step) shows one again",
    "CHALLENGER": "C-044 (reliops_v6, needs DX_GATE): a blind second opinion (no diagnosis shown) names a cause and one read; the driver runs it",
    "OPENING": "C-045 (reliops_v6, needs DX_GATE): the same generic reads (pods, events, main kinds) before the first model turn",
    "DX_VOTE": "C-046 (reliops_v6, needs DX_GATE): two more diagnosis drafts; if they blame different objects, one describe each and a pick",
    "WIDE_SCOPE": "C-049 (reliops_v7): before the first diagnosis turn the driver reads what lies outside the namespace (webhooks, RBAC bindings, cluster DNS, nodes, namespace policies) and shows one block",
    "FIX_RULES": "C-050 (reliops_v7): general fix rules at the start of the mitigation stage (namespace-wide rules, Job sidecars, stuck rollouts)",
    "ADMISSION_DIFF": "C-052 (reliops_v8): one pod per workload compared with its controller template; each difference attributed (default, LimitRange, mutating webhook, unknown)",
    "ADMISSION_DRYRUN": "C-053 (reliops_v8, with ADMISSION_DIFF): a pod from each template through admission with a server-side dry run (nothing stored)",
    "EFFECTS_SWEEP": "C-054 (reliops_v8): Warning events of other namespaces and unfinished deletions with finalizers, shown before the first turn",
    "SWEEP": "C-055 (reliops_v8): the driver reads all nine categories, scores them in code and shows the top three; a no-fault diagnosis is sent back once if any category fired",
    "SWEEP_UNRANKED": "C-056 (reliops_v8, needs SWEEP): the same sweep, fired categories listed alphabetically without scores (control)",
    "FINISH_GUARD": "C-058 (reliops_v9): one notice near the action or time limit; after the limit no driver check holds a submit back, and the driver submits for the model if it still does not",
    "FORMAT_REPAIR": "C-059 (reliops_v9): near-miss replies read as the action, error messages name the broken rule, failed replies dropped from what the model sees",
    "WRITE_TRUTH": "C-060 (reliops_v10, reliops_v13): only a state-changing request that ran and was not refused counts as a write",
    "CMD_REPAIR": "C-061 (reliops_v10, reliops_v13): a missing kubectl prefix is added, ; and && split only between reads, refused commands do not use up the action budget",
    "QUOTA_NUDGE": "C-062 (reliops_v10, reliops_v13): after an accepted quota or limit write, a dry run of each short Deployment's pod, then a rollout restart",
    "ROUTER": "C-067 (reliops_v13): the code router loads read-only blocks from eight signals in the stage-start snapshot; mode from REACT_V1_ROUTER_MODE (code, adaptive, oracle, random, union)",
    "ASK_EVIDENCE": "C-068 (reliops_v13): the model can ask for a topic read, answered by the driver as OK, EMPTY or UNREADABLE (at most 3 per stage)",
    "ASK_CAPABILITY": "C-069 (reliops_v13): the model can ask for a read-only block by name; granted from the late-load list only (at most 2 per stage)",
    "FORCED_QUESTIONS": "C-070 (reliops_v13): a closed-choice question by class before a diagnosis is accepted; REACT_V1_FORCED_MODE is advise (default) or gate",
    "CHAOS_RESOURCE_CHECK": "C-071 (reliops_v13): a read-only block listing chaos experiments that target the namespace (Chaos Mesh, LitmusChaos)",
    "OWNER_CHAIN": "C-072 (reliops_v13): a read-only block with each workload's owner, release-tool marks, spec managers and the Argo CD or Flux objects that reconcile it",
    "TELEMETRY_HEALTH": "C-073 (reliops_v13): a read-only block on metrics samples per pod (missing, stale, CONTRADICTED) and the monitors that scrape the namespace",
    "LAYER_ATTRIBUTE": "C-074 (reliops_v13): a read-only block naming the layer the evidence points to (chaos, control plane, node, add-on, cloud, namespace)",
    "NETWORK_PATH": "C-075 (reliops_v13): a read-only block joining each Service to its pods, endpoints, ports and NetworkPolicies; no traffic sent",
    "CP_HEALTH": "C-076 (reliops_v13): a read-only block with /readyz and /livez checks, node conditions and node lease age",
    "RESIDUAL_SWEEP": "C-077 (reliops_v13): records what is still abnormal at each mitigation submit; shows nothing to the model",
    "FINAL_MODEL_R2": "C-078 (reliops_v13, harness fix): FINAL_MODEL with its model id from REACT_V1_FINAL_MODEL_ID; not with FINAL_MODEL",
    "EVENTS_NEWEST": "C-079 (reliops_v13, harness fix): the typed get_events reply is shown newest first",
    "STOP_RULE": "C-081 (reliops_v13, tier 2): at a mitigation submit, lists what is still abnormal that was abnormal at the start and what is new; REACT_V1_STOP_RULE_MODE is advise (default) or gate (held once)",
    "PER_FAULT_VERIFY": "C-082 (reliops_v13, tier 2): one verdict per cause the diagnosis names, at the mitigation submit; REACT_V1_PER_FAULT_VERIFY_MODE advise (default) or gate",
    "MULTI_CAUSE_LEDGER": "C-083 (reliops_v13, tier 2): with abnormal objects in two or more workloads, one question asks for a ledger of causes before the diagnosis is accepted; REACT_V1_MULTI_CAUSE_LEDGER_MODE advise (default) or gate",
    "CAUSE_OBJECT_FIX": "C-084 (reliops_v13, tier 2): when a quota or policy object is named as the cause, a first change elsewhere gets a note (gate: one hold); an admission dry run follows a change to it; REACT_V1_CAUSE_OBJECT_FIX_MODE",
    "FRESH_CHILD_PROOF": "C-085 (reliops_v13, tier 2): proves a fix by an object created after it and an admission dry run; REACT_V1_FRESH_CHILD_PROOF_MODE advise (default) or gate; REACT_V1_FRESH_CHILD_ACTIONS read (default) or recreate (deletes one pod)",
    "WRITE_GUARD": "C-086 (reliops_v13, tier 2): a note (gate: a refusal, twice per owner) before a change an Argo CD, Flux or operator owner will put back; REACT_V1_WRITE_GUARD_MODE advise (default) or gate",
    "ESCALATE_PACKET": "C-087 (reliops_v13, tier 2): when the control plane, an add-on or the cloud is the layer, shows an escalation packet (gate: writes refused, the packet is submitted); REACT_V1_ESCALATE_PACKET_MODE",
    "CHANGE_TIMELINE": "C-088 (reliops_v13, plan 43): shows the newest creations and ConfigMap and Secret writes of the namespace in time order with the first abnormal time; read-only",
    "BATCH_SCHEDULE_AUDIT": "C-089 (reliops_v13, plan 43): flags suspended or never-scheduled CronJobs, failed or overdue Jobs, held StatefulSet rollouts and PodDisruptionBudgets that allow nothing; read-only",
    "SECRET_FRESHNESS": "C-090 (reliops_v13, plan 43): pods that read a ConfigMap or Secret before its last write (env consumers stale, volumes refresh in place); metadata only, no value; read-only",
    "REVERT_WATCH": "C-091 (reliops_v13, plan 43): reads a changed object before, after and again after one settle wait, and names a field an owner put back (field paths only, no value); REACT_V1_REVERT_WATCH_MODE advise (default) or gate (held once)",
    "PATH_VERIFY": "C-092 (reliops_v13, plan 43): after a change tied to a Service, reads the hop (selector, ready endpoints, targetPort against pod ports); no traffic; REACT_V1_PATH_VERIFY_MODE advise (default) or gate",
    "GENERATION_PROOF": "C-093 (reliops_v13, plan 43): for a changed workload or custom resource, observedGeneration equals generation and the object is Ready; REACT_V1_GENERATION_PROOF_MODE advise (default) or gate",
    "ADDON_NODE_PROOF": "C-094 (reliops_v13, plan 43): kube-system DaemonSets and Deployments and nodes the diagnosis names, read twice one settle wait apart; REACT_V1_ADDON_NODE_PROOF_MODE advise (default) or gate",
    "CAUSAL_ORDER": "C-095 (reliops_v13, plan 43): orders the abnormal workloads by the time each turned abnormal and shows the earliest beside the diagnosis; advise only, never holds a submit",
    "NO_FAULT_GUARD": "C-096 (reliops_v13, plan 43): on a namespace with nothing abnormal and every signal clean, the first change is held once; REACT_V1_NO_FAULT_GUARD_MODE advise (default: a note) or gate",
    "DECOY_REJECT": "C-097 (reliops_v13, plan 43): the first change to a workload abnormal at the start and not named in the diagnosis is held once; REACT_V1_DECOY_REJECT_MODE advise (default: a note) or gate",
    "RESTART_COMPARE": "C-098 (reliops_v13, plan 43): when the diagnosis names an unread object, the diagnosis stage restarts once with the router's union bundle and the two diagnoses are compared; REACT_V1_RESTART_COMPARE_MODE advise (default) or gate; caps REACT_V1_RESTART_MAX, _MIN_ACTIONS, _MIN_S, _BUNDLE_MAX",
    "CLAIM_CHECK_WIRE": "C-099 (reliops_v13, plan 43): hands the diagnosis' claims to the claim checker of plan 41 when one is registered and records its verdict; without one it records the claims only",
    "OBS_CUT": "C-057 (reliops_v8): observations over 8,000 characters keep their first 6,000 and last 2,000 with a marker",
}
SWITCH_AGENT = "reliops_v2"                       # the default agent with switches (UI)
SWITCH_AGENTS = ("reliops_v2", "reliops_v3", "reliops_v5", "reliops_v6", "reliops_v7", "reliops_v8", "reliops_v9", "reliops_v10", "reliops_v13")   # every agent that reads REACT_V1_* switches (v3: ReliOps plan 22; v5: plan 27)
OUR_AGENTS = ("reliops_v1", "reliops_v2", "reliops_v3", "reliops_v5", "reliops_v6", "reliops_v7", "reliops_v8", "reliops_v9", "reliops_v10", "reliops_v13")


def clean_switches(raw) -> list[str]:
    """A list of switch names, validated against AGENT_SWITCHES and de-duplicated in the canonical order."""
    names = [str(x).strip().upper() for x in (raw or []) if str(x).strip()]
    known = all_switches()
    unknown = [n for n in names if n not in known]
    if unknown:
        raise ValueError(f"unknown agent switch {unknown[0]!r} on branch {reliops_branch()}; known: {', '.join(known)}")
    return [n for n in known if n in names]


# Ready-made agent variants for the queue's "Add steps for many agents" list (docs/plan/12-agent-ladder.md in the ReliOps repo,
# which also generates whole queues from the same recipes with scripts/make_ladder_queues.py). The id is the config label that
# is stamped on every run of the variant, so the Results table keeps the variants apart.
_BASE = ["TOKEN_LOG", "EMPTY_SUBMIT_GUARD"]
_B2 = _BASE + ["OPTIONAL_ARGS"]
# Round 2 main design: every switch alone on B2 ("one on") and every switch removed from ALL ("one off").
_R2_SWITCHES = ["FAULT_EXISTS", "SOAK", "SELFCHECK", "LEDGER", "VERIFY_UNDO", "HEALTH_SWEEP", "CHANGE_DIFF", "OUTPUT_TRIM"]
_ALL = _B2 + _R2_SWITCHES


def _variant(id_: str, group: str, agent_id: str, space: str, switches: list[str], help_: str, needs_notes: bool = False) -> dict:
    return {"id": id_, "group": group, "agent_id": agent_id, "action_space": space, "switches": switches, "help": help_,
            "needs_notes": needs_notes}


# Round 4 (ReliOps plan 18): the 2 x 2 x 2 design of REF (C-023), EXCAP (C-024) and FLOW (C-025) on A, the R3 variant with
# procedures v2 and route review. "R4 A" is A again, run beside the others so every comparison is paired on the same
# machine and agent code.
_R4_A = _B2 + ["ROUTING", "ROUTE_REVIEW", "FLAT_ARGS", "PROC_V2"]
_R4_COMBOS = [(), ("REF",), ("EXCAP",), ("FLOW",), ("REF", "EXCAP"), ("REF", "FLOW"), ("EXCAP", "FLOW"), ("REF", "EXCAP", "FLOW")]


VARIANT_PRESETS = [
    _variant("V0", "Controls", "reliops_v1", "typed+shell", [], "frozen react_v1, re-run in the same batch to show day-to-day drift"),
    _variant("a", "Controls", "reliops_v2", "typed+shell", ["TOKEN_LOG"], "noise-floor control: behaves like V0, so a minus V0 is run-to-run noise"),
    _variant("B", "Controls", "reliops_v2", "typed+shell", _BASE, "base of the ladder: logging plus the empty-diagnosis guard"),
    _variant("c1 OPTIONAL_ARGS", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["OPTIONAL_ARGS"], "pass previous, tail and container through"),
    _variant("c2 FAULT_EXISTS", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["FAULT_EXISTS"], "say a fault exists"),
    _variant("c3 BUDGET_AWARE", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["BUDGET_AWARE"], "show actions used and time left"),
    _variant("c4 SURVEY", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["SURVEY"], "survey every object first"),
    _variant("c5 LEDGER", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["LEDGER"], "hypothesis ledger with cited steps"),
    _variant("c6 SELFCHECK", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["SELFCHECK"], "evidence check before the diagnosis"),
    _variant("c7 SOAK", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["SOAK"], "wait and re-read after a fix"),
    _variant("c8 K8S_KNOWLEDGE", "One switch on B", "reliops_v2", "typed+shell", _BASE + ["K8S_KNOWLEDGE"],
             "reviewed Kubernetes notes; refuses to run until knowledge/k8s_notes.md exists", needs_notes=True),
    _variant("t1 typed", "Typed menu", "reliops_v2", "typed", _BASE, "B on the typed action menu"),
    _variant("t2 typed+CATALOGUE_V2", "Typed menu", "reliops_v2", "typed", _BASE + ["CATALOGUE_V2"], "typed menu plus patch, delete and exec actions"),
    _variant("p1 LEDGER+SELFCHECK", "Pairs", "reliops_v2", "typed+shell", _BASE + ["LEDGER", "SELFCHECK"], "F2 with F3"),
    _variant("p2 SURVEY+LEDGER", "Pairs", "reliops_v2", "typed+shell", _BASE + ["SURVEY", "LEDGER"], "survey with the ledger"),
    _variant("p3 SOAK+SELFCHECK", "Pairs", "reliops_v2", "typed+shell", _BASE + ["SOAK", "SELFCHECK"], "soak with the self-check"),
    # Round 2 (ReliOps docs/plan/15-round-2-run-plan.md); same recipes as scripts/make_ladder_queues.py --round 2
    _variant("R2 NULL", "Round 2", "reliops_v2", "typed+shell", ["NULL_AGENT"], "calibration: do-nothing agent"),
    _variant("R2 B2", "Round 2", "reliops_v2", "typed+shell", _B2, "new base: B plus optional arguments"),
    _variant("R2 ALL", "Round 2", "reliops_v2", "typed+shell", _ALL, "B2 plus all eight round-2 switches"),
    # Round 3 trial (ReliOps change C-014): compared with "R2 B2" on the same dev-12 pairs.
    _variant("R3 B2 +ROUTING", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING"],
             "B2 plus triage, a problem category and its general procedure (C-014)"),
    _variant("R3 B2 +ROUTING +REVIEW", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING", "ROUTE_REVIEW"],
             "ROUTING plus a review of the route before the diagnosis is accepted (C-016)"),
    _variant("R3 B2 +ROUTING +MULTI", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING", "ROUTE_MULTI"],
             "ROUTING plus one or several procedures depending on where the abnormal things are (C-017)"),
    # C-019: the model writes arguments next to "action"; the old parser dropped them. Control and treatment both get the fix.
    _variant("R3 B2 +FLAT", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["FLAT_ARGS"],
             "B2 plus tolerant argument parsing (C-019): the control for the +FLAT routing variants"),
    _variant("R3 B2 +ROUTING +FLAT", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING", "FLAT_ARGS"],
             "ROUTING (C-014) with tolerant argument parsing (C-019)"),
    _variant("R3 B2 +ROUTING +REVIEW +FLAT", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING", "ROUTE_REVIEW", "FLAT_ARGS"],
             "ROUTING plus route review (C-016) with tolerant argument parsing (C-019)"),
    _variant("R3 B2 +ROUTING +MULTI +FLAT", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING", "ROUTE_MULTI", "FLAT_ARGS"],
             "ROUTING plus one-or-several procedures (C-017) with tolerant argument parsing (C-019)"),
    # C-020: procedures v2. Compare with "R3 B2 +ROUTING +FLAT" (same agent, old procedures).
    _variant("R3 B2 +ROUTING +FLAT +PROCV2", "Round 3 trial", "reliops_v2", "typed+shell", _B2 + ["ROUTING", "FLAT_ARGS", "PROC_V2"],
             "ROUTING with procedures v2 (C-020) and tolerant argument parsing (C-019)"),
    _variant("R3 B2 +ROUTING +REVIEW +FLAT +PROCV2", "Round 3 trial", "reliops_v2", "typed+shell",
             _B2 + ["ROUTING", "ROUTE_REVIEW", "FLAT_ARGS", "PROC_V2"],
             "procedures v2 (C-020) plus route review (C-016), tolerant argument parsing (C-019)"),
] + [_variant("R4 A" + "".join(f" +{x}" for x in combo), "Round 4: REF / EXCAP / FLOW", "reliops_v2", "typed+shell",
              _R4_A + list(combo),
              "A = procedures v2 + route review" + ("".join(f" + {x}" for x in combo) or " (re-run beside the R4 variants)")
              + " (ReliOps plan 18, C-023 to C-025)")
     for combo in _R4_COMBOS] \
  + [_variant("R4 B2 +FLAT", "Round 4: REF / EXCAP / FLOW", "reliops_v2", "typed+shell", _B2 + ["FLAT_ARGS"],
              "plain control without routing, run beside the R4 variants (in R3 it fixed more than every routing variant)")] \
  + [_variant(f"R2 B2 +{f}", "Round 2: one switch on B2", "reliops_v2", "typed+shell", _B2 + [f], f"B2 plus {f} only")
     for f in _R2_SWITCHES] \
  + [_variant(f"R2 ALL -{f}", "Round 2: one switch off ALL", "reliops_v2", "typed+shell", [x for x in _ALL if x != f], f"ALL without {f}")
     for f in _R2_SWITCHES]


AGENTS = [
    {
        "id": "reliops_v1", "label": "ReliOps v1 (ours, typed)", "action_space": "typed",
        "desc": "Our own agent. The model can only call a fixed list of safe, typed actions "
                "(restart, scale, roll back, patch config) — never a free shell command.",
    },
    {
        "id": "reliops_v1", "label": "ReliOps v1 (ours, typed + guarded shell)", "action_space": "typed+shell",
        "desc": "Same agent, with a guarded shell tool added — can run arbitrary kubectl commands "
                "too, routed through SREGym's own safety runner. In the pilot this arm scored "
                "53% end-to-end vs the typed-only arm's 33% (n=15 each).",
    },
    {
        "id": "reliops_v2", "label": "ReliOps v2 (ours, typed + guarded shell, switches)", "action_space": "typed+shell",
        "desc": "ReliOps v1 plus opt-in switches (tick them below). With none ticked it behaves exactly like v1. "
                "Name the variant in the config label; every run records which switches were on.",
    },
    {
        "id": "reliops_v2", "label": "ReliOps v2 (ours, typed, switches)", "action_space": "typed",
        "desc": "Same as above with the typed action menu only (tick CATALOGUE_V2 for the richer typed menu).",
    },
    {
        "id": "reliops_v13", "label": "ReliOps package (reliops_v13, typed + guarded shell, switches)", "action_space": "typed+shell",
        "desc": "The reliops_agent package of the branch this machine runs (pick it under Setup). New variants on a branch are "
                "extra switches here: add a queue step with this agent and tick them.",
    },
    {
        "id": "stratus", "label": "STRATUS (multi-agent reference)", "action_space": None,
        "desc": "A published multi-agent reference system (xlab-uiuc/stratus) — the external "
                "baseline we compare against, not something we built.",
    },
    {
        "id": "mini-sre", "label": "mini-sre (raw bash ReAct)", "action_space": None,
        "desc": "SREGym's own built-in baseline agent, not ours — raw shell access, no typed tool "
                "list at all. A simple reference point for how much a tool catalogue matters.",
    },
    {
        "id": "gemini", "label": "Gemini CLI (general coding agent)", "action_space": None,
        "desc": "Google's general-purpose coding CLI, pointed at the same problem — not an "
                "SRE-specific agent, another reference point.",
    },
    {
        "id": "opencode", "label": "OpenCode (general coding agent)", "action_space": None,
        "desc": "A general-purpose open-source coding agent, same idea as Gemini CLI — not "
                "SRE-specific.",
    },
    {
        "id": "autosubmit", "label": "autosubmit (plumbing check only, no real intelligence)", "action_space": None,
        "desc": "Submits immediately with no real diagnosis. Checks that the cluster/harness "
                "plumbing works end to end — not a real test of any agent.",
    },
]

MODEL_PRESETS = [
    "gemini/gemini-3.5-flash-lite",
    "gemini/gemini-3.8-flash",
]

DEFAULT_PROBLEMS = [
    "configmap_drift_hotel_reservation",
    "revoke_auth_mongodb-1",
]


def reliops_dir() -> Path:
    return DEFAULT_WORKDIR / "ReliOps"


def sregym_dir() -> Path:
    return reliops_dir() / "external" / "envs" / "sregym"


def lab_dir() -> Path:
    """This tool's own project root (reliops-lab/ — the folder with backend/, frontend/, README.md
    in it), as opposed to reliops_dir(), the separately *cloned* copy of the main ReliOps repo this
    tool drives. Two different folders on purpose (this one is the GUI's own code; that one is the
    benchmark it's testing), but both used to have their own `.env`, and only the clone's was ever
    read — so a key saved in the one .env a person actually has open in their editor (this one,
    lab_env_path()) silently went nowhere. lab_env_path() is now the primary source precisely
    because it's the file next to backend/ and frontend/, not a path nobody is looking at."""
    return Path(__file__).resolve().parent.parent


def lab_env_path() -> Path:
    return lab_dir() / ".env"


def default_firebase_key_path() -> Path:
    """Where this tool suggests saving a shared Firebase service-account key — right next to this
    project's own .env, so "save the file next to the folder you already have open" is the whole
    instruction (README's "Shared results" section)."""
    return lab_dir() / "firebase-service-account.json"


def merged_env_vars() -> dict[str, str]:
    """Everything the Lab reads from a .env comes from this tool's own file (lab_env_path(), next to
    backend/), and from nowhere else. The cloned ReliOps repo's .env (reliops_dir()/.env, under
    reliops-lab-workdir) is NOT read any more: a stale line left in it (an old key, AGENT_API_BASE,
    a switch) used to leak into runs without anyone seeing it, because that file is not the one a
    person has open. Only Setup touches the clone's .env, and only to hand scripts/quickstart.sh the
    model keys it insists on finding there (_sync_model_keys_to_clone)."""
    return read_env_file(lab_env_path())


_key_counter = 0


def pool_target(pool: list[dict]) -> str:
    """The variable a run's chosen key is copied into: the one the agent actually reads."""
    return "GEMINI_API_KEY" if pool and all(GEMINI_FAMILY_RE.match(k["var"]) for k in pool) else pool[0]["var"]


def key_pool(env_vars: dict[str, str]) -> list[dict]:
    """Optional round-robin over several API keys. Off unless the .env names a pool:

        RELIOPS_KEY_POOL=GEMINI_API_KEY,GEMINI_API_KEY_2,GEMINI_API_KEY_3
        RELIOPS_KEY_OWNERS=omar,sara,ahmed        (optional, same order; shown in the log and stored on each run)

    Each run gets the next key in the list copied into the variable the agent reads (GEMINI_API_KEY for Gemini keys,
    otherwise the first name in the list).
    Returns [{var, owner, value}] for the listed variables that have a value. The secret is never logged or stored;
    a run records only its slot and owner."""
    names = [n.strip() for n in (env_vars.get("RELIOPS_KEY_POOL") or "").split(",") if n.strip()]
    owners = [o.strip() for o in (env_vars.get("RELIOPS_KEY_OWNERS") or "").split(",")]
    pool = []
    for i, n in enumerate(names):
        if env_vars.get(n):
            pool.append({"var": n, "owner": owners[i] if i < len(owners) and owners[i] else n, "value": env_vars[n]})
    return pool


# Key health. The app wires these in (it owns the store): a function returning {var: {"status", "until"}} and a
# function that records a change. Only variable names and owners are ever stored, never the secret.
KEY_STATE_PROVIDER = None
KEY_EVENT_SINK = None

_DEAD_RE = re.compile(r"PERMISSION_DENIED|API_KEY_INVALID|API key not valid|ACCOUNT_STATE_INVALID|CONSUMER_SUSPENDED|has been suspended", re.I)
# A rejected credential (HTTP 401) is a different failure from a rate limit. Whether it means "this key is bad" depends on
# where the request went: through a custom AGENT_API_BASE it is that gateway rejecting the key, not Google.
_AUTH_RE = re.compile(r"AuthenticationError|Invalid credential|UNAUTHENTICATED", re.I)
_LIMIT_RE = re.compile(r"RESOURCE_EXHAUSTED|RateLimitError|\b429\b|quota exceeded|exceeded your current quota", re.I)
_DAILY_RE = re.compile(r"PerDay|per day|daily|RequestsPerDay", re.I)
_MINUTE_RE = re.compile(r"PerMinute|per minute|RPM", re.I)


def _next_pacific_midnight(now: float) -> float:
    """Gemini's daily quota resets at midnight Pacific time; fall back to +24h where tz data is missing."""
    try:
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        la = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles"))
        nxt = (la + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        return nxt.timestamp()
    except Exception:  # noqa: BLE001
        return now + 24 * 3600


# A run's log holds the cluster's own text beside the model library's: an application's "Invalid Credentials" trace, a database's
# "unauthenticated connection" message, a duration of 429.98 s. Only the model library's error lines, and the lines of the error
# body that follows one, are read for a key problem (3 Dec 2026: 11 working keys of 45 had been marked dead from such text).
_MODEL_ERR_RE = re.compile(r"litellm\.[\w.]*(?:Error|Exception)|(?:[Gg]emini|[Vv]ertex_?[Aa][Ii]\w*)Exception|openai\.\w*Error"
                           r"|(?:Client|Server) error '\d{3}[^']*' for url 'https://generativelanguage")
# the start of the next log record: the error body is over
_LOG_RECORD_RE = re.compile(r"^\s*(?:\[\d\d/\d\d/\d\d |\[\d\d:\d\d:\d\d\]|\d\d:\d\d:\d\d - |\d{4}-\d\d-\d\d[ T]|(?:INFO|DEBUG|WARNING|ERROR)\b"
                            r"|\[(?:agent|key|retry|build)\])")
_ERROR_BODY_LINES = 60


class ModelErrorLines:
    """Fed a run's log line by line; true for a line that is part of an error of the model API."""

    def __init__(self):
        self.left = 0

    def __call__(self, line: str) -> bool:
        if _MODEL_ERR_RE.search(line):
            self.left = _ERROR_BODY_LINES
            return True
        if self.left and _LOG_RECORD_RE.match(line):
            self.left = 0
        if not self.left:
            return False
        self.left -= 1
        return True


def model_error_text(log_text: str) -> str:
    """The lines of a run's log that are part of a model API error."""
    seen = ModelErrorLines()
    return "\n".join(line for line in (log_text or "").splitlines() if seen(line))


def classify_key_problem(text: str, now: float | None = None, via_custom_base: bool = False) -> dict | None:
    """Reads a chunk of a run's output for a key problem. A heuristic on the provider's error wording, not a probe:
    - dead: the provider says the key or its account is invalid or suspended (stays out until a person clears it)
    - exhausted: a rate or quota error. Daily wording rests the key until the next Pacific midnight, per-minute wording
      for 2 minutes, anything else for an hour."""
    now = time.time() if now is None else now
    if _DEAD_RE.search(text):
        return {"status": "dead", "until": None, "reason": _DEAD_RE.search(text).group(0)}
    if not via_custom_base and _AUTH_RE.search(text):
        return {"status": "dead", "until": None, "reason": _AUTH_RE.search(text).group(0)}
    if _LIMIT_RE.search(text):
        if _DAILY_RE.search(text):
            until = _next_pacific_midnight(now)
        elif _MINUTE_RE.search(text):
            until = now + 120
        else:
            until = now + 3600
        return {"status": "exhausted", "until": until, "reason": _LIMIT_RE.search(text).group(0)}
    return None


def run_incomplete(row: dict | None) -> bool:
    """True when a run produced no usable result: no result row at all, SREGym marked it incomplete or its deploy failed,
    or the row carries neither a diagnosis nor a mitigation outcome (a real log showed SREGym writing such a row after
    three failed deploys and still ending with "Benchmark complete")."""
    if row is None or row.get("run_status") == "incomplete" or _as_bool(row.get("deploy_failed")) is True:
        return True
    return _as_bool(row.get("Diagnosis.success")) is None and _as_bool(row.get("Mitigation.success")) is None


def max_incomplete_streak(env_vars: dict[str, str]) -> int:
    """How many incomplete runs in a row stop a queue (RELIOPS_MAX_INCOMPLETE, default 3, 0 turns the stop off).
    Incomplete runs are never counted as failures in the results; this only protects the night from a broken setup."""
    try:
        return max(0, int((env_vars.get("RELIOPS_MAX_INCOMPLETE") or "3").strip()))
    except ValueError:
        return 3


def max_external_retries(env_vars: dict[str, str]) -> int:
    """How many times one cell is tried again, inside the same pass, when its run died for an outside reason (a rejected or
    exhausted key, empty replies from the model): RELIOPS_RETRY_EXTERNAL, default 2, 0 turns it off. Such a retry is not
    counted toward the incomplete-runs-in-a-row stop. Cluster faults and unknown causes are never retried."""
    try:
        return max(0, int((env_vars.get("RELIOPS_RETRY_EXTERNAL") or "2").strip()))
    except ValueError:
        return 2


# Wording SREGym's own output uses when the cluster could not be made ready (read from real logs, see the tests).
_NODE_TIMEOUT_RE = re.compile(r"Timed out after \d+s waiting for (?:node )?(\S+?) to become Ready")
_PODS_TIMEOUT_RE = re.compile(r"Not all pods in namespace '([^']+)' reached the Ready state")
_CLEANUP_RE = re.compile(r"Cleanup failed; refusing to retry|cleanup did not (?:terminate|finish)", re.I)
_ABORT_RE = re.compile(r"Benchmark campaign aborted: ([\s\S]{0,200})")
# The agent's own wording when the model returned nothing usable (read from a real log, see the tests).
_MODEL_EMPTY_RE = re.compile(r"model call unusable|ended without\s+submission:\s+model_failure", re.I)
_JUDGE_PREFLIGHT_RE = re.compile(r"pre-flight check (?:failed|error)|pre-flight[^\n]{0,40}\bfail", re.I)
_API_BASE_RE = re.compile(r"agent_api_base:\s*(\S+?),")
# The agent could not start at all. SREGym's own wording (main.py): "Agent 'x' not found in registry" when agents.yaml has no entry,
# Python's "No module named 'clients.x'" when the agent image was built without our code.
_AGENT_UNKNOWN_RE = re.compile(r"Agent '([\w.-]+)' not found in registry")
_AGENT_NOMODULE_RE = re.compile(r"No module named ['\"]?(clients\.[\w.]+)")
# The machine's own internet failed: DNS for a public host (Helm downloads its charts from github.com on every deploy, and the
# WSL resolver sometimes times out), or a dropped TLS connection to the model API.
_NETWORK_RE = re.compile(
    r"lookup\s+(?:[\w-]+\.)+(?:com|io|org|net|dev|app)\s+on\s+[\d.:a-f]+:\s*(?:read\s+udp[^\n]*?)?(?:i/o timeout|no such host|server misbehaving)"
    r"|Temporary failure in name resolution|UNEXPECTED_EOF_WHILE_READING|GeminiException\s*-\s*\[SSL", re.I)
_AGENT_EXIT_RE = re.compile(r"Agent process exited with return code (-?\d+)")
_LAST_ERROR_RE = re.compile(r"^.*?\b((?:[\w.]+\.)?\w*(?:Error|Exception)\b[^\n]*)$", re.M)
_DEPLOY_FAILED_RE = re.compile(r"start_problem failed|deploy attempts? failed", re.I)
_DEPLOY_ATTEMPT_RE = re.compile(r"deploy attempt (\d+)/(\d+)")
# A pod listed as blocking with a "deleting=" stamp is stuck in Terminating: "name (phase=Running; node=kind-worker3; ... deleting=...".
_STUCK_POD_RE = re.compile(r"([a-z0-9][a-z0-9.-]*)\s+\(phase=\w+;\s*node=([\w.-]+);(?:(?!\|)[\s\S])*?deleting=")


def classify_incomplete(log_text: str) -> tuple[str, str]:
    """Why a run ended incomplete, read from its own log: (kind, one-line reason).

    kind is "cluster" (the app could not be deployed because the cluster was not ready, so nothing more can run until it
    is fixed), "key" (the model key was rejected or ran out of quota), "model" (the model sent empty replies), "judge" (the
    judge model check failed), or "other".
    The wording of the log lines is SREGym's own; anything not recognised falls under "other"."""
    text = log_text or ""
    if not text.strip():
        return "other", "No log was recorded for this run."
    unknown = _AGENT_UNKNOWN_RE.search(text)
    if unknown:
        return "agent", (f"SREGym does not know the agent '{unknown.group(1)}' (it is not in agents.yaml). "
                         "In the ReliOps folder run: python3 scripts/apply_sregym_patches.py")
    nomodule = _AGENT_NOMODULE_RE.search(text)
    if nomodule:
        return "agent", (f"The agent image has no code for {nomodule.group(1).split('.')[1]} ({nomodule.group(1)} is missing). "
                         "In the ReliOps folder run: bash scripts/sync_agent.sh, then tick 'Force-build the agent image' for the next run")
    if _NETWORK_RE.search(text) and not _CLEANUP_RE.search(text) and not classify_key_problem(model_error_text(text)):
        what = ("DNS lookup of a public host timed out (Helm could not download its charts)" if re.search(r"lookup\s+\S+\s+on\s+", text)
                else "the connection to the model service dropped")
        return "network", f"The internet connection of this machine failed: {what}. The Lab waits for it to come back before the next run."
    if _DEPLOY_FAILED_RE.search(text) or _CLEANUP_RE.search(text):
        parts = []
        nodes = sorted({n for n in _NODE_TIMEOUT_RE.findall(text) if n != "nodes"})
        if nodes:
            parts.append(f"node{'s' if len(nodes) > 1 else ''} {', '.join(nodes)} did not become Ready")
        elif _NODE_TIMEOUT_RE.search(text):
            parts.append("the nodes did not become Ready")
        stuck = {(pod, node) for pod, node in _STUCK_POD_RE.findall(text)}
        if stuck:
            where = sorted({node for _, node in stuck})
            parts.append(f"{len(stuck)} kube-system pod{'s' if len(stuck) > 1 else ''} stuck in Terminating on {', '.join(where)}")
        elif _PODS_TIMEOUT_RE.search(text):
            parts.append("pods in " + ", ".join(sorted(set(_PODS_TIMEOUT_RE.findall(text)))) + " did not become Ready")
        tries = [int(k) for k, _ in _DEPLOY_ATTEMPT_RE.findall(text)]
        if tries:
            parts.append(f"the app failed to deploy {max(tries)} time{'s' if max(tries) > 1 else ''}")
        if _CLEANUP_RE.search(text):
            parts.append("cleanup did not finish, so the benchmark refused to go on with an uncertain cluster")
        if nodes or stuck or _PODS_TIMEOUT_RE.search(text) or _CLEANUP_RE.search(text):
            return "cluster", "Cluster not ready: " + "; ".join(parts) + "."
        return "other", "The app failed to deploy (see the log)."
    base = _API_BASE_RE.search(text)
    via_base = bool(base) and base.group(1).lower() not in ("unset", "none")
    key = classify_key_problem(model_error_text(text), via_custom_base=via_base)
    if key:
        word = "rejected" if key["status"] == "dead" else "out of quota"
        return "key", f"Model key {word} ({key['reason']})."
    if _JUDGE_PREFLIGHT_RE.search(text):
        return "judge", "The judge model check failed before the run started (see the log)."
    if _MODEL_EMPTY_RE.search(text):
        return "model", "The model returned empty replies, so the agent gave up (see the log)."
    abort = _ABORT_RE.search(text)
    if abort:
        return "other", "Benchmark aborted: " + re.sub(r"\s+", " ", abort.group(1)).strip()[:140]
    exited = [m for m in _AGENT_EXIT_RE.findall(text) if m != "0"]
    errors = _LAST_ERROR_RE.findall(text)
    if exited or errors:
        last = re.sub(r"\s+", " ", errors[-1]).strip()[:160] if errors else ""
        head = f"The agent process exited with return code {exited[-1]}" if exited else "The run ended without a result"
        return "other", head + (f". Last error in the log: {last}" if last else "") + " (see the log)."
    return "other", "The run ended without a result (see the log)."


def network_problems(hosts: list[str], timeout: float = 6.0) -> list[str]:
    """Hosts this machine cannot reach right now, as ["github.com (name lookup failed: ...)"]. A run needs github.com (Helm
    charts) and the model API; starting a 5 to 8 minute deploy while either is unreachable only produces an empty run."""
    bad = []
    for entry in hosts:
        host, _, port_s = entry.partition(":")
        port = int(port_s) if port_s else 443
        try:
            ip = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0]
        except OSError as e:
            bad.append(f"{entry} (name lookup failed: {e})")
            continue
        try:
            with socket.create_connection((ip, port), timeout=timeout) as raw:
                if port == 443:                       # a plain local gateway (http) has no TLS to check
                    with ssl.create_default_context().wrap_socket(raw, server_hostname=host):
                        pass
        except (OSError, ssl.SSLError) as e:
            bad.append(f"{entry} (connection failed: {type(e).__name__}: {str(e)[:80]})")
    return bad


def network_hosts(env_vars: dict[str, str], model: str) -> list[str]:
    hosts = ["github.com"]
    base = (env_vars.get("AGENT_API_BASE") or "").strip()
    if base:
        # keep a port that is not 443 (e.g. the paced key proxy on 127.0.0.1:8790): checking 127.0.0.1:443 waited forever
        u = urllib.parse.urlsplit(base if "://" in base else "https://" + base)
        port = u.port or (80 if u.scheme == "http" else 443)
        hosts.append(u.hostname if port == 443 else f"{u.hostname}:{port}")
    elif model.startswith("gemini/"):
        hosts.append("generativelanguage.googleapis.com")
    return hosts


def max_network_wait_min(env_vars: dict[str, str]) -> float:
    """How long a run waits for the internet to come back before the queue stops (RELIOPS_NET_WAIT_MIN, default 30; 0 = do not check)."""
    try:
        return max(0.0, float(env_vars.get("RELIOPS_NET_WAIT_MIN") or os.environ.get("RELIOPS_NET_WAIT_MIN") or 30))
    except ValueError:
        return 30.0


def agent_setup_problem(agent: str) -> str | None:
    """A problem with how our agent is installed in the SREGym clone that makes every run fail at once, or None.
    Only checked for our own agents and only when the clone is there (anything else is left to SREGym)."""
    if agent not in OUR_AGENTS:
        return None
    clone = sregym_dir()
    registry = clone / "agents.yaml"
    if not registry.is_file():
        return None
    try:
        if not re.search(rf"name:\s*{re.escape(agent)}\b", registry.read_text(encoding="utf-8")):
            return (f"SREGym's agents.yaml has no entry for {agent}. In the ReliOps folder run: python3 scripts/apply_sregym_patches.py "
                    "(and bash scripts/sync_agent.sh).")
    except OSError:
        return None
    if not (clone / "clients" / agent / "driver.py").is_file():
        return (f"The SREGym clone has no clients/{agent}/driver.py. In the ReliOps folder run: bash scripts/sync_agent.sh, "
                "then tick 'Force-build the agent image' for the next run.")
    return None


def cluster_node_problems(timeout: int = 15) -> list[str] | None:
    """Nodes that are not Ready right now, as ["kind-worker3 (NotReady)"]. None when it cannot be checked
    (no kubectl, no cluster answering), which is never treated as a problem."""
    if not shutil.which("kubectl"):
        return None
    try:
        r = subprocess.run(["kubectl", "get", "nodes", "--no-headers", "--request-timeout=10s"],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    rows = [line.split() for line in r.stdout.splitlines() if line.strip()]
    rows = [c for c in rows if len(c) >= 2]
    if not rows:
        return None
    return [f"{c[0]} ({c[1]})" for c in rows if not c[1].startswith("Ready")]


NODE_NAME_RE = re.compile(r"^[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?$")


def _node_exec(node: str, *cmd: str, timeout: int = 90) -> bool:
    """Runs a command inside a kind node container (docker exec). True when it succeeded. The node name comes from
    `kubectl get nodes` and is checked against a name pattern before it is used; the command is fixed by the caller."""
    if not NODE_NAME_RE.match(node) or not shutil.which("docker"):
        return False
    try:
        r = subprocess.run(["docker", "exec", node, *cmd], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def gate_cluster_nodes(out: list, grace_s: int = 60, heal_wait_s: int = 150, sleep=None) -> Iterator[str]:
    """The check before every run. Yields log lines; leaves the nodes that are still not Ready in `out` (empty = go ahead).

    1. All nodes Ready (or the cluster cannot be checked at all): nothing to do.
    2. Otherwise wait `grace_s` seconds, because nodes often settle by themselves after a restart.
    3. Still not Ready: restart containerd, then kubelet, inside each such node, once (the fix found on 9 Nov 2026 when a
       node reported 'container runtime is down' while containerd was alive), and wait `heal_wait_s` seconds.
    4. Still not Ready: the caller stops the queue. A run on a broken node costs about 30 minutes and gives no result.
    """
    sleep = sleep or time.sleep
    out.clear()
    bad = cluster_node_problems()
    if not bad:
        return
    yield (f"[check] cluster nodes not Ready: {', '.join(bad)}. Waiting up to {grace_s} s in case they are still settling.\n")
    waited = 0
    while waited < grace_s:
        sleep(10)
        waited += 10
        bad = cluster_node_problems()
        if bad is not None and not bad:
            yield "[check] all nodes are Ready now.\n"
            return
    names = [b.split(" ")[0] for b in (bad or []) if b]
    for n in names:
        yield f"[heal] {n}: restarting containerd, then kubelet (once).\n"
        ok = _node_exec(n, "systemctl", "restart", "containerd")
        sleep(20)
        ok = ok and _node_exec(n, "systemctl", "restart", "kubelet")
        if not ok:
            yield f"[heal] {n}: the restart did not work (docker exec failed).\n"
    waited = 0
    while waited < heal_wait_s:
        sleep(10)
        waited += 10
        bad = cluster_node_problems()
        if bad is not None and not bad:
            yield "[heal] all nodes are Ready again; the run goes ahead.\n"
            return
    out.extend(bad or ["the cluster is not answering"])


def key_looks_garbled(value: str) -> bool:
    """True when a key value carries text that is never part of a key (whitespace, quotes, '#').

    The length and the first characters are not checked: Google issues more than one key format
    (an 'AIza' key of 39 characters, and longer 'AQ.' keys), and both work.
    """
    return bool(value) and bool(re.search(r"""[\s"'#]""", value))


def preflight_warnings(env_vars: dict[str, str], model: str, agent: str, reliops: Path | None = None,
                       rebuilding: bool = False) -> list[str]:
    """Cheap checks before a campaign starts. Warnings only, never a block."""
    out: list[str] = []
    base = (env_vars.get("AGENT_API_BASE") or "").strip()
    if base:
        host = re.sub(r"^https?://", "", base).split("/")[0]
        google = host.endswith("googleapis.com")
        note = ""
        if model.startswith("gemini/") and not google:
            note = f" The model is {model}, so the agent will send Gemini requests to {host} with a key that host may not accept (a 401 'Invalid credential' is the usual sign)."
        out.append(
            f"[check] AGENT_API_BASE is set ({host}). SREGym then lets the agent reach only that host, and every model call goes there."
            f"{note} If you did not mean to use a gateway, remove AGENT_API_BASE (and AGENT_API_KEY) from the .env files and from your shell."
        )
    gk = (env_vars.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if model.startswith("gemini/") and key_looks_garbled(gk):
        out.append(f"[check] GEMINI_API_KEY contains a space, a quote or a '#' (it starts with {gk[:4]}... and has {len(gk)} characters). "
                   f"A key never contains those, so the line in the .env probably carries extra text. Google will reject it.")
    try:
        pkg = {"reliops_v2": "react_v2", "reliops_v3": "react_v3", "reliops_v5": "react_v3_r5", "reliops_v6": "react_v4", "reliops_v7": "react_v7", "reliops_v8": "react_v8", "reliops_v9": "react_v9", "reliops_v10": "react_v10"}.get(agent, "react_v1")
        driver = (reliops or reliops_dir()) / "agent" / pkg / "driver.py"
        if agent == "reliops_v13":                  # the package lives at the top of the repository, not under agent/ (plan 40)
            pkg, driver = "reliops_agent", (reliops or reliops_dir()) / "reliops_agent" / "driver.py"
        if agent in OUR_AGENTS and not rebuilding and driver.exists() and shutil.which("docker"):
            r = subprocess.run(["docker", "image", "inspect", "-f", "{{.Created}}", "sregym-agent-base:latest"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                from datetime import datetime
                created = docker_created(r.stdout)
                if driver.stat().st_mtime > created.timestamp():
                    out.append(f"[check] the agent image looks older than {'' if pkg == 'reliops_agent' else 'agent/'}{pkg}/driver.py. Run scripts/sync_agent.sh and tick "
                               "'Force-build the agent image' for the next run, or the old driver code runs.")
    except Exception:  # noqa: BLE001  best effort only
        pass
    return out


def key_available(var: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    st = (KEY_STATE_PROVIDER() if KEY_STATE_PROVIDER else {}).get(var)
    if not st or st.get("status") in (None, "ok"):
        return True
    if st["status"] == "dead":
        return False
    return (st.get("until") or 0) <= now


def next_key(pool: list[dict]) -> tuple[int, dict] | None:
    """The next usable slot in the pool, advancing a counter that lives for the whole server session so every queue step
    and every run continues the rotation instead of starting again at the first key. Dead and resting keys are skipped.
    Returns None when there is nothing to rotate (fewer than two keys); raises KeyPoolEmpty when none is usable."""
    global _key_counter
    if len(pool) < 2:
        return None
    for _ in range(len(pool)):
        slot = _key_counter % len(pool)
        _key_counter += 1
        if key_available(pool[slot]["var"]):
            return slot, pool[slot]
    raise KeyPoolEmpty()


class KeyPoolEmpty(Exception):
    pass


def pool_wait_until(pool: list[dict]) -> float | None:
    """When the first resting key is usable again, or None if every key is dead."""
    st = KEY_STATE_PROVIDER() if KEY_STATE_PROVIDER else {}
    times = [(st.get(k["var"]) or {}).get("until") for k in pool if (st.get(k["var"]) or {}).get("status") == "exhausted"]
    times = [t for t in times if t]
    return min(times) if times else None


def normalize_category(raw: str) -> str:
    """The CSVs label some types with a suffix: ' [our label]' (the team's own class where SREGym has none),
    '(OS level)' (a qualifier) and a trailing ' Failure'. Grouping and filtering should treat
    'Misconfiguration Failure', 'Misconfiguration [our label]' and 'Misconfiguration Failure (OS level)'
    as one category, so strip those."""
    t = re.sub(r"\s*\[[^\]]*\]", "", raw or "")
    t = re.sub(r"\s*\([^)]*\)", "", t).strip()
    t = re.sub(r"\s+Failure$", "", t).strip()
    if t == "Cloud Management System":
        t = "Cloud Management"
    return t or "Uncategorized"


def _read_problems(csv_path: Path) -> list[dict]:
    """Reads a problem-set CSV into a list of {id, n, category, difficulty}. Only `problem_id` is
    required — `n` (testing order), `type` (category) and `expected_difficulty` are used when the
    CSV has them (e.g. experiments/first-30.csv does) and left blank otherwise, so the GUI can
    group and number problems instead of showing one flat list."""
    try:
        with csv_path.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            rows = []
            for i, row in enumerate(reader, start=1):
                pid = (row.get("problem_id") or "").strip()
                if not pid:
                    continue
                rows.append({
                    "id": pid,
                    "n": (row.get("n") or "").strip() or str(i),
                    "category": normalize_category((row.get("type") or "").strip()),
                    "type": (row.get("type") or "").strip(),
                    "difficulty": (row.get("expected_difficulty") or "").strip(),
                    "app": (row.get("app") or "").strip(),  # used to guess the namespace to record
                })
            return rows
    except (OSError, csv.Error):
        return []


def problem_sets() -> list[dict]:
    """Every CSV in experiments/ with a problem_id column becomes a selectable set in the GUI —
    so a new set the team adds later (another CSV in that folder) shows up with no code change.
    Each set's `problems` is a list of {id, n, category, difficulty} dicts, in file order (which
    is testing order for experiments/first-30.csv). Always includes a 'custom' pseudo-set so one
    can still type a single problem id by hand."""
    sets = []
    exp_dir = reliops_dir() / "experiments"
    if exp_dir.is_dir():
        for csv_path in sorted(exp_dir.glob("*.csv")):
            rows = _read_problems(csv_path)
            if rows:
                sets.append({"id": csv_path.stem, "label": f"{csv_path.stem} ({len(rows)} problems)", "problems": rows})
    if not sets:
        default_rows = [{"id": p, "n": str(i), "category": "Uncategorized", "difficulty": ""}
                         for i, p in enumerate(DEFAULT_PROBLEMS, start=1)]
        sets.append({
            "id": "default",
            "label": f"default ({len(default_rows)} problems — run Setup to get the real 30-problem set)",
            "problems": default_rows,
        })
    sets.append({"id": "custom", "label": "custom — type one problem id", "problems": []})
    return sets


def _stream(
    cmd: list[str],
    cwd: Path | None = None,
    env: dict | None = None,
    result: list | None = None,
    capture: list | None = None,
) -> Iterator[str]:
    """Run a command, yielding its combined stdout/stderr as it's produced (unbuffered). If
    `result` is given, the process's exit code is appended to it once the command finishes, so a
    caller can gate later steps on whether this one actually succeeded instead of always running
    them next regardless (that gap used to let a failed `git clone` be followed straight into a
    `git checkout` in a directory that was never a git repo). If `capture` is given, every line is
    also appended to it, so a caller can inspect what the command actually said (e.g. to tell a
    private-repo auth failure apart from a network error) instead of only knowing it failed.

    stdin is always closed (DEVNULL), never inherited, and GIT_TERMINAL_PROMPT=0 is always set: a
    GUI server has no terminal for a subprocess to prompt against, so a `git` that would otherwise
    sit waiting for a username/password or an SSH host-key confirmation — looking like the whole
    run has frozen, with no error and no way to answer it — fails fast instead and the real reason
    shows up in the log."""
    full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
    yield f"$ {' '.join(shlex.quote(c) for c in cmd)}\n"
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=full_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        if capture is not None:
            capture.append(line)
        yield line
    proc.wait()
    if result is not None:
        result.append(proc.returncode)
    yield f"\n[exit code {proc.returncode}]\n"


_GIT_AUTH_MARKERS = (
    "could not read Username", "could not read Password", "Authentication failed",
    "terminal prompts disabled", "Repository not found", "403",
)

_GIT_AUTH_HELP = (
    "\nThat's a GitHub auth failure, not a network problem — ReliOps is a private repo, "
    "so a plain anonymous clone can't read it. Two things need to be true, once per "
    "machine (not once per run):\n"
    "  1. The repo owner adds you as a Collaborator: "
    "github.com/OmarElzero/ReliOps/settings/access — a private repo won't clone for "
    "anyone without access, even with a correct token.\n"
    "  2. Your machine has git credentials for GitHub that don't need a terminal prompt "
    "(this GUI can't show you one). Easiest: install the GitHub CLI and run "
    "`gh auth login` once — it wires up git for you. Or generate a Personal Access "
    "Token (classic, 'repo' scope) at github.com/settings/tokens, run "
    "`git config --global credential.helper store`, then clone the repo manually one "
    "time by hand, pasting your GitHub username and the token as the password when "
    "asked — after that, this tool's own clone will reuse the same saved credentials.\n"
)


def ensure_clone(ok: list | None = None) -> Iterator[str]:
    """Clones (or updates) ReliOps into DEFAULT_WORKDIR. Handles the failure modes seen in
    practice: a leftover, non-empty directory from an earlier interrupted/failed setup attempt
    (git clone refuses to clone into it — we now clear it out first), a clone that itself
    failed (we stop before `git checkout`, instead of running it in a directory that was
    never actually a git repo), and an existing clone that cannot be UPDATED because git has no
    GitHub credentials on this machine: that used to scroll past as "fatal: could not read Username"
    while Setup carried on with the old agent code, so one machine ran something different from the
    team's and nobody noticed. Now it says so plainly and stops.

    If `ok` is given, True is appended when the clone is present and current, False when Setup should stop."""
    DEFAULT_WORKDIR.mkdir(parents=True, exist_ok=True)
    branch = reliops_branch()

    if (reliops_dir() / ".git").exists():
        yield f"ReliOps clone already present — fetching the latest and switching to the branch {branch}.\n"
        out: list[str] = []
        res: list[int] = []
        yield from _stream(["git", "fetch", "origin", branch], cwd=reliops_dir(), result=res, capture=out)
        yield from _stream(["git", "checkout", branch], cwd=reliops_dir())
        pull_res: list[int] = []
        yield from _stream(["git", "pull", "--ff-only", "origin", branch], cwd=reliops_dir(), result=pull_res, capture=out)
        if (res and res[0] != 0) or (pull_res and pull_res[0] != 0):
            joined = "".join(out)
            head = (_git_commit_safe() or "")[:8] or "unknown"
            if any(m in joined for m in _GIT_AUTH_MARKERS):
                yield _GIT_AUTH_HELP
                yield (f"\n[stopped: this machine could not update the ReliOps code (it is still on commit {head}), so a run here would not "
                       "match the team's. Nothing was built. Fix the GitHub sign-in above, then press Run setup again.]\n")
                if ok is not None:
                    ok.append(False)
                return
            yield (f"\n[warning: git could not update the ReliOps code (still on commit {head}); see the lines above. If the other machines are "
                   "on a newer commit, results from this one will not match theirs. Continuing with what is here.]\n")
        if ok is not None:
            ok.append(True)
        return

    if reliops_dir().exists():
        yield (
            f"{reliops_dir()} exists but isn't a git clone (likely left over from an earlier "
            "failed setup attempt) — clearing it out before cloning fresh.\n"
        )
        shutil.rmtree(reliops_dir())

    clone_result: list[int] = []
    clone_output: list[str] = []
    yield from _stream(
        ["git", "clone", RELIOPS_REPO_URL, str(reliops_dir())],
        result=clone_result, capture=clone_output,
    )
    if clone_result and clone_result[0] != 0:
        joined = "".join(clone_output)
        if any(m in joined for m in _GIT_AUTH_MARKERS):
            yield _GIT_AUTH_HELP
        yield "git clone failed — stopping before checkout (see the exit code above).\n"
        if ok is not None:
            ok.append(False)
        return
    yield from _stream(["git", "checkout", branch], cwd=reliops_dir())
    if ok is not None:
        ok.append(True)


KNOWN_PROVIDERS = ["GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"]


def _env_value(lines: list[str]) -> str:
    """The value of one KEY=... entry. A single line is read the way dotenv reads it: a quoted value ends at its closing
    quote (anything after it, such as `# note`, is dropped) and an unquoted one stops at whitespace followed by `#`.
    A value spanning several lines (a pasted JSON blob) is kept whole."""
    if len(lines) == 1:
        v = lines[0].strip()
        if len(v) > 1 and v[0] in "\"'":
            # JSON pasted inside quotes (a Firebase key) has quotes of its own: it ends at the LAST quote.
            end = v.rfind(v[0]) if v[1] in "{[" else v.find(v[0], 1)
            if end != -1:
                return v[1:end]
        if v[:1] not in ("{", "["):
            m = re.search(r"\s+#", v)
            if m:
                v = v[:m.start()]
        return v.strip().strip('"').strip("'")
    return "\n".join(lines).strip().strip('"').strip("'")


# A service account pasted into .env WITHOUT a variable name (`{ ... }` or `type: service_account` lines) is kept under this
# name, so it never gets glued onto the line above it (that used to garble a model key) and Firebase can still find it.
BARE_JSON_KEY = "_BARE_JSON_BLOCK"
_BARE_SA_START = re.compile(r"""^\s*["']?type["']?\s*:\s*["']?service_account""")


def read_env_file(env_path: Path) -> dict[str, str]:
    """Parses a .env file into a dict. Values can be a single line or span many lines (a pasted
    JSON blob, e.g. a Firebase service-account key) — anything from a `KEY=` line up to the next
    `KEY=` line or end of file belongs to that key, not just the first line. Comment and blank lines
    between entries are not part of any value (they used to be glued onto the previous one, which broke
    the Firebase JSON), and a trailing `# comment` on a key line is dropped (it used to end up inside
    the API key). `export KEY=value` is accepted."""
    if not env_path.exists():
        return {}
    out: dict[str, str] = {}
    current_key: str | None = None
    buf: list[str] = []
    pending: list[str] = []   # comment/blank lines seen since the last value line; kept only if the value continues

    def _is_key(candidate: str) -> bool:
        c = candidate.strip()
        return bool(c) and all(ch.isalnum() or ch == "_" for ch in c) and not c[0].isdigit()

    def _flush() -> None:
        if current_key is not None:
            out[current_key] = _env_value(buf)

    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if current_key is not None:
                pending.append(line)
            continue
        head = line.split("=", 1)[0]
        head = head[len("export "):] if head.startswith("export ") else head
        if "=" in line and not line.startswith((" ", "\t")) and _is_key(head):
            _flush()
            current_key, _, rest = line.partition("=")
            current_key = current_key.strip()
            current_key = current_key[len("export "):].strip() if current_key.startswith("export ") else current_key
            buf = [rest]
            pending = []
        elif current_key is not None:
            starts_bare_block = current_key != BARE_JSON_KEY and not "".join(buf).lstrip().startswith("{") and (
                stripped == "{" or bool(_BARE_SA_START.match(line)))
            if starts_bare_block:
                _flush()
                current_key, buf, pending = BARE_JSON_KEY, [line], []
            else:
                buf.extend(pending)
                pending = []
                buf.append(line)
        elif stripped == "{" or _BARE_SA_START.match(line):
            current_key, buf, pending = BARE_JSON_KEY, [line], []
    _flush()
    return out


def saved_providers() -> dict[str, bool]:
    """Which of the known model-key providers already have a non-empty value saved — used by the
    GUI to show "already saved" instead of a blank field that looks unconfigured."""
    env_vars = merged_env_vars()
    return {p: bool(env_vars.get(p)) for p in KNOWN_PROVIDERS}


# Vars this tool reads/writes for its own reasons, not a model key a person typed into the "Model
# API key" field — left out of custom_saved_keys() so a "Custom…" provider's status isn't lost
# among unrelated plumbing.
_NON_MODEL_KEY_VARS = {
    "GOOGLE_APPLICATION_CREDENTIALS", "FIREBASE_SERVICE_ACCOUNT_JSON", "SERVICE_ACCOUNT_KEY",
    "AGENT_MODEL_ID", "REACT_V1_ACTION_SPACE", "SREGYM_AGENT_IMAGE", "_BARE_JSON_BLOCK",
}


def custom_saved_keys() -> list[str]:
    """Env var names already saved that aren't one of KNOWN_PROVIDERS — e.g. a self-hosted
    open-weight model's own key, typed into the "Custom…" option of the Model API key field (see
    frontend/index.html). Without this, a custom-named key you already saved would look
    unconfigured every time you reopen the GUI, since nothing else tracks it by name."""
    env_vars = merged_env_vars()
    return sorted(k for k in env_vars if k not in KNOWN_PROVIDERS and k not in _NON_MODEL_KEY_VARS and env_vars.get(k))


# The team's canonical per-run row, mirrored from experiments/run_log_template.csv in the main
# repo so every run (GUI or terminal) lands in the same shape (CLAUDE.md: "results/ | CSV
# summaries"). Kept as a fallback for when that template isn't in the clone yet; _run_log_header()
# always prefers reading the real file over this copy, so a column the team adds there shows up
# here automatically with no code change.
_RUN_LOG_HEADER_FALLBACK = [
    "run_id", "timestamp_utc", "git_commit", "env_id", "problem_id", "fault_class", "app",
    "agent_id", "model_id", "flow_variant", "instruction_variant", "action_space", "noise",
    "repeat_n", "diagnosis_d1", "diagnosis_d2", "diagnosis_d3", "diagnosis_composite",
    "diagnosis_pass", "mitigation_pass", "e2e_pass", "ttd_s", "ttm_s", "prompt_tokens",
    "completion_tokens", "total_tokens", "num_llm_calls", "num_tool_calls", "durability_pass",
    "unneeded_actions", "forbidden_actions", "hallucinated_incident", "scope_note",
    "failure_mode_tag", "notes",
]


# Columns the Lab adds on top of the team's template. They are appended to whatever header the template
# has (and skipped if the template already lists them), so the template stays the single source of truth
# and this tool never silently drops the diagnosis text again.
LAB_EXTRA_COLUMNS = [
    "judge_model_id", "run_by", "run_class", "config_label", "agent_switches", "experiment", "incomplete_reason",
    "diagnosis_text", "judge_reasoning", "judge_checklist", "transcript_rel", "manifest_id", "machine_versions", "duration_s",
    "git_branch",
]


def _run_log_header() -> list[str]:
    cols: list[str] = []
    template = reliops_dir() / "experiments" / "run_log_template.csv"
    try:
        first_line = template.read_text(encoding="utf-8").splitlines()[0]
        cols = [c.strip() for c in first_line.split(",") if c.strip()]
    except (OSError, IndexError):
        pass
    if not cols:
        cols = list(_RUN_LOG_HEADER_FALLBACK)
    return cols + [c for c in LAB_EXTRA_COLUMNS if c not in cols]


def _ensure_csv_header(csv_path: Path, header: list[str]) -> list[str]:
    """If results/gui_runs.csv already exists with a different (older) header, rewrite it under the
    new header so appended rows line up with their columns. Columns that exist only in the old file
    are kept at the end (never dropped). Returns the header to write rows with."""
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return header
    with csv_path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        old_header = list(reader.fieldnames or [])
        if old_header == header:
            return header
        old_rows = list(reader)
    merged = header + [c for c in old_header if c not in header]
    tmp = csv_path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=merged, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(old_rows)
    tmp.replace(csv_path)
    return merged


def _parse_literal(value: object) -> object:
    """SREGym writes dict/list result values into the CSV with Python's repr (str(dict)), so a value
    read back from a CSV is a string like "{'D1': {'name': ..., 'score': 1.0}}". Try JSON first,
    then Python literal syntax; anything else is returned unchanged."""
    import ast

    if not isinstance(value, str) or not value.strip():
        return value
    for parse in (json.loads, ast.literal_eval):
        try:
            return parse(value)
        except (ValueError, SyntaxError):
            continue
    return value


def extract_diagnosis(row: dict | None) -> dict:
    """Pulls the diagnosis text the agent submitted, the judge's reasoning and checklist, and the
    D1-D3 scores out of SREGym's own result row.

    Key names checked against the SREGym source (conductor.py `_evaluate_diagnosis` sets
    r["submission"]; llm_as_a_judge_oracle.py sets reasoning, composite_score,
    dimensions={"D1": {"name", "score"}, ...} and checklist=[{id, answer, evidence, confidence}];
    main.py flattens one level into "Diagnosis.<key>" columns). Rows read back from a CSV carry the
    dict/list values as Python-repr strings, so they are parsed with _parse_literal. Anything not
    found is None, never guessed."""
    row = row or {}

    def first(*keys):
        for k in keys:
            v = row.get(k)
            if v not in (None, ""):
                return v
        return None

    dims = _parse_literal(row.get("Diagnosis.dimensions"))
    scores: dict[str, float | None] = {"D1": None, "D2": None, "D3": None}
    for d in scores:
        entry = dims.get(d) if isinstance(dims, dict) else None
        scores[d] = _as_float(entry.get("score") if isinstance(entry, dict) else entry)
        if scores[d] is None:  # a CSV that was flattened further than SREGym does today
            scores[d] = _as_float(row.get(f"Diagnosis.dimensions.{d}.score"))

    checklist = _parse_literal(row.get("Diagnosis.checklist"))
    return {
        "diagnosis_text": first("Diagnosis.submission"),
        "judge_reasoning": first("Diagnosis.reasoning"),
        "judge_checklist": json.dumps(checklist, default=str) if isinstance(checklist, list) and checklist else None,
        "diagnosis_d1": scores["D1"],
        "diagnosis_d2": scores["D2"],
        "diagnosis_d3": scores["D3"],
        "diagnosis_composite": _as_float(first("Diagnosis.composite_score")),
    }


def _as_bool(value: object) -> bool | None:
    """Same parsing SREGym's own sregym/results/report.py uses for its CSV's string-typed
    booleans — matched deliberately so our reading of its row agrees with its own tooling."""
    if isinstance(value, bool):
        return value
    normalized = str(value or "").strip().lower()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    return None


def _as_float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def normalize_sregym_row(row: dict | None) -> dict:
    """Pulls the few fields we can state with confidence out of SREGym's own raw result row.
    Verified against its source, not guessed: sregym/conductor/conductor.py sets
    `self.results[stage_name.capitalize()] = outcome` (so a stage's own fields land at
    "Diagnosis.<key>" / "Mitigation.<key>") and a top-level timing key per stage — "TTL" when the
    stage is "diagnosis", "TTM" otherwise (conductor.py ~line 802); sregym/results/report.py reads
    `row.get("Diagnosis.success")` / `row.get("Mitigation.success")` for pass/fail and computes
    "overall" as diagnosis-and-mitigation itself — there's no separate e2e/overall column in the
    raw row, so we compute it the same way it does. Anything not covered here (token counts, tool
    call counts, durability) isn't in this row at all as far as this reading goes, and is left
    blank rather than guessed."""
    row = row or {}
    diagnosis = _as_bool(row.get("Diagnosis.success"))
    mitigation = _as_bool(row.get("Mitigation.success"))
    incomplete = row.get("run_status") == "incomplete" or diagnosis is None or mitigation is None
    e2e = None if incomplete else (diagnosis and mitigation)
    return {
        "diagnosis_pass": diagnosis,
        "mitigation_pass": mitigation,
        "e2e_pass": e2e,
        "ttd_s": _as_float(row.get("TTL")),  # diagnosis-stage timing, per conductor.py
        "ttm_s": _as_float(row.get("TTM")),  # mitigation-stage timing, per conductor.py
        "run_status": row.get("run_status"),
        "deploy_failed": _as_bool(row.get("deploy_failed")),
    }


def append_csv_run(record: dict) -> Path:
    """Appends one row to results/gui_runs.csv in the team's canonical schema (same columns as
    experiments/run_log_template.csv), alongside the fuller results/gui_runs.jsonl this tool
    already wrote (that one keeps everything — run_by, the Firebase outcome, SREGym's raw row
    untouched — this CSV is the trimmed, standard-shape version meant to sit next to the rest of
    the team's results/*.csv files). A column the template expects that SREGym's own row didn't
    return, or that this GUI doesn't know, is left blank — never guessed (diagnosis_pass,
    mitigation_pass, e2e_pass, ttd_s and ttm_s are the exception — see normalize_sregym_row)."""
    header = _run_log_header()
    row_data = dict(record.get("row") or {})  # SREGym's own metrics.md-shaped row, if present
    normalized = normalize_sregym_row(record.get("row"))
    # What the GUI itself knows for certain always wins over whatever (if anything) `row` has
    # under the same name — these came straight from the form, not a derived/parsed value.
    row_data.update({
        "run_id": record.get("run_id", ""),
        "timestamp_utc": record.get("timestamp_utc", ""),
        "problem_id": record.get("problem_id", ""),
        "agent_id": record.get("agent_id", ""),
        "model_id": record.get("model_id", ""),
        "action_space": record.get("action_space") or "",
        "repeat_n": record.get("repeat_n", ""),
        "diagnosis_pass": normalized["diagnosis_pass"],
        "mitigation_pass": normalized["mitigation_pass"],
        "e2e_pass": normalized["e2e_pass"],
        "ttd_s": normalized["ttd_s"],
        "ttm_s": normalized["ttm_s"],
        # Fields the Lab itself records (not in SREGym's row): who/what configuration, and the text
        # that lets a better judge re-grade this run later.
        "judge_model_id": record.get("judge_model_id", ""),
        "run_by": record.get("run_by", ""),
        "run_class": record.get("run_class", ""),
        "config_label": record.get("config_label", ""),
        "agent_switches": record.get("agent_switches", ""),
        "experiment": record.get("experiment", ""),
        "incomplete_reason": record.get("incomplete_reason", ""),
        "diagnosis_text": record.get("diagnosis_text"),
        "judge_reasoning": record.get("judge_reasoning"),
        "judge_checklist": record.get("judge_checklist"),
        "manifest_id": record.get("manifest_id"),
        "machine_versions": record.get("machine_versions", ""),
        "duration_s": record.get("duration_s", ""),
        "transcript_rel": record.get("transcript_rel"),
    })
    for col in ("diagnosis_d1", "diagnosis_d2", "diagnosis_d3", "diagnosis_composite", "git_commit", "git_branch",
                "prompt_tokens", "completion_tokens", "total_tokens", "num_llm_calls", "num_tool_calls"):
        if record.get(col) is not None:
            row_data[col] = record[col]
    csv_path = reliops_dir() / "results" / "gui_runs.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    header = _ensure_csv_header(csv_path, header)
    out_row = {col: ("" if row_data.get(col) is None else row_data.get(col)) for col in header}
    is_new = not csv_path.exists() or csv_path.stat().st_size == 0
    with csv_path.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        if is_new:
            writer.writeheader()
        writer.writerow(out_row)
    return csv_path


def list_local_runs(limit: int = 300) -> list[dict]:
    """Reads this machine's own results/gui_runs.jsonl for the dashboard tab — the fallback when
    Firebase isn't connected (or the team hasn't shared a key), so "all runs" still means
    something: just scoped to this laptop instead of the whole team. Newest first."""
    jsonl_path = reliops_dir() / "results" / "gui_runs.jsonl"
    if not jsonl_path.is_file():
        return []
    records = []
    with jsonl_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    records.sort(key=lambda r: r.get("timestamp_utc", ""), reverse=True)
    return records[:limit]


def new_log_file(kind: str) -> Path:
    """Opens a fresh timestamped log file under results/gui_logs/ for one Setup/Demo/Run action,
    so the full raw output survives past the browser tab closing or the log panel being cleared —
    for debugging a problem after the fact, not just while it's on screen."""
    log_dir = reliops_dir() / "results" / "gui_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return log_dir / f"{stamp}_{kind}.log"


# Set by /api/stop, read by stream_campaign — a plain module-level flag is enough because this
# tool only ever drives one run at a time on one person's own machine (not a shared server with
# concurrent campaigns), so there's no "whose run am I stopping" ambiguity to track.
_stop_event = threading.Event()

# Set when a campaign stops itself because the setup looks broken (too many incomplete runs in a row, or a
# cluster that is down). A queue reads it after each step: without it the next step would start as if nothing
# happened, which is what the "[stopped ...]" message says does not happen.
_halt_reason: str | None = None


def halt_reason() -> str | None:
    return _halt_reason


def _halt(reason: str | None) -> None:
    global _halt_reason
    _halt_reason = reason


def request_stop() -> None:
    """Asks the campaign currently in stream_campaign() to stop after whatever problem it's in the
    middle of finishes and its result is recorded — never mid-subprocess. So "stop while problem
    2/5 is running" means: let 2 finish, record it, then skip 3-5, not kill anything half-done."""
    _stop_event.set()


def _problem_log_path(problem: str, rep: int, repeat_n: int) -> Path:
    """A dedicated log file for one (problem, repeat) run, separate from the combined per-request
    SSE log app.py already writes — so a single run can be reopened and read on its own later
    (what actually happened, in what order, any retries/timeouts) without scrolling through a
    whole batch's output to find it. Stored next to the other logs, named so it's obvious which
    run it belongs to without opening it."""
    log_dir = reliops_dir() / "results" / "gui_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    suffix = f"_rep{rep}of{repeat_n}" if repeat_n > 1 else ""
    safe_problem = "".join(c if (c.isalnum() or c in "-_") else "_" for c in problem)
    return log_dir / f"{stamp}_{safe_problem}{suffix}.log"


def _tool_version(cmd: str) -> str | None:
    """None means the command isn't on PATH at all; a string (even empty) means it is."""
    if shutil.which(cmd) is None:
        return None
    probe = ["version", "--client", "--short"] if cmd == "kubectl" else ["--version"]
    try:
        out = subprocess.run([cmd, *probe], capture_output=True, text=True, timeout=5)
        text = (out.stdout or out.stderr or "").strip().splitlines()
        return text[0] if text else "present"
    except Exception:  # noqa: BLE001 — a tool that exists but errors on --version still "exists"
        return "present"


def _ver(text: str | None) -> str | None:
    m = re.search(r"v?\d+\.\d+(?:\.\d+)?", text or "")
    return m.group(0) if m else None


def _probe(cmd: list[str], timeout: int = 8) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "") if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001 - a tool that is missing or hangs is simply not listed
        return ""


def machine_versions() -> str:
    """The tools this machine runs a test with, as one line ("kind 0.30.0; kubectl v1.32.2; k8s v1.32.11; docker 27.5.1;
    helm v3.16.4"), recorded with every run so a difference between machines can be seen. A tool that is missing or does
    not answer is left out; the cluster's Kubernetes version is only listed when a cluster answers."""
    parts: list[str] = []
    if shutil.which("kind"):
        v = _ver(_probe(["kind", "--version"]))
        parts.append(f"kind {v}" if v else "kind ?")
    if shutil.which("kubectl"):
        try:
            info = json.loads(_probe(["kubectl", "version", "--output=json", "--request-timeout=5s"], 12) or "{}")
        except ValueError:
            info = {}
        client = _ver((info.get("clientVersion") or {}).get("gitVersion"))
        server = _ver((info.get("serverVersion") or {}).get("gitVersion"))
        if client:
            parts.append(f"kubectl {client}")
        if server:
            parts.append(f"k8s {server}")
    if shutil.which("docker"):
        v = _ver(_probe(["docker", "version", "--format", "{{.Server.Version}}"]))
        if v:
            parts.append(f"docker {v}")
    if shutil.which("helm"):
        v = _ver(_probe(["helm", "version", "--short"]))
        if v:
            parts.append(f"helm {v}")
    return "; ".join(parts)


def docker_created(text: str):
    """`docker image inspect -f {{.Created}}` as an aware datetime. Docker may print local time with its offset
    (2026-11-15T01:24:14.523199249+02:00); the offset was dropped before, so on a machine east of UTC an old image
    looked newer than the agent code and was not rebuilt (15 Nov 2026)."""
    from datetime import datetime
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?", text.strip())
    if not m:
        raise ValueError(text)
    frac = "." + (m.group(2) or ".0")[1:7].ljust(6, "0")     # Python 3.10 accepts exactly 6 digits
    off = m.group(3) or "Z"
    return datetime.fromisoformat(m.group(1) + frac + ("+00:00" if off == "Z" else off))


def agent_image_stale(agent: str) -> str | None:
    """Why the agent image must be rebuilt before this run, or None. The image is built from the agent copy in the SREGym
    clone (clients/<agent>, written by scripts/sync_agent.sh). If any file there is newer than the image, the image holds
    old code and a run would silently use it (9 Nov 2026: a run asked for FLAT_ARGS and the agent never saw it)."""
    if agent not in OUR_AGENTS or not shutil.which("docker"):
        return None
    copy = sregym_dir() / "clients" / agent
    if not copy.is_dir():
        return None
    try:
        r = subprocess.run(["docker", "image", "inspect", "-f", "{{.Created}}", "sregym-agent-base:latest"],
                           capture_output=True, text=True, timeout=10)
    except Exception:  # noqa: BLE001  docker not answering: leave the decision to the run
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return "there is no agent image yet"
    try:
        from datetime import datetime
        created = docker_created(r.stdout).timestamp()
    except ValueError:
        return None
    newest = max((f.stat().st_mtime for f in copy.rglob("*") if f.is_file() and "__pycache__" not in f.parts), default=0.0)
    if newest > created:
        return "the agent code in the SREGym clone changed after the agent image was built"
    return None


def agent_switch_problem(agent: str, switches: list[str]) -> str | None:
    """A problem that would make a run ignore a requested switch, or None. A switch name the agent code on this machine
    does not know is silently ignored by the agent, so the run would record the switch and not apply it. Checked in the
    Lab's ReliOps clone (agent/react_v2/features.py) and in the copy the agent image is built from
    (clients/reliops_v2/features.py in the SREGym clone)."""
    if not switches or agent not in SWITCH_AGENTS:
        return None
    new_here = [n for n in switches if n in branch_switches()]
    if new_here and agent != "reliops_v13":
        return f"{', '.join(new_here)} exists only in reliops_v13 (the package reliops_agent) on this branch; {agent} would ignore it."
    def missing(path: Path) -> list[str] | None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        return [n for n in switches if f'"{n}"' not in text]
    src = reliops_dir() / "agent" / "react_v2" / "features.py"
    # reliops_v3 is synced into the SREGym clone from the development repo, not from this clone: check only that copy
    gone = missing(src) if agent == "reliops_v2" else None
    if gone:
        commit = (_git_commit_safe() or "?")[:8]
        return (f"The agent code in this machine's ReliOps clone (commit {commit}) does not know {', '.join(gone)}, so the agent would "
                "ignore it and still record it. Press Run setup (it pulls the latest ReliOps), then run bash scripts/sync_agent.sh "
                "and tick 'Force-build the agent image' for the next run.")
    try:
        allowed = (sregym_dir() / "sregym" / "service" / "container_runner.py").read_text(encoding="utf-8")
    except OSError:
        allowed = None
    blocked = [n for n in switches if n in branch_switches() and (allowed is None or f'"REACT_V1_{n}"' not in allowed)]
    if blocked:
        return (f"SREGym does not pass {', '.join(blocked)} into the agent container, so the run would record it and not apply it. "
                "The branch must list it in scripts/apply_sregym_patches.py; then pick the branch again in the Lab.")
    gone = missing(sregym_dir() / "clients" / agent / "features.py")
    if gone:
        return (f"The agent copy in the SREGym clone does not know {', '.join(gone)}. In the ReliOps folder run: bash scripts/sync_agent.sh, "
                "then tick 'Force-build the agent image' for the next run.")
    return None


KIND_TESTED = "0.30.0"   # the version the team's setup (scripts/quickstart.sh) installs and was tested with
KIND_INSTALL = ("curl -Lo ./kind https://kind.sigs.k8s.io/dl/v" + KIND_TESTED + "/kind-linux-amd64 && chmod +x ./kind "
                "&& sudo mv ./kind /usr/local/bin/kind")


def kind_version_note(version_line: str | None) -> str | None:
    """A note when the installed kind is not the version the team's setup uses; None when it matches or is not installed."""
    if not version_line:
        return None
    m = re.search(r"(\d+\.\d+\.\d+)", version_line)
    if not m:
        return f"kind is installed but its version could not be read ({version_line!r}); the team's setup uses {KIND_TESTED}"
    if m.group(1) == KIND_TESTED:
        return None
    return (f"kind {m.group(1)} is installed; the team's setup uses {KIND_TESTED}. SREGym pins its own Kubernetes node image in "
            f"kind-config.yaml, so a different kind version usually still works, but it is untested here. If the cluster fails to "
            f"build, install {KIND_TESTED}: {KIND_INSTALL}")


HELM_MIN_MAJOR = 4
HELM_INSTALL = ('HELM_VERSION=4.0.2   # or the newest 4.x from https://github.com/helm/helm/releases\n'
                'ARCH=$(dpkg --print-architecture)   # amd64 or arm64\n'
                'curl -fsSLO "https://get.helm.sh/helm-v${HELM_VERSION}-linux-${ARCH}.tar.gz" && tar xzf "helm-v${HELM_VERSION}-linux-${ARCH}.tar.gz"\n'
                'sudo install -m755 "linux-${ARCH}/helm" /usr/local/bin/helm && rm -rf "linux-${ARCH}" "helm-v${HELM_VERSION}-linux-${ARCH}.tar.gz"\n'
                'hash -r && helm version --short')


def helm_version_note(version_text: str | None) -> str | None:
    """A note when the installed Helm is older than 4; None when it is 4 or newer or not installed (a missing tool is reported
    elsewhere). SREGym runs `helm upgrade --server-side=true --force-conflicts` to inject faults into the social-network
    app, and Helm 3 has no --server-side, so those problems end as 'app failed to deploy' (seen 4 Nov 2026 on Helm v3.22.1)."""
    if not version_text:
        return None
    m = re.search(r"v?(\d+)\.(\d+)", version_text)
    if not m:
        return f"helm is installed but its version could not be read ({version_text.strip()!r}); SREGym needs Helm {HELM_MIN_MAJOR} or newer"
    if int(m.group(1)) >= HELM_MIN_MAJOR:
        return None
    return (f"Helm {m.group(1)}.{m.group(2)} is installed, but SREGym needs Helm {HELM_MIN_MAJOR} or newer: it runs `helm upgrade --server-side=true` "
            f"to inject faults into the social-network app, and Helm {m.group(1)} has no such flag. Every social-network problem (8 of the "
            f"frozen 30) will end as 'app failed to deploy' and be recorded as incomplete. To install Helm {HELM_MIN_MAJOR} (needs sudo):\n" + HELM_INSTALL)


DOCKER_ENGINE_INSTALL = "curl -fsSL https://get.docker.com | sudo sh   then   sudo usermod -aG docker $USER   (open a new terminal; Run setup again to make the cluster)"


def docker_desktop_note(os_text: str | None, is_linux: bool, bridge_gateway: str | None = None, addr_text: str | None = None) -> str | None:
    """A note when Docker is Docker Desktop seen from Linux/WSL, or when the Docker bridge gateway is not an address of this
    machine. SREGym starts its Kubernetes API proxy on the `docker network inspect bridge` gateway (Linux only); under Docker
    Desktop that address lives in Desktop's own VM, so the proxy dies with `OSError: [Errno 99] Cannot assign requested address`
    and every run ends without a result (seen 4 and 5 Nov 2026 on a teammate's machine)."""
    if not is_linux:
        return None
    if os_text and "docker desktop" in os_text.lower():
        return ("Docker here is Docker Desktop. From WSL, SREGym's Kubernetes API proxy cannot bind the Docker bridge address, so every run will end "
                "without a result (`OSError: [Errno 99] Cannot assign requested address`). Turn off Docker Desktop's WSL integration for this Ubuntu "
                "and install Docker Engine inside Ubuntu: " + DOCKER_ENGINE_INSTALL)
    if bridge_gateway and addr_text is not None and bridge_gateway not in addr_text:
        return (f"The Docker bridge gateway {bridge_gateway} is not an address of this machine (`ip -4 -o addr` does not list it). SREGym's Kubernetes API proxy "
                f"binds that address and will fail with `Errno 99` if it is missing. Usual cause: Docker Desktop's WSL integration; use Docker Engine inside Ubuntu: "
                + DOCKER_ENGINE_INSTALL)
    return None


def doctor() -> dict:
    """A rough "can this machine run SREGym?" check — CPU/RAM/disk, Docker, and the CLI tools
    Setup needs. Thresholds come from CLAUDE.md's own machine notes: the cloud sandbox (4 CPU,
    ~15 GB RAM) is the smallest machine this project has actually run a kind cluster on; this is
    a rough comparison against that, not a hard pass/fail line."""
    cpu = os.cpu_count()

    ram_gb = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    ram_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                    break
    except OSError:
        pass  # not Linux/WSL, or /proc unavailable — leave as None, note it below

    disk_free_gb = None
    try:
        probe_dir = DEFAULT_WORKDIR if DEFAULT_WORKDIR.exists() else DEFAULT_WORKDIR.parent
        disk_free_gb = round(shutil.disk_usage(probe_dir).free / 1024**3, 1)
    except OSError:
        pass

    docker_running = False
    try:
        docker_running = subprocess.run(
            ["docker", "info"], capture_output=True, timeout=5
        ).returncode == 0
    except Exception:  # noqa: BLE001 — docker not installed, daemon down, whatever: just "not running"
        docker_running = False

    tools = {name: _tool_version(name) for name in ("kubectl", "helm", "kind", "uv")}
    missing_tools = [name for name, v in tools.items() if v is None]

    notes: list[str] = []
    verdict = "looks fine for one SREGym kind cluster"
    if cpu is not None and cpu < 4:
        notes.append(f"{cpu} CPU cores detected — the smallest machine this project has actually "
                      f"run on had 4")
        verdict = "might struggle — few CPU cores"
    if ram_gb is not None and ram_gb < 10:
        notes.append(f"{ram_gb} GB RAM visible here. The cluster runs in this environment, and Windows itself needs about 4 GB. "
                      f"On Windows (WSL2) raise it in %UserProfile%\\.wslconfig, for example memory=11GB on a 16 GB laptop "
                      f"(README, 'Windows (WSL2): memory'). Peak memory per run has not been measured on a 16 GB laptop yet; "
                      f"if runs end as 'app failed to deploy' or get killed, suspect memory first")
        verdict = "might struggle — RAM is tight"
    if disk_free_gb is not None and disk_free_gb < 20:
        notes.append(f"only {disk_free_gb} GB free disk — SREGym's images and cluster data can "
                      f"add up over a few runs")
    if not docker_running:
        notes.append("`docker info` failed — Docker isn't running (try `dockerd &` or start "
                      "Docker Desktop) before clicking Run setup")
        verdict = "blocked — Docker isn't running"
    if missing_tools:
        notes.append("missing from PATH: " + ", ".join(missing_tools) +
                      " — Run setup installs `kind` for you; the rest need installing by hand, "
                      "see ReliOps/docs/MANUAL-SETUP.md §0–2")
        if "kind" in missing_tools:
            notes.append("To install kind yourself (needs sudo, or put it in ~/.local/bin): " + KIND_INSTALL)
        verdict = "blocked — missing tools: " + ", ".join(missing_tools)

    kind_note = kind_version_note(tools.get("kind"))
    if kind_note:
        notes.append(kind_note)
    helm_note = helm_version_note(_probe(["helm", "version", "--short"]) if tools.get("helm") is not None else None)
    if helm_note:
        notes.append(helm_note)
        if verdict.startswith("looks fine"):
            verdict = f"will fail on social-network problems: Helm {HELM_MIN_MAJOR} needed"
    if docker_running:
        gateway = _probe(["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"]).strip()
        docker_note = docker_desktop_note(_probe(["docker", "info", "--format", "{{.OperatingSystem}}"]), platform.system() == "Linux",
                                          gateway or None, _probe(["ip", "-4", "-o", "addr"]) if gateway else None)
        if docker_note:
            notes.append(docker_note)
            if verdict.startswith("looks fine") or verdict.startswith("will fail on social"):
                verdict = "will fail at the Kubernetes proxy: Docker Desktop in WSL, use Docker Engine"
    return {
        "cpu_cores": cpu,
        "ram_gb": ram_gb,
        "disk_free_gb": disk_free_gb,
        "docker_running": docker_running,
        "tools": tools,
        "kind_tested": KIND_TESTED,
        "verdict": verdict,
        "notes": notes,
    }


def _write_key_to(env_path: Path, provider: str, value: str) -> None:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    key_line = f'{provider}="{value}"'
    replaced = False
    out = []
    for line in lines:
        if line.strip().startswith(f"{provider}="):
            out.append(key_line)
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(key_line)
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _set_env_line(env_path: Path, name: str, value: str | None) -> None:
    """Sets `NAME=value` (unquoted, one line) in a .env file, replacing the existing line for that name, or removes it
    when value is None. Every other line is left exactly as it was."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    out, done = [], False
    for line in lines:
        if line.lstrip().startswith(f"{name}=") and not line.startswith((" ", "\t")):
            if value is not None and not done:
                out.append(f"{name}={value}")
            done = True
        else:
            out.append(line)
    if value is not None and not done:
        out.append(f"{name}={value}")
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


GEMINI_FAMILY_RE = re.compile(r"^GEMINI_API_KEY(_[A-Za-z0-9]+)?$")


def write_pool(var_names: list[str], owners: dict[str, str]) -> None:
    """Turns key rotation on (two or more keys) or off, in this tool's own .env. Only the two settings lines change."""
    names = [n for n in var_names if GEMINI_FAMILY_RE.match(n)]
    if len(names) < 2:
        _set_env_line(lab_env_path(), "RELIOPS_KEY_POOL", None)
        _set_env_line(lab_env_path(), "RELIOPS_KEY_OWNERS", None)
        return
    clean = lambda o: re.sub(r"[,\r\n#]", " ", o or "").strip()   # owners are shown in the log; keep the line simple
    _set_env_line(lab_env_path(), "RELIOPS_KEY_POOL", ",".join(names))
    _set_env_line(lab_env_path(), "RELIOPS_KEY_OWNERS", ",".join(clean(owners.get(n)) for n in names))


def write_key(provider: str, value: str) -> None:
    """Saves an API key into this tool's own .env (lab_env_path()) — the file next to backend/
    and frontend/, stays on this machine, never sent anywhere by this tool. It is not copied into
    the cloned ReliOps repo here; Setup does that itself when it needs to (_sync_model_keys_to_clone)."""
    _write_key_to(lab_env_path(), provider, value)


def _sync_model_keys_to_clone() -> None:
    """Run by Setup only. Mirrors just the known model-key vars from this tool's own .env (lab_env_path()) into the
    cloned ReliOps repo's .env, which the Lab itself never reads. scripts/quickstart.sh checks for and reads ReliOps/.env directly
    off disk during Setup — it has no way to know about keys saved anywhere else — so without this,
    Setup would find no .env there, create a blank one from .env.example, and stop asking you to
    fill in a key you'd already saved in this tool."""
    lab_vars = read_env_file(lab_env_path())
    for provider in KNOWN_PROVIDERS:
        value = lab_vars.get(provider)
        if value:
            _write_key_to(reliops_dir() / ".env", provider, value)


def stream_setup() -> Iterator[str]:
    clone_ok: list[bool] = []
    yield from ensure_clone(clone_ok)
    if clone_ok and not clone_ok[0]:
        return
    quickstart = reliops_dir() / "scripts" / "quickstart.sh"
    if not quickstart.is_file():
        yield (
            f"no {quickstart} found — the clone above didn't finish, so there's nothing to run "
            "yet. Fix whatever the git step above reported and click Run setup again.\n"
        )
        return
    _sync_model_keys_to_clone()
    yield from _stream(["bash", "scripts/quickstart.sh", "--setup-only"], cwd=reliops_dir())


def stream_demo() -> Iterator[str]:
    """Fakes a run's output, paced like a real one, so the wizard can be demoed with no cluster,
    no API key and no 10-minute cluster build — e.g. in a meeting, before the real machine is
    ready. Clearly labelled, never mixed up with a real result file."""
    lines = [
        "[DEMO MODE — simulated output, not a real run]",
        "waiting for conductor stage... diagnosis",
        "THOUGHT: pods are Running but one keeps restarting; checking its logs first.",
        '{"action": "get_pod_status", "args": {"namespace": "hotel-reservation"}}',
        "<exit_code>0</exit_code>",
        "mongo-0   1/1   Running   3 (2m ago)",
        "THOUGHT: 3 restarts on mongo-0 — checking previous logs for the crash reason.",
        '{"action": "get_logs", "args": {"namespace": "hotel-reservation", "pod": "mongo-0", "previous": true}}',
        "<exit_code>0</exit_code>",
        "Authentication failed: command createUser requires authentication",
        '{"action": "submit", "args": {"solution": "MongoDB auth is misconfigured; createUser calls are failing."}}',
        "Submission accepted for stage 'diagnosis'.",
        "waiting for conductor stage... mitigation",
        '{"action": "patch_configmap_key", "args": {"namespace": "hotel-reservation", "configmap": "mongo-config", "key": "auth", "value": "enabled"}}',
        "<exit_code>0</exit_code>",
        '{"action": "submit", "args": {"solution": ""}}',
        "Submission accepted for stage 'mitigation'.",
        "diagnosis_pass=true  mitigation_pass=true  e2e_pass=true",
        "[DEMO MODE — this did not touch any cluster]",
    ]
    for line in lines:
        yield line + "\n"
        time.sleep(0.5)


# Result files already matched to a run. SREGym writes one `<agent>_ALL_results.csv` per invocation, so a file belongs to
# at most one run. Without this, a run that died before writing anything (an invalid key at the judge pre-flight, 10
# seconds in) was matched to the previous repeat's file, because that file was written seconds before this run began,
# and was recorded as a second copy of the previous result.
_CLAIMED_RESULT_FILES: set[str] = set()


def _latest_result_row(problem: str, after_ts: float) -> dict | None:
    """Best-effort: find SREGym's own summary CSV written after the run started and pull out the
    row for this problem. Returns None rather than a guess if nothing matches — a run with no
    parsed row still has its full raw log; it is never reported as pass/fail without this row.

    Uses csv.DictReader on the whole file, not a naive `line.split(",")` on each line (what this
    used to do). SREGym's own row embeds the judge's full reasoning/checklist as a quoted
    comma-and-newline-filled blob in one field — a raw split shifts every column after it out of
    alignment, so `row.get("problem_id")` silently stops matching. That's why a run could show
    "no row parsed" even right after SREGym itself printed that it wrote the CSV: the file was
    there and readable, this just wasn't parsing it correctly."""
    results_root = sregym_dir() / "results"
    if not results_root.is_dir():
        return None
    candidates = sorted(results_root.glob("*/*_ALL_results.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    for csv_path in candidates:
        if csv_path.stat().st_mtime < after_ts - 5:
            break
        if str(csv_path) in _CLAIMED_RESULT_FILES:
            continue
        try:
            with csv_path.open(encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
        except (OSError, csv.Error):
            continue
        for row in reversed(rows):
            if row.get("problem_id") == problem or row.get("problem") == problem:
                _CLAIMED_RESULT_FILES.add(str(csv_path))
                return row
    return None


def _find_transcript(problem: str, after_ts: float) -> str | None:
    """Path (relative to the SREGym clone) of the react-v1 transcript this run wrote, if any. Only
    reliops_v1 writes one; other agents return None and simply have no story."""
    root = sregym_dir()
    best: tuple[float, Path] | None = None
    for p in (root / "results").glob(f"*/*/{problem}/run_*/react_v1_transcript.jsonl"):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m >= after_ts - 5 and (best is None or m > best[0]):
            best = (m, p)
    return str(best[1].relative_to(root)) if best else None


def namespace_for(problem: str) -> str | None:
    """Kubernetes namespace to record for a problem, taken from the problem set's `app` column
    (hotel-reservation -> namespace hotel-reservation, verified in a real run log; other apps use
    the same convention but are unverified). The recorder tolerates a namespace that does not
    exist yet or at all: it just records nothing."""
    for s in problem_sets():
        for p in s.get("problems", []):
            if p["id"] == problem and p.get("app"):
                return p["app"]
    return None


def walkthrough_dir(run_id: str) -> Path:
    return reliops_dir() / "results" / "gui_walkthrough" / run_id


def _start_recorder(namespace: str | None, out_path: Path):
    script = reliops_dir() / "scripts" / "cluster_recorder.py"
    if not namespace or not script.is_file():
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return subprocess.Popen(
            [sys.executable, str(script), "-n", namespace, "--out", str(out_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None


def _stop_recorder(proc) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001 - never let cleanup break a finished run
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _git_commit_safe() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=reliops_dir(), capture_output=True, text=True, timeout=20)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def git_branch_safe() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=reliops_dir(), capture_output=True, text=True, timeout=20)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def transcript_stats(transcript_rel: str | None) -> dict:
    """Token and step counts from a reliops_v1 transcript (the template's own column names). Empty dict
    for agents that write no transcript; those runs simply have no cost numbers."""
    if not transcript_rel:
        return {}
    path = sregym_dir() / transcript_rel
    if not path.is_file():
        return {}
    prompt = completion = calls = actions = 0
    seen = False
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("type") == "model_call":
                    seen = True
                    calls += 1
                    u = rec.get("usage") or {}
                    # The agent writes SREGym's token format (input_tokens / output_tokens); older code and some
                    # providers use prompt_tokens / completion_tokens. Reading only the second pair gave 0 for every run.
                    prompt += int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
                    completion += int(u.get("output_tokens") or u.get("completion_tokens") or 0)
                elif rec.get("type") == "action":
                    actions += 1
    except OSError:
        return {}
    if not seen:
        return {}
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion,
            "num_llm_calls": calls, "num_tool_calls": actions}


def cards_dir() -> Path:
    return reliops_dir() / "experiments" / "problem-cards"


def list_cards() -> list[dict]:
    """Problem cards in the ReliOps clone (experiments/problem-cards/<problem_id>.md; TEMPLATE.md and
    README are not cards). The file stays the single source of truth; the Lab only displays it."""
    out = []
    d = cards_dir()
    if d.is_dir():
        for p in sorted(d.glob("*.md")):
            if p.stem.upper() in ("TEMPLATE", "README"):
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^Status:\s*\**([A-Za-z-]+)", text, re.M)
            out.append({"problem_id": p.stem, "status": (m.group(1).lower() if m else "unknown")})
    return out


def read_card(problem_id: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", problem_id or ""):
        return None
    p = cards_dir() / f"{problem_id}.md"
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None


AUDIT_KEYS = Path(__file__).resolve().parent / "audit_keys"


def _key_files(pattern: str) -> list[Path]:
    """Answer-key files shipped with the Lab (backend/audit_keys) first, then the ReliOps clone's experiments/."""
    return sorted(AUDIT_KEYS.glob(pattern)) + sorted((reliops_dir() / "experiments").glob(pattern))


def reference_text(problem_id: str) -> str | None:
    """SREGym's own reference answer (`root_cause`) for a problem, the text both judges compare against
    (from *reference-answers.json, written by ReliOps scripts/dump_root_causes.py)."""
    for p in _key_files("*reference-answers.json"):
        try:
            ans = json.loads(p.read_text(encoding="utf-8")).get("answers") or {}
        except (OSError, ValueError):
            continue
        if problem_id in ans:
            return str(ans[problem_id])
    return None


def reference_answer(problem_id: str) -> str | None:
    """The reference answer with a heading line; used as the answer key when a problem has no card."""
    t = reference_text(problem_id)
    return None if t is None else "SREGym reference answer (the text both judges compare against):\n" + t


def problem_brief(problem_id: str) -> dict | None:
    """Plain-language brief of a problem for hand labellers (name, app, what, like, place, cause, notblame), from
    *problem-briefs.json. Written from the reference answer; the reference wins where they seem to differ."""
    for p in _key_files("*problem-briefs.json"):
        try:
            b = json.loads(p.read_text(encoding="utf-8")).get("briefs") or {}
        except (OSError, ValueError):
            continue
        if problem_id in b:
            return b[problem_id]
    return None


def card_section(card: str | None, number: int) -> str | None:
    """Text of '## <number>. ...' up to the next '## ' heading; used to show 'what a correct diagnosis
    must say' next to a diagnosis a person is hand-labelling."""
    if not card:
        return None
    m = re.search(rf"^## {number}\..*?$(.*?)(?=^## |\Z)", card, re.M | re.S)
    return m.group(0).strip() if m else None


def stream_rejudge(judge_model: str, items: list[dict], on_result=None, script: Path | None = None) -> Iterator[str]:
    """Re-judges stored diagnoses with `judge_model` by running scripts/rejudge.py inside SREGym's own
    environment (so the reference answer is SREGym's, and only the judge changes). `items` are dicts with
    run_id, problem_id, submission. Each verdict is handed to `on_result` as it is read back."""
    if not items:
        yield "nothing to re-judge\n"
        return
    script = script or (reliops_dir() / "scripts" / "rejudge.py")
    if not script.is_file():
        yield f"{script} not found: git pull the ReliOps clone.\n"
        return
    work = reliops_dir() / "results" / "gui_rejudge_work"
    work.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    inp, out = work / f"{stamp}_in.jsonl", work / f"{stamp}_out.jsonl"
    inp.write_text("\n".join(json.dumps(i) for i in items) + "\n", encoding="utf-8")
    env = {"JUDGE_MODEL_ID": judge_model, "PYTHONPATH": str(sregym_dir())}
    merged = merged_env_vars()
    # A judge key/base set for the usual judge (e.g. a Gemini key) must not be sent to another provider:
    # with a different provider prefix, leave them out so LiteLLM uses that provider's own key (e.g. OPENAI_API_KEY).
    same_provider = (merged.get("JUDGE_MODEL_ID") or "").split("/", 1)[0] == judge_model.split("/", 1)[0]
    for k, v in merged.items():
        if not same_provider and k in ("JUDGE_API_KEY", "JUDGE_API_BASE"):
            continue
        env.setdefault(k, v)
    cmd = ["uv", "run", "python", str(script), "--in", str(inp), "--out", str(out)]
    # Verdicts are stored as soon as the script writes them (one JSON line per item), not only at the end,
    # so a stopped or interrupted re-judge keeps everything it finished.
    state = {"pos": 0, "n": 0, "buf": ""}

    def harvest():
        if not out.is_file():
            return
        with out.open("r", encoding="utf-8") as f:
            f.seek(state["pos"])
            chunk = f.read()
            state["pos"] = f.tell()
        data = state["buf"] + chunk
        lines = data.split("\n")
        state["buf"] = lines.pop()  # an unfinished last line waits for the next read
        for line in lines:
            if not line.strip():
                continue
            try:
                v = json.loads(line)
            except json.JSONDecodeError:
                continue
            if v.get("judge_model_id") == "dry-run":
                continue  # never store the script's test verdicts as if a judge had said them
            dims = v.get("dimensions") or {}
            rec = {"run_id": v.get("run_id"), "problem_id": v.get("problem_id"), "judge_model_id": judge_model,
                   "success": v.get("success"), "judgment": v.get("judgment"),
                   "composite_score": v.get("composite_score"),
                   "d1": (dims.get("D1") or {}).get("score"), "d2": (dims.get("D2") or {}).get("score"),
                   "d3": (dims.get("D3") or {}).get("score"), "reasoning": v.get("reasoning"),
                   "checklist": json.dumps(v.get("checklist") or [], default=str), "error": v.get("error")}
            if on_result:
                on_result(rec)
            state["n"] += 1

    for line in _stream(cmd, cwd=sregym_dir(), env=env):
        yield line
        harvest()
    state["buf"] += "\n"
    harvest()
    yield f"----- stored {state['n']} re-judge verdict(s) from {judge_model} -----\n"


def render_story(record: dict) -> str:
    """Markdown story (agent steps interleaved with cluster events) for one recorded run. Uses
    scripts/replay_trace.py from the ReliOps clone, so there is one renderer for the Lab and the
    command line. Raises FileNotFoundError with a plain explanation when the pieces are missing."""
    import importlib.util

    rel = record.get("transcript_rel")
    if not rel:
        raise FileNotFoundError("This run has no agent transcript (only reliops_v1 writes one).")
    transcript = sregym_dir() / rel
    if not transcript.is_file():
        raise FileNotFoundError(f"Transcript not found on this machine: {transcript}")
    script = reliops_dir() / "scripts" / "replay_trace.py"
    if not script.is_file():
        raise FileNotFoundError("scripts/replay_trace.py is missing; git pull the ReliOps clone.")
    spec = importlib.util.spec_from_file_location("replay_trace", script)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    cluster = walkthrough_dir(record.get("run_id", "")) / "cluster.jsonl"
    return mod.render_story(str(transcript), str(cluster) if cluster.is_file() else None)


def stream_campaign(
    *,
    agent: str,
    action_space: str | None,
    model: str,
    judge_model: str,
    problems: list[str],
    repeat_n: int = 1,
    force_build: bool,
    run_by: str | None = None,
    config_label: str | None = None,
    run_class: str = "exploration",
    record_walkthrough: bool = True,
    cells: list[tuple[str, int]] | None = None,
    manifest_id: str | None = None,
    experiment: str | None = None,
    agent_switches: list[str] | None = None,
    on_result=None,
    origin: str | None = None,
) -> Iterator[str]:
    """Runs one problem at a time (SREGym itself is single-run per process) and yields log lines
    for all of them in order, with a banner between problems. Each problem runs `repeat_n` times
    in a row (repeat_n > 1 is how you get a real n for noisy metrics like time-to-diagnose — see
    the canonical schema's `repeat_n` column). `on_result(record)` is called after each individual
    run with whatever row we could recover — the GUI uses it to push to Firestore."""
    if not sregym_dir().exists():
        yield "SREGym clone not found — run Setup first.\n"
        return

    _stop_event.clear()  # a fresh "Run test(s)" click always starts clean, even after a past stop
    _halt(None)
    repeat_n = max(1, repeat_n)
    base_env = {"AGENT_MODEL_ID": model}
    if action_space:
        base_env["REACT_V1_ACTION_SPACE"] = action_space
    switches = clean_switches(agent_switches)
    if switches and agent not in SWITCH_AGENTS:
        yield f"Agent switches only exist in {', '.join(SWITCH_AGENTS)}; {agent} would ignore {', '.join(switches)}. Nothing was run.\n"
        return
    if agent in SWITCH_AGENTS:
        for name in all_switches():
            base_env[f"REACT_V1_{name}"] = "on" if name in switches else "off"
        base_env["REACT_V1_VARIANT"] = (config_label or "").strip()
    switches_text = "+".join(switches)
    if switches:
        yield f"[agent] {agent} with switches: {switches_text}\n"
    # merged_env_vars() is this tool's own .env only (never the clone's). These go straight into the
    # subprocess's env via Popen, so the test run gets exactly what is in the Lab's .env.
    for k, v in merged_env_vars().items():
        base_env.setdefault(k, v)

    pool = key_pool(base_env)
    if not force_build:
        stale = agent_image_stale(agent)
        if stale:
            force_build = True
            yield f"[build] {stale}, so the agent image is rebuilt before the first run (a few minutes, once).\n"
    for w in preflight_warnings(base_env, model, agent, rebuilding=bool(force_build)):
        yield w + "\n"
    setup_problem = agent_setup_problem(agent) or agent_switch_problem(agent, switches)
    if setup_problem:
        yield (f"\n[stopped before the first run: {setup_problem} Every run would fail the same way, so nothing was started. "
               "Nothing is lost; run the queue again (or press Continue) after fixing it.]\n")
        _halt(setup_problem)
        return
    via_base = bool((base_env.get("AGENT_API_BASE") or "").strip())
    streak_limit = max_incomplete_streak(base_env)
    node_gate = (base_env.get("RELIOPS_NODE_GATE") or "1").strip() != "0"   # check (and heal once) the kind nodes before every run
    retry_limit = max_external_retries(base_env)
    retries: dict[tuple[str, int], int] = {}
    incomplete_streak = 0

    # `cells` (problem, repeat) pairs override the plain grid: used to run only the missing cells of a
    # frozen campaign, or one machine's slice of it.
    runs = list(cells) if cells else [(problem, rep) for problem in problems for rep in range(1, repeat_n + 1)]
    total_runs = len(runs)
    commit = _git_commit_safe()
    branch = git_branch_safe()
    yield f"[code] branch {branch or '?'} at commit {(commit or '?')[:8]}\n"
    versions = machine_versions()
    if versions:
        yield f"[machine] {versions}\n"
    net_wait_min = max_network_wait_min(base_env)
    net_hosts = network_hosts(base_env, model)
    for i, (problem, rep) in enumerate(runs, start=1):
        repeat_note = f" repeat={rep}/{repeat_n}" if repeat_n > 1 else ""
        if net_wait_min:
            down = network_problems(net_hosts)
            waited = 0.0
            while down and waited < net_wait_min * 60 and not _stop_event.is_set():
                yield (f"[network] cannot reach {'; '.join(down)}. Waiting for the connection before starting "
                       f"{problem}{repeat_note} (checked again every 30 s, up to {net_wait_min:g} min).\n")
                for _ in range(6):
                    if _stop_event.is_set():
                        break
                    time.sleep(5)
                waited += 30
                down = network_problems(net_hosts)
            if down and not _stop_event.is_set():
                yield (f"\n[stopped: the internet connection of this machine has been down for {net_wait_min:g} minutes ({'; '.join(down)}). "
                       "Check the connection (in WSL: nslookup github.com), then press Continue; finished runs are kept.]\n")
                _halt("the internet connection is down")
                return
            if waited:
                yield f"[network] connection is back after about {int(waited)} s. Starting {problem}{repeat_note}.\n"
        key_slot = None
        key_var, key_owner = ("GEMINI_API_KEY", "you") if base_env.get("GEMINI_API_KEY") else (None, None)
        picked = None
        while True:
            usable = True
            if len(pool) >= 2:
                try:
                    picked = next_key(pool)
                except KeyPoolEmpty:
                    usable = False
            elif key_var and not key_available(key_var):
                usable = False
            if usable:
                break
            wake = pool_wait_until(pool if len(pool) >= 2 else [{"var": key_var}])
            if wake is None:
                yield "[key] the key is marked dead. Stopping here; replace it or clear the mark, then run the queue again to resume.\n"
                _halt("every model key is marked dead")
                return
            yield f"[key] key quota is used up. Waiting until {time.strftime('%H:%M UTC', time.gmtime(wake))}, then the queue continues by itself.\n"
            while time.time() < wake and not _stop_event.is_set():
                time.sleep(5)
            if _stop_event.is_set():
                return
        if picked:
            slot, k = picked
            key_slot = f"{slot + 1}/{len(pool)} {k['owner']}"
            key_var, key_owner = k["var"], k["owner"]
            yield f"[key] this run uses key {key_slot}\n"
        key_problem = None
        yield (
            f"\n===== [{i}/{total_runs}] problem={problem}{repeat_note} agent={agent} "
            f"action_space={action_space or '-'} =====\n"
        )
        if not node_gate:
            bad_nodes = cluster_node_problems()
            if bad_nodes:
                yield (f"[check] cluster nodes not Ready right now: {', '.join(bad_nodes)}. SREGym tries to revive a stopped kubelet "
                       "at the start of each problem, so the run goes ahead; if it ends with 'Cluster not ready', the queue stops "
                       "and the cluster needs fixing first (kubectl get nodes).\n")
        else:
            still_bad: list = []
            yield from gate_cluster_nodes(still_bad)
            if still_bad:
                yield (f"\n[stopped: cluster nodes are still not Ready after one restart of containerd and kubelet: {', '.join(still_bad)}. "
                       "A run on a broken node would wait about 30 minutes and give no result. Open Setup & quick run, Cluster health "
                       "(restart the kind nodes, or rebuild), or run 'kubectl get nodes'. Finished runs are kept; press Continue "
                       "afterwards and only the missing cells run. Set RELIOPS_NODE_GATE=0 in .env to turn this stop off.]\n")
                _halt("cluster nodes are not Ready")
                return
        started_at = time.time()
        run_id = str(__import__("uuid").uuid4())
        recorder = None
        if record_walkthrough:
            # Cluster timeline for this run's story; read-only kubectl polling, see scripts/cluster_recorder.py.
            recorder = _start_recorder(namespace_for(problem), walkthrough_dir(run_id) / "cluster.jsonl")
        env = dict(base_env)
        if picked:
            env[pool_target(pool)] = picked[1]["value"]
        if os.environ.get("REACT_V1_LOG_OBS") is None:
            env["REACT_V1_LOG_OBS"] = "on"  # record what each command returned, for the story
        if os.environ.get("REACT_V1_LOG_OBS_MAX") is None:
            # the agent sees up to 8,000 characters of each output; the agents' default record keeps 3,000, so stories showed
            # less than the agent saw (pods named in a thought but missing from "Sees")
            env["REACT_V1_LOG_OBS_MAX"] = "9000"
        cmd = [
            "uv", "run", "main.py",
            "--agent", agent,
            "--model", model,
            "--judge-model", judge_model,
            "--problem", problem,
            "--profile", "svelte",
        ]
        first_run_of_agent = force_build and i == 1
        if first_run_of_agent:
            cmd.append("--force-build")
        elif agent in OUR_AGENTS:
            env["SREGYM_AGENT_IMAGE"] = "sregym-agent-base:latest"

        # Tee this one problem's output into its own log file as it streams, in addition to the
        # combined per-request SSE log app.py writes — so this exact run's log can be reopened and
        # read on its own from the Results tab later (see _problem_log_path's docstring).
        problem_log_path = _problem_log_path(problem, rep, repeat_n)
        try:
            with problem_log_path.open("w", encoding="utf-8") as plog:
                from_model = ModelErrorLines()
                for line in _stream(cmd, cwd=sregym_dir(), env=env):
                    plog.write(line)
                    if from_model(line) and key_var and key_problem is None:
                        key_problem = classify_key_problem(line, via_custom_base=via_base)
                    yield line
        finally:
            _stop_recorder(recorder)  # also runs if the browser tab closes mid-run
        if key_problem and key_var and KEY_EVENT_SINK:
            KEY_EVENT_SINK(key_var, key_owner, key_problem["status"], key_problem["until"], key_problem["reason"])
            when = "" if not key_problem["until"] else " until " + time.strftime("%H:%M UTC", time.gmtime(key_problem["until"]))
            yield f"[key] marked {key_owner} ({key_var}) {key_problem['status']}{when}: {key_problem['reason']}\n"
        row = _latest_result_row(problem, started_at)
        diagnosis = extract_diagnosis(row)
        transcript_rel = _find_transcript(problem, started_at)
        incomplete_kind, incomplete_reason = "", ""
        if run_incomplete(row):
            try:
                incomplete_kind, incomplete_reason = classify_incomplete(problem_log_path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                incomplete_kind, incomplete_reason = "other", "No log was recorded for this run."
        record = {
            "run_id": run_id,
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "problem_id": problem,
            "agent_id": agent,
            "action_space": action_space,
            "model_id": model,
            "judge_model_id": judge_model,
            "repeat_n": repeat_n,
            "repeat_index": rep,
            # Self-reported, not an authenticated identity — see README's "Shared results" section.
            # Whoever ran this typed it into the "Your name" field; it's a label for the team to
            # read, not an access-control boundary (the shared Firebase key has full access either way).
            "run_by": run_by or "unknown",
            # "exploration" = any config, any time; "frozen" = the agent/judge/problem set were frozen
            # for a measured campaign. The results tables keep the two apart so they are never averaged.
            "run_class": run_class if run_class in ("exploration", "frozen") else "exploration",
            "config_label": (config_label or "").strip(),
            "agent_switches": switches_text,
            # What this run belongs to, in the person's own words (one experiment can hold many runs and queue starts).
            "experiment": (experiment or "").strip(),
            # Where the run was started: "queue" (the Queue tab) or "quick" (Setup & quick run). A quick run never counts
            # as a cell of a queue, even with the same settings and experiment name. Older records have no origin.
            "origin": origin if origin in ("queue", "quick") else "",
            "transcript_rel": transcript_rel,
            "manifest_id": manifest_id,
            "git_commit": commit,
            "git_branch": branch,
            "machine_versions": versions,
            "duration_s": round(time.time() - started_at, 1),   # the whole run, start of the problem to the recorded result
            "key_slot": key_slot,
            # Why the run has no result (empty for a complete run); the Results table shows it.
            "incomplete_kind": incomplete_kind,
            "incomplete_reason": incomplete_reason,
            **transcript_stats(transcript_rel),
            **diagnosis,  # diagnosis_text, judge_reasoning, diagnosis_d1..d3, diagnosis_composite
            "row": row,  # SREGym's own metrics.md-shaped row, or None if we couldn't locate it
            "log_file": problem_log_path.name,  # served by GET /api/log/<name> — this run's own log
        }
        if on_result:
            on_result(record)
        found_note = "parsed row found" if row else "no row parsed — check the raw log above"
        repeat_suffix = f" (repeat {rep}/{repeat_n})" if repeat_n > 1 else ""
        yield f"----- recorded result for {problem}: {found_note}{repeat_suffix} -----\n"

        cell = (problem, rep)
        if (incomplete_kind in ("key", "model", "network") and retries.get(cell, 0) < retry_limit and not _stop_event.is_set()
                and (incomplete_kind != "key" or len(pool) >= 2)):  # a single bad key would only fail again
            retries[cell] = retries.get(cell, 0) + 1
            runs.insert(i, cell)  # the very next run, with the next key when the pool has one
            total_runs += 1
            yield (f"[retry] {incomplete_reason} Trying {problem}{repeat_note} again ({retries[cell]}/{retry_limit}); "
                   "this run does not count toward the stop. Set RELIOPS_RETRY_EXTERNAL=0 in .env to turn retries off.\n")
            continue

        incomplete_streak = incomplete_streak + 1 if run_incomplete(row) else 0
        if incomplete_kind == "agent" and i < total_runs and not _stop_event.is_set():
            # The agent cannot start, so every further run would end the same way within seconds.
            yield (f"\n[stopped: {incomplete_reason}. Every run would end the same way. Finished runs are kept; "
                   "after fixing it, press Continue and only the missing cells run.]\n")
            _halt(incomplete_reason or "the agent cannot start")
            return
        if streak_limit and incomplete_kind == "cluster" and i < total_runs and not _stop_event.is_set():
            # A broken cluster does not heal between runs, and each attempt costs a long wait (about 27 minutes in a real
            # log), so the queue stops at the first one instead of waiting for the streak limit.
            yield (
                f"\n[stopped: {incomplete_reason} The next runs would hit the same cluster. Open Setup & quick run, Cluster health, to see "
                "which node is down and to restart the nodes, clear stuck pods or rebuild (or run 'kubectl get nodes' yourself). "
                "Finished runs are kept and only missing cells run next time. "
                "Set RELIOPS_MAX_INCOMPLETE=0 in .env to turn this stop off.]\n"
            )
            _halt(incomplete_reason or "the cluster is not ready")
            return
        if streak_limit and incomplete_streak >= streak_limit and i < total_runs and not _stop_event.is_set():
            _halt(f"{incomplete_streak} runs in a row ended incomplete")
            yield (
                f"\n[stopped: {incomplete_streak} runs in a row ended incomplete, which usually means the setup is broken "
                "(model credential, stale agent image, cluster). The queue stops here instead of spending the night on empty runs. "
                "Look at the last log, fix it, then run the queue again; finished runs are kept and only missing cells run. "
                "Set RELIOPS_MAX_INCOMPLETE=0 in .env to turn this stop off.]\n"
            )
            return

        if _stop_event.is_set():
            remaining = total_runs - i
            yield (
                f"\n[stopped — {i}/{total_runs} run(s) done, {remaining} skipped. "
                "Every finished run above is already recorded; click Run test(s) again to pick up "
                "the rest later.]\n"
            )
            return
