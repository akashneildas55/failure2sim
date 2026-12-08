"""ONE command, failure video -> verified results, for every failure type the robot profile supports.
diagnose -> map the failure type to this robot (else: unsupported, stop) -> measure the robot's limits by physics
-> LLM designs test worlds -> physics checks they recreate the failure (redesign once if not)
-> field setup + fixes in every world -> keep only physics-verified runs -> LeRobot pack.

    python main.py --video assets/real_fails/real_fail_droid_ep3710_yellow_mug.mp4
    flags: --robot so101  --out runs/name  --n 24  --type missed_grasp (skip diagnosis's type)  --live-qualia  --no-export
"""
import argparse, json, pathlib, shutil, time
import scenarios
from diagnose import diagnose
from pipeline import run_pipeline, baseline_check, resolve_type, describe_ranges
from sim import load_profile

HERE = pathlib.Path(__file__).parent


def from_hf(repo_id: str, episode: int, live_qualia: bool, say) -> tuple[str, str, dict | None]:
    """A real recording from Hugging Face (LeRobot, with joint data): copy one episode, make an mp4 of its camera,
    and (if live) let Qualia judge it. Returns (video path, task, qualia verdict or None)."""
    import sys
    sys.path.insert(0, str(HERE / "tools"))
    from make_subset import make_subset
    import qualia_live
    name = f"{repo_id.split('/')[-1]}-ep{episode}".lower().replace("_", "-")
    clip = HERE / "runs" / "hf_clips" / f"{name}.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    folder = HERE / "runs" / "qualia_upload" / name
    if (folder / "source.json").exists() and clip.exists() and (folder / "meta" / "info.json").exists():
        say("source", f"episode {episode} of {repo_id} already copied earlier (real joint data + camera)")
    else:
        say("source", f"copying episode {episode} of {repo_id} (real joint data + camera, ~1-2 min the first time)")
        make_subset(repo_id, [episode], str(folder), mp4=str(clip))
    task = json.loads((folder / "source.json").read_text())["task"]
    q = None
    if live_qualia and qualia_live.available():
        cached = (qualia_live.CACHE / f"f2s-{name}.episodes.json").exists()
        say("qualia", "using Qualia's earlier verdict on this recording (cached, no cost)" if cached else
                      "Qualia is judging the real recording (live, ~4 min, cached afterwards)")
        try:
            q = {**qualia_live.evaluate_folder(str(folder), f"f2s-{name}", task, say=lambda s, m: say(s, m))[0],
                 "source": "qualia (live)"}
            say("qualia", f"{q['verdict']} ({q['confidence']:.0%}): {q['summary']}")
        except Exception as e:
            say("qualia", f"live check failed, continuing with the vision LLM: {str(e)[:200]}")
    return str(clip), task, q


def run(video: str | None, robot="so101", out_dir: str | None = None, n=24, task=None, progress=None,
        live_qualia=False, export=True, force_type: str | None = None, hf: tuple[str, int] | None = None) -> dict:
    say = progress or (lambda stage, msg, frac=None: print(f"[{stage}] {msg}"))
    q = None
    if hf:
        video, task, q = from_hf(hf[0], hf[1], live_qualia, say)
    out = pathlib.Path(out_dir or HERE / "runs" / pathlib.Path(video).stem)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copy(video, out / "failure.mp4")
    profile = load_profile(robot)
    log, t0 = {"video": str(video), "robot": robot, "robot_label": profile["label"], "status": "running"}, time.time()
    if hf:
        log["source_dataset"] = {"repo_id": hf[0], "episode": hf[1], "real_robot": True}

    def stop(reason):
        log.update(status="unsupported", reason=reason, seconds=round(time.time() - t0, 1))
        say("stop", f"UNSUPPORTED - {reason}. Nothing was simulated.")
        (out / "run.json").write_text(json.dumps(log, indent=2))
        return log

    # 1. diagnosis
    say("diagnose", "reading the failure video")
    fr = diagnose(video, task, live_qualia and not hf, say=lambda s, m: say(s, m), qualia_result=q)
    if force_type:
        fr.update(failure_type=force_type, forced_type=True)
    (out / "failure.json").write_text(json.dumps(fr, indent=2))
    log["diagnosis"] = fr
    say("diagnose", f"{fr['failure_type'].replace('_', ' ')}: {fr.get('root_cause', '')} (by {fr['source']})")
    if fr["failure_type"] == "unsupported":
        return stop(fr.get("unsupported_reason") or fr.get("root_cause"))

    # 2. can this robot simulate that failure type?
    ftype, note = resolve_type(profile, fr["failure_type"])
    if ftype is None:
        return stop(note)
    log.update(failure_type=ftype, failure_label=profile["failure_types"][ftype]["label"], type_note=note)
    say("plan", f"testing '{profile['failure_types'][ftype]['label']}' on the {profile['label']}" + (f" ({note})" if note else ""))

    # 3. which object shape stands in for the real object (mug -> cylinder, bowl -> small bowl, cube -> box)
    obj, obj_why = scenarios.choose_object(fr, profile)
    log.update(object=obj, object_label=profile["objects"][obj]["label"], object_why=obj_why)
    say("plan", f"simulated object: {profile['objects'][obj]['label']} ({obj_why})")

    # 4. measure the robot's limits, let the LLM design worlds, check they recreate the failure
    card = scenarios.physics_card(robot, ftype, obj=obj)
    log["physics_card"] = card
    say("measure", "physics measured where the current skill and the fixes start to fail")
    designs, spec, tried = [], scenarios.propose(fr, profile, ftype, card), []
    default = {"knobs": profile["failure_types"][ftype]["knobs"], "source": "profile default (physics-checked fallback)",
               "rationale": "the LLM's designs did not land in the useful zone, so the robot profile's ranges are used"}
    for attempt in range(4):                    # up to 3 LLM designs, then the profile's ranges
        worlds = [dict(w, object=obj) for w in scenarios.sample(spec["knobs"], n)]
        chk = baseline_check(worlds, robot, ftype)
        v = scenarios.verdict(chk)
        designs.append({**spec, "field_setup_holds": round(chk["rate"], 3), "failure_modes": chk["modes"],
                        "same_failure_share": round(chk["match"], 3), "verdict": v})
        penalty = abs(chk["rate"] - 0.5) + (0.5 if chk["match"] < 0.5 else 0.0)
        tried.append((penalty, len(designs) - 1, worlds))
        how = ", ".join(f"{c} {m}" for m, c in chk["modes"].items()) or "no failures"
        say("design", f"test design {attempt + 1}: {describe_ranges(spec['knobs'])} → current skill works in "
                      f"{chk['rate']:.0%} ({how}) → {v}")
        if v == "useful" or spec is default:
            break
        spec = scenarios.refine(fr, spec, chk, profile, ftype, card) if attempt < 2 else default
    _, chosen, worlds = tried[-1] if designs[-1]["verdict"] == "useful" else min(tried, key=lambda t: (t[0], t[1]))
    for i, dz in enumerate(designs):
        dz["chosen"] = i == chosen
    say("design", f"using test design {chosen + 1}" + ("" if designs[chosen]["verdict"] == "useful" else
                  f" (closest to useful: {designs[chosen]['verdict']}, reported as such)"))
    (out / "variations.json").write_text(json.dumps({"designs": designs, "worlds": worlds}, indent=2))
    log["designs"] = designs

    # 4. physics: field setup + cheapest fix per world, verified pack
    summary = run_pipeline(worlds, robot, ftype, str(out), progress=say, ranges=designs[chosen]["knobs"])
    log.update(status="done", summary=summary, seconds=round(time.time() - t0, 1))
    (out / "run.json").write_text(json.dumps(log, indent=2))

    # 5. LeRobot Experience Pack (standard training format)
    if export and summary["pack_episodes"]:
        try:
            from export import export_pack
            export_pack(str(out), progress=say)
            log["lerobot_pack"] = "experience_pack.zip"
        except Exception as e:
            log["lerobot_pack_error"] = str(e)[:300]
            say("export", f"LeRobot export failed (the .npz pack is still there): {e}")
        log["seconds"] = round(time.time() - t0, 1)
        (out / "run.json").write_text(json.dumps(log, indent=2))
    return log


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--video")
    ap.add_argument("--hf", help="real LeRobot recording on Hugging Face: repo_id:episode, e.g. jackvial/so101_pickplace_recap_fail_1:0")
    ap.add_argument("--robot", default="so101")
    ap.add_argument("--out")
    ap.add_argument("--n", type=int, default=24)
    ap.add_argument("--type", help="override the diagnosed failure type (for testing)")
    ap.add_argument("--live-qualia", action="store_true", help="run a new Qualia check (~4 min, ~$0.05 per clip)")
    ap.add_argument("--no-export", action="store_true")
    a = ap.parse_args()
    hf = (a.hf.rsplit(":", 1)[0], int(a.hf.rsplit(":", 1)[1])) if a.hf else None
    if not (a.video or hf):
        ap.error("give --video or --hf")
    res = run(a.video, a.robot, a.out, a.n, live_qualia=a.live_qualia, export=not a.no_export, force_type=a.type, hf=hf)
    s = res.get("summary")
    print("\nRESULT:", res["status"], res.get("reason", "") if not s else
          f"| {res['failure_type']} | field setup {s['success_rate_baseline']:.0%} -> with fix {s['success_rate_with_fix']:.0%} | "
          f"{s['recovered']} recovered, {s['not_fixable']} not fixable | {s['pack_episodes']} verified episodes | "
          f"best fix {s['recommended_fix']} | {res['seconds']} s")
