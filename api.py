"""Web API for the custom front end (web/index.html).   python api.py   ->  http://localhost:8000
Serves the page, real key checks, runs (as background jobs with live progress), results and files.
Keys arrive per request (headers X-API-Key / X-Qualia-Key) or come from the local .env; they are never logged or saved.
Only listens on localhost on purpose."""
import json, os, pathlib, re, subprocess, threading, time, uuid
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

import llm
from pipeline import describe_ranges
from sim import load_profile

HERE = pathlib.Path(__file__).parent
RUNS, WEB = HERE / "runs", HERE / "web"
CLIPS = HERE / "assets" / "real_fails"
QCACHE = HERE / "assets" / "qualia_cache"
ENV_LLM_KEY = os.environ.get("F2S_LLM_API_KEY", "")
ENV_QUALIA_KEY = os.environ.get("QUALIA_API_KEY", "")
# Cloud protection: if set, the server's own keys (and running jobs without your own key) need this access code.
# Not set on the local laptop -> behaviour unchanged there.
ACCESS_CODE = os.environ.get("F2S_ACCESS_CODE", "")


def code_ok(given: str | None) -> bool:
    import hmac
    return not ACCESS_CODE or hmac.compare_digest((given or "").strip(), ACCESS_CODE)


def guard(req: Request) -> JSONResponse | None:
    """Running work costs the server's credits: allow it with the access code, or with the visitor's own API key."""
    if code_ok(req.headers.get("x-access-code")) or req.headers.get("x-api-key"):
        return None
    return JSONResponse({"error": "access code needed (or paste your own API key on the key screen)"}, status_code=403)


async def api_config(req: Request):
    return JSONResponse({"access_code_required": bool(ACCESS_CODE)})
JOBS: dict[str, dict] = {}
RUN_LOCK = threading.Lock()                       # one run at a time (one simulator, one set of keys)

TITLES = {"so101-pickplace-recap-fail-1-ep0": "Real SO-101 · missed the cube (live Qualia)",
          "fail2-so101-tray-blue-ep3": "Real SO-101 · tray, Qualia says PASS → honest stop",
          "ep3710": "DROID · yellow mug slipped", "real_fail_droid_ep3716_green_mug": "DROID · green mug slipped",
          "real_fail_droid_ep1625_bowl": "DROID · bowl slipped (some variations not fixable)"}
OUTCOME = {"held": "held", "dropped": "dropped it", "missed": "missed it", "bumped": "bumped it",
           "knocked_over": "knocked it over", "unstable": "unstable"}
RESULT = {"nominal": "works_already", "recovered": "fixed", "not_fixable": "not_fixable", "unstable": "skipped"}
SKILL = {"grip_strength": "grip strength {}", "lift_time": "lift in {} s", "approach_time": "approach in {} s", "aim": "{}"}
AIM = {"perceived": "aim at where the camera sees the object", "blind": "go to the usual spot"}


def skill_text(s: dict | None) -> str:
    if not s:
        return ""
    return ", ".join(SKILL[k].format(AIM.get(v, v) if k == "aim" else v) for k, v in s.items() if k in SKILL)


def basename_any(p: str) -> str:
    """File name from a Windows or Linux path (saved runs may come from either)."""
    return re.split(r"[\\/]", p)[-1]


def safe_path(base: pathlib.Path, rel: str) -> pathlib.Path | None:
    p = (base / rel).resolve()
    return p if p.is_file() and base.resolve() in p.parents else None


# ---------------- key checks (real calls, nothing stored) ----------------
def detect_known(key: str, provider: str | None) -> bool:
    return provider in llm.PROVIDERS or llm.detect_provider(key) is not None or key == ENV_LLM_KEY


def check_llm(key: str, provider: str | None = None) -> dict:
    if not key:
        return {"ok": False, "error": "no API key given"}
    old, t = llm._key, time.time()
    try:
        llm.set_key(key, provider)
        if not llm.BASE_URL:
            return {"ok": False, "error": "unknown key format: choose the provider in the list"}
        label = llm.provider_label()
        tested = llm.PROVIDERS.get(llm.PROVIDER, {}).get("tested", True)
        llm.llm_json('Return {"ok": true}', max_tokens=40)
        return {"ok": True, "provider": label, "model": llm.last_model, "tested_provider": tested,
                "ms": int((time.time() - t) * 1000)}
    except Exception as e:
        msg = str(e)
        if not detect_known(key, provider):
            msg = "key format not recognised: choose the provider in the list (the default endpoint rejected it)"
        elif any(s in msg for s in ("401", "403", "Unauthorized", "invalid_api_key", "valid API key", "API_KEY_INVALID")):
            msg = f"key rejected by {llm.provider_label()}"
        elif "404" in msg:
            msg = f"{llm.provider_label()}: model '{llm.MODEL}' not available for this key (404)"
        return {"ok": False, "provider": llm.provider_label(), "error": msg[:200]}
    finally:
        llm.set_key(old)


def check_qualia(key: str) -> dict:
    import qualia_live
    if not key:
        return {"ok": None, "skipped": True, "note": "no Qualia key: demo clips use cached Qualia results"}
    if not pathlib.Path(qualia_live.EXE).exists():
        return {"ok": False, "error": "Qualia CLI not installed on this computer"}
    env = {**os.environ, "QUALIA_API_KEY": key, "QUALIA_BASE_URL": os.environ.get("QUALIA_BASE_URL", "https://api.qualia.dev"),
           "PYTHONIOENCODING": "utf-8"}
    t = time.time()
    try:
        r = subprocess.run([qualia_live.EXE, "task", "list", "-n", "1", "--json"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60, env=env)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    if r.returncode == 0:
        return {"ok": True, "ms": int((time.time() - t) * 1000), "note": "free check (lists tasks), no credits used"}
    err = (r.stderr or r.stdout).strip()
    if "Project-restricted" in err:
        err = "key works but is project-restricted: create one with scope 'Whole organization'"
    elif "401" in err or "nvalid" in err or "nauthorized" in err:
        err = "key rejected by Qualia"
    return {"ok": False, "error": err[-200:]}


async def api_check_keys(req: Request):
    body = await req.json() if (await req.body()) else {}
    use_local = bool(body.get("use_local"))
    if use_local and not code_ok(body.get("access_code")):
        return JSONResponse({"ok": False, "used_local_keys": True, "needs_code": True,
                             "llm": {"ok": False, "error": "wrong or missing access code for the server's saved keys"},
                             "qualia": {"ok": None, "skipped": True}})
    llm_key = ENV_LLM_KEY if use_local else (body.get("llm_key") or "").strip()
    q_key = ENV_QUALIA_KEY if use_local else (body.get("qualia_key") or "").strip()
    provider = None if use_local or body.get("provider") in (None, "", "auto") else body["provider"]
    res = {"llm": check_llm(llm_key, provider), "qualia": check_qualia(q_key), "used_local_keys": use_local}
    res["ok"] = bool(res["llm"]["ok"]) and res["qualia"]["ok"] is not False
    return JSONResponse(res)


# ---------------- clips and runs ----------------
async def api_clips(req: Request):
    manifest = json.loads((CLIPS / "manifest.json").read_text(encoding="utf-8-sig"))
    out = []
    for e in manifest:
        qname = pathlib.Path(e["qualia_folder"]).name.replace("_", "-") + ".json"
        out.append({"file": e["file"], "title": e["file"].removeprefix("real_fail_droid_").removesuffix(".mp4").replace("_", " "),
                    "task": e["failure_report"]["task"], "video_url": f"/files/clips/{e['file']}",
                    "has_qualia": (QCACHE / qname).exists()})
    return JSONResponse(out)


def _run_ok(p: pathlib.Path) -> dict | None:
    if p.parent.name.startswith("test_"):
        return None
    log = json.loads(p.read_text())
    if log.get("status") != "unsupported" and not log.get("failure_label"):
        return None                                   # from an older version of the system
    return log


async def api_runs(req: Request):
    out = []
    for p in sorted(RUNS.glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        log = _run_ok(p)
        if not log:
            continue
        s = log.get("summary") or {}
        v = s.get("validation") or {}
        out.append({"id": p.parent.name, "title": TITLES.get(p.parent.name, p.parent.name.replace("_", " ")),
                    "status": log["status"], "failure_type": log.get("failure_type"),
                    "baseline": s.get("success_rate_baseline"), "with_fix": s.get("success_rate_with_fix"),
                    "fresh_baseline": v.get("current_skill"), "fresh_with_fix": v.get("with_best_fix"),
                    "real_robot": bool(log.get("source_dataset")), "updated": int(p.stat().st_mtime)})
    return JSONResponse(out)


def summary_sentence(log: dict) -> str:
    s, best = log["summary"], log["summary"].get("recommended_fix") or {}
    ftype = log["failure_type"]
    field = load_profile(log["robot"])["failure_types"][ftype]["field_skill"]
    fix = skill_text({k: v for k, v in best.items() if k not in ("rescued", "of")})
    was = skill_text({k: field[k] for k in best if k in field})
    n = s["scenarios"] - s["unstable_skipped"]
    fails = n - round(s["success_rate_baseline"] * n)
    how = ", ".join(f"{OUTCOME.get(k, k)} ×{c}" for k, c in s.get("baseline_failure_modes", {}).items())
    real = " (real SO-101 recording)" if log.get("source_dataset") else ""
    obj = f" with a {log['object_label'].split(' (')[0]}" if log.get("object_label") else ""
    out = (f"The robot{real} failed: {log['failure_label'].split(' (')[0].lower()}. We rebuilt the situation in "
           f"{s['scenarios']} physics variations on a simulated {log['robot_label'].split(' (')[0]}{obj}. "
           f"Its current skill failed in {fails} of them ({how}). ")
    if best:
        out += f"{fix.capitalize()}" + (f" (instead of {was})" if was else "") + f" fixed {best['rescued']} of {best['of']}."
    if s.get("not_fixable"):
        out += f" {s['not_fixable']} variations could not be fixed by anything we tried."
    v = s.get("validation")
    if v:
        out += f" On {v['worlds']} fresh variations the fix was never tuned on: {v['current_skill']:.0%} → {v['with_best_fix']:.0%}."
    return out


def run_detail(rid: str) -> dict:
    d = RUNS / rid
    log = json.loads((d / "run.json").read_text())
    fr = log["diagnosis"]
    base = {"id": rid, "title": TITLES.get(rid, rid), "status": log["status"], "reason": log.get("reason"),
            "robot_label": log.get("robot_label"), "video_url": f"/files/runs/{rid}/failure.mp4",
            "real_robot": bool(log.get("source_dataset")), "source_dataset": log.get("source_dataset"),
            "diagnosis": {k: fr.get(k) for k in ("verdict", "confidence", "source", "failure_type", "failed_step",
                                                  "failure_timestamp_sec", "evidence", "root_cause", "type_check")},
            "report_url": f"/api/runs/{rid}/report.md"}
    if log["status"] == "unsupported":
        base["no_failure"] = "no failure found" in (log.get("reason") or "")
        return base
    s = log["summary"]
    profile = load_profile(log["robot"])
    rows = json.loads((d / "results.json").read_text())
    knobs = s["knobs"]
    best = s.get("recommended_fix")
    videos = []
    for x in rows:
        if x.get("video_before"):
            name = lambda p: f"/files/runs/{rid}/videos/{basename_any(p)}"   # works for Windows paths on Linux too
            videos.append({"before_url": name(x["video_before"]),
                           "after_url": name(x["video_after"]) if x.get("video_after") else None,
                           "label": describe_ranges({k: [x[k], x[k]] for k in knobs}),
                           "before_outcome": x["baseline_outcome"], "fix_text": skill_text(x.get("fix"))})
    base.update({
        "failure_type": log["failure_type"], "failure_label": log["failure_label"].split(" (")[0],
        "fix_label": s["fix_label"], "type_note": log.get("type_note"),
        "object": log.get("object"), "object_label": log.get("object_label"), "object_why": log.get("object_why"),
        "physics_card": log.get("physics_card"),
        "perception_noise_cm": (profile.get("perception_noise_m") or 0) * 100 if log["failure_type"] == "missed_grasp" else None,
        "designs": [{"knobs_text": describe_ranges(dz["knobs"]), "field_setup_holds": dz["field_setup_holds"],
                     "verdict": dz.get("verdict") or ("useful" if 0.15 <= dz["field_setup_holds"] <= 0.85 else
                                                      "too easy" if dz["field_setup_holds"] > 0.85 else "too hard"),
                     "chosen": bool(dz.get("chosen")), "rationale": dz.get("rationale", ""), "source": dz.get("source"),
                     "failure_modes": dz.get("failure_modes"), "same_failure_share": dz.get("same_failure_share")}
                    for dz in log["designs"]],
        "summary": {**{k: s.get(k) for k in ("scenarios", "success_rate_baseline", "success_rate_with_fix", "recovered",
                                             "not_fixable", "baseline_failure_modes", "pack_episodes", "seconds",
                                             "failure_reproduced", "same_failure_share", "matching_outcomes", "validation")},
                    "recommended_fix": {"text": skill_text({k: v for k, v in best.items() if k not in ("rescued", "of")}),
                                        "rescued": best["rescued"], "of": best["of"]} if best else None,
                    "fix_scores": [{"text": skill_text({k: v for k, v in f.items() if k not in ("rescued", "of")}),
                                    "rescued": f["rescued"], "of": f["of"]} for f in s.get("fix_scores", [])]},
        "summary_sentence": summary_sentence(log),
        "variations": [{"knobs_text": describe_ranges({k: [x[k], x[k]] for k in knobs}),
                        "baseline_outcome": x["baseline_outcome"], "result": RESULT.get(x["outcome"], x["outcome"]),
                        "fix_text": skill_text(x.get("fix")) or "—"} for x in rows],
        "videos": videos,
        "boundaries": s.get("boundaries") or [],
        "no_effect": s.get("no_effect") or [],
        "recommendation": (profile["failure_types"][log["failure_type"]].get("recommendation") or "")
                          .replace("{fix}", skill_text({k: v for k, v in (best or {}).items() if k not in ("rescued", "of")})),
        "qualia_pack_check": ({k: v for k, v in json.loads((d / "qualia_pack_check.json").read_text()).items()
                               if k in ("pass", "fail", "episodes", "warnings", "task", "dataset")}
                              if (d / "qualia_pack_check.json").exists() else None),
        "pack_url": f"/files/runs/{rid}/experience_pack.zip" if (d / "experience_pack.zip").exists() else None,
        "pack_build_url": f"/api/runs/{rid}/pack"})
    return base


async def api_run_detail(req: Request):
    rid = req.path_params["rid"]
    if not (RUNS / rid / "run.json").is_file() or "/" in rid or "\\" in rid or ".." in rid:
        return JSONResponse({"error": "no such run"}, status_code=404)
    return JSONResponse(run_detail(rid))


def verdict_line(r: dict) -> str:
    s = r["summary"]
    v = s.get("validation") or {}
    best = (s.get("recommended_fix") or {}).get("text")
    if not best or not s.get("recovered"):
        return f"{r['failure_label']}. None of the fixes we tried helped: this looks like a hard limit of the robot in these conditions."
    a, b = (v.get("current_skill"), v.get("with_best_fix")) if v else (s["success_rate_baseline"], s["success_rate_with_fix"])
    strength = "fixes most cases" if b >= 0.7 else "helps, but does not fix everything" if b - a >= 0.15 else "helps only a little"
    return f"{r['failure_label']}. {cap(best)} {strength} ({a:.0%} → {b:.0%}" + (" on unseen variations)." if v else ").")


def cap(t: str) -> str:
    return t[:1].upper() + t[1:] if t else t


async def api_report(req: Request):
    rid = req.path_params["rid"]
    if not (RUNS / rid / "run.json").is_file() or ".." in rid:
        return PlainTextResponse("no such run", status_code=404)
    r = run_detail(rid)
    base = str(req.base_url).rstrip("/")
    fr = r["diagnosis"]
    L = [f"# Failure2Sim report: {r['title']}", ""]
    if r["status"] == "unsupported":
        L += [f"**{'No failure found, nothing to fix.' if r.get('no_failure') else 'Stopped: ' + str(r['reason'])}** Nothing was simulated.", "",
              "## Diagnosis", f"- Verdict: {fr.get('verdict')}" + (f" ({fr['confidence']:.0%})" if fr.get("confidence") else ""),
              f"- Source: {fr.get('source')}"] + ([f"- Qualia: \"{fr['evidence']}\""] if fr.get("evidence") else [])
    else:
        s = r["summary"]
        v = s.get("validation")
        L += [f"**{verdict_line(r)}**", ""]
        # 1. where the fix works / stops
        if r.get("boundaries"):
            L += ["## Where the fix works, and where it stops",
                  "_One setting changed at a time over a range a bit wider than the tested one, the others kept in the middle; "
                  "each step tested 3 times with tiny nudges. Limits are approximate (≈)._"]
            L += [f"- **{cap(b['name'])}:** {b['text']}. For comparison, {b['current_text']}." for b in r["boundaries"]]
            L.append("")
        # 2. what did not help
        if r.get("no_effect"):
            L += ["## What else the fix comparison shows"] + [f"- {cap(x)}." for x in r["no_effect"]] + [""]
        # 3. recommendation
        if r.get("recommendation"):
            L += ["## Recommendation", r["recommendation"], ""]
        # 4. evidence
        L += ["## Evidence", "### Diagnosis",
              f"- Verdict: {fr.get('verdict')}" + (f" ({fr['confidence']:.0%})" if fr.get("confidence") else "") + f", by {fr.get('source')}",
              f"- Failure type: {(fr.get('failure_type') or '').replace('_', ' ')} · physical cause: {fr.get('root_cause')}"]
        if fr.get("evidence"):
            L.append(f"- Qualia: \"{fr['evidence']}\"")
        if fr.get("type_check"):
            L.append(f"- Cross-check: {fr['type_check']}")
        L += ["", "### Simulation", r["summary_sentence"], "",
              f"- Simulated object: {r.get('object_label')}" + (f" ({r['object_why']})" if r.get("object_why") else ""),
              f"- In the {s['scenarios']} tested variations: current skill {s['success_rate_baseline']:.0%} → with fixes {s['success_rate_with_fix']:.0%}"]
        if v:
            L.append(f"- **Fresh re-test** on {v['worlds']} variations the fix was never tuned on: {v['current_skill']:.0%} → {v['with_best_fix']:.0%}")
        if s.get("same_failure_share") is not None:
            L.append(f"- Same kind of failure as the real robot: {s['same_failure_share']:.0%} of simulated failures "
                     f"({' / '.join(s.get('matching_outcomes') or [])})")
        if r.get("perception_noise_cm"):
            L.append(f"- The re-aim fix sees the object through a simulated camera with ~{r['perception_noise_cm']:.0f} cm error")
        qv = r.get("qualia_pack_check")
        L += ["", "### Re-verified by Qualia at the end (training pack)"]
        if qv:
            L.append(f"- Qualia's task check: **{qv['pass']} of {qv['episodes']} episodes PASS** ('{qv['task']}')")
            L += [f"- Qualia warning on {w['episodes']} episodes: {w['text']}" for w in qv.get("warnings", [])]
        else:
            L.append("- Not run yet (use 'Verify with Qualia' on the result page)")
        L += ["", "### Test designs (the LLM proposes, physics checks)"]
        seen = {}
        for i, d in enumerate(r["designs"], 1):
            same = seen.get(d["knobs_text"])
            L.append(f"{i}. {d['knobs_text']} → current skill works in {d['field_setup_holds']:.0%} → {d['verdict']}"
                     + (" **(used)**" if d["chosen"] else "") + (f" (identical to design {same}: the LLM repeated itself)" if same else ""))
            seen.setdefault(d["knobs_text"], i)
        L += ["", "### Fixes tested"] + [f"- {cap(f['text'])}: rescues {f['rescued']} of {f['of']} failed variations" for f in s["fix_scores"]]
        if r.get("videos"):
            L += ["", "### Videos"]
            L += [f"- {x['label']}: [current skill]({base}{x['before_url']})" + (f" · [with the fix]({base}{x['after_url']})" if x.get("after_url") else " · no fix held")
                  for x in r["videos"]]
            L.append(f"- Real failure: [video]({base}{r['video_url']})")
    L += ["", "---", "Simulation only: a fix that holds in simulation still needs a test on the real robot. "
          "Sim values (friction, grip strength, offsets) are not calibrated to a real robot."]
    return Response("\n".join(L), media_type="text/markdown",
                    headers={"Content-Disposition": f'attachment; filename="{rid}_report.md"'})


# ---------------- jobs ----------------
def _new_job() -> tuple[str, dict]:
    jid = uuid.uuid4().hex[:8]
    job = JOBS[jid] = {"status": "running", "run_id": None, "progress": 0.0, "progress_text": "starting", "log": []}
    return jid, job


def _progress_cb(job):
    def say(stage, msg, frac=None):
        if frac is not None:
            job["progress"], job["progress_text"] = round(float(frac), 3), msg
            if stage == "physics":
                job["log"].append({"stage": stage, "msg": msg})
        else:
            job["log"].append({"stage": stage, "msg": msg})
            job["progress_text"] = msg
    return say


def _with_keys(llm_key: str, qualia_key: str, fn, provider: str | None = None):
    """Run fn with the request's keys (or the local .env keys), then restore. Keys only live in memory."""
    old_llm, old_q = llm._key, os.environ.get("QUALIA_API_KEY", "")
    try:
        llm.set_key(llm_key or ENV_LLM_KEY, provider if llm_key else None)
        os.environ["QUALIA_API_KEY"] = qualia_key or ENV_QUALIA_KEY
        return fn()
    finally:
        llm.set_key(old_llm)
        os.environ["QUALIA_API_KEY"] = old_q


async def api_run(req: Request):
    import main
    if (blocked := guard(req)):
        return blocked
    body = await req.json()
    llm_key, q_key = req.headers.get("x-api-key", ""), req.headers.get("x-qualia-key", "")
    provider = req.headers.get("x-llm-provider") or None
    provider = None if provider == "auto" else provider
    if RUN_LOCK.locked():
        return JSONResponse({"error": "another run is in progress, try again in a minute"}, status_code=409)
    jid, job = _new_job()
    hf = None
    if body.get("hf"):
        repo, _, ep = body["hf"].rpartition(":")
        if not repo or not ep.isdigit():
            return JSONResponse({"error": "use the form owner/dataset:episode"}, status_code=400)
        hf, video = (repo, int(ep)), None
    elif body.get("upload"):
        p = safe_path(RUNS / "uploads", body["upload"])
        if not p:
            return JSONResponse({"error": "upload not found"}, status_code=400)
        video = str(p)
    else:
        p = safe_path(CLIPS, body.get("clip", ""))
        if not p:
            return JSONResponse({"error": "unknown clip"}, status_code=400)
        video = str(p)
    task = (body.get("task") or "").strip() or None

    def work():
        with RUN_LOCK:
            try:
                out = RUNS / (pathlib.Path(video).stem if video else f"{hf[0].split('/')[-1]}-ep{hf[1]}".lower().replace("_", "-"))
                if video and pathlib.Path(video).stem == "real_fail_droid_ep3710_yellow_mug":
                    out = RUNS / "ep3710"
                log = _with_keys(llm_key, q_key, lambda: main.run(video, body.get("robot", "so101"), str(out),
                                                                 int(body.get("n", 24)), task=task, progress=_progress_cb(job),
                                                                 live_qualia=bool(body.get("live_qualia")), export=False, hf=hf),
                                 provider)
                job.update(status="done", run_id=out.name, progress=1.0,
                           progress_text="unsupported: " + (log.get("reason") or "") if log["status"] == "unsupported" else "done")
            except Exception as e:
                job.update(status="error", progress_text=f"{type(e).__name__}: {str(e)[:300]}")

    threading.Thread(target=work, daemon=True).start()
    return JSONResponse({"job_id": jid})


async def api_build_pack(req: Request):
    from export import export_pack
    if (blocked := guard(req)):
        return blocked
    rid = req.path_params["rid"]
    if not (RUNS / rid / "run.json").is_file() or ".." in rid:
        return JSONResponse({"error": "no such run"}, status_code=404)
    jid, job = _new_job()

    def work():
        with RUN_LOCK:
            try:
                export_pack(str(RUNS / rid), progress=_progress_cb(job))
                job.update(status="done", run_id=rid, progress=1.0, progress_text="training pack ready")
            except Exception as e:
                job.update(status="error", progress_text=f"{type(e).__name__}: {str(e)[:300]}")

    threading.Thread(target=work, daemon=True).start()
    return JSONResponse({"job_id": jid})


async def api_upload(req: Request):
    """Raw-body upload (no multipart library needed): POST /api/upload?name=clip.mp4 with the file as the body."""
    if (blocked := guard(req)):
        return blocked
    name = re.sub(r"[^\w.\-]", "_", pathlib.Path(req.query_params.get("name", "upload.mp4")).name)
    if not name.lower().endswith(".mp4"):
        return JSONResponse({"error": "only .mp4 videos"}, status_code=400)
    data = await req.body()
    if len(data) > 200 * 1024 * 1024:
        return JSONResponse({"error": "video too large (max 200 MB)"}, status_code=413)
    (RUNS / "uploads").mkdir(parents=True, exist_ok=True)
    (RUNS / "uploads" / name).write_bytes(data)
    return JSONResponse({"name": name, "bytes": len(data)})


async def api_thumb(req: Request):
    """First frame of a run's failure video (cached as thumb.jpg) for the film reel."""
    rid = req.path_params["rid"]
    d = RUNS / rid
    if ".." in rid or not (d / "failure.mp4").is_file():
        return PlainTextResponse("not found", status_code=404)
    thumb = d / "thumb.jpg"
    if not thumb.exists():
        import imageio.v3 as iio
        from PIL import Image
        frames = iio.imread(d / "failure.mp4", index=None)
        img = Image.fromarray(frames[len(frames) // 3]).convert("RGB")
        img.thumbnail((320, 240))
        img.save(thumb, quality=80)
    return FileResponse(thumb)


async def api_qualia_verify(req: Request):
    """End-of-run re-verification: Qualia checks our training pack (builds it first if needed). Costs Qualia credits."""
    if (blocked := guard(req)):
        return blocked
    rid = req.path_params["rid"]
    if not (RUNS / rid / "run.json").is_file() or ".." in rid:
        return JSONResponse({"error": "no such run"}, status_code=404)
    import qualia_live
    q_key = req.headers.get("x-qualia-key", "")
    if not qualia_live.available() and not q_key:
        return JSONResponse({"error": "Qualia is not available on this server"}, status_code=400)
    jid, job = _new_job()

    def work():
        with RUN_LOCK:
            try:
                import sys
                sys.path.insert(0, str(HERE / "tools"))
                from qualia_check_pack import check_pack
                say = _progress_cb(job)
                _with_keys("", q_key, lambda: check_pack(rid, say=lambda s, m, f=None: say(s, m, f)))
                job.update(status="done", run_id=rid, progress=1.0, progress_text="Qualia verification done")
            except Exception as e:
                job.update(status="error", progress_text=f"{type(e).__name__}: {str(e)[:300]}")

    threading.Thread(target=work, daemon=True).start()
    return JSONResponse({"job_id": jid})


async def api_job(req: Request):
    job = JOBS.get(req.path_params["jid"])
    return JSONResponse(job) if job else JSONResponse({"error": "no such job"}, status_code=404)


# ---------------- files and page ----------------
async def files_clips(req: Request):
    p = safe_path(CLIPS, req.path_params["path"])
    return FileResponse(p) if p else PlainTextResponse("not found", status_code=404)


async def files_runs(req: Request):
    p = safe_path(RUNS, req.path_params["path"])
    return FileResponse(p) if p else PlainTextResponse("not found", status_code=404)


async def page(req: Request):
    p = WEB / "index.html"
    return FileResponse(p) if p.exists() else PlainTextResponse("put the front end at web/index.html", status_code=404)


app = Starlette(routes=[
    Route("/", page),
    Route("/api/check-keys", api_check_keys, methods=["POST"]), Route("/api/config", api_config),
    Route("/api/clips", api_clips), Route("/api/runs", api_runs),
    Route("/api/runs/{rid}", api_run_detail), Route("/api/runs/{rid}/report.md", api_report),
    Route("/api/runs/{rid}/pack", api_build_pack, methods=["POST"]),
    Route("/api/runs/{rid}/qualia-verify", api_qualia_verify, methods=["POST"]),
    Route("/api/run", api_run, methods=["POST"]), Route("/api/jobs/{jid}", api_job),
    Route("/api/upload", api_upload, methods=["POST"]), Route("/api/runs/{rid}/thumb.jpg", api_thumb),
    Route("/files/clips/{path:path}", files_clips), Route("/files/runs/{path:path}", files_runs),
])

async def web_file(req: Request):
    p = safe_path(WEB, req.path_params["path"])
    return FileResponse(p) if p else PlainTextResponse("not found", status_code=404)

app.routes.append(Route("/web/{path:path}", web_file))

if __name__ == "__main__":
    # Local default: only this computer can reach it. For a cloud deploy set F2S_HOST=0.0.0.0 and PORT (Cloud Run sets
    # PORT itself) - but add access protection first: runs fall back to the server's own .env keys.
    uvicorn.run(app, host=os.environ.get("F2S_HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                log_level="warning")
