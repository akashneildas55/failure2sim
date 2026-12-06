"""Step 4: failure video -> failure.json.
Order: Qualia verdict + moment (cached result, or live later) -> vision LLM explains the physical cause around
that moment. Bare video: vision LLM alone. No LLM: the clip's manual report. Nothing at all: "unsupported".
failure_type is "slip_drop" (what our simulation can test) or "unsupported" (we stop and say so).

    python diagnose.py assets/real_fails/real_fail_droid_ep3710_yellow_mug.mp4
"""
import json, pathlib, sys
import numpy as np
import imageio.v3 as iio
from PIL import Image
import llm

HERE = pathlib.Path(__file__).parent
CLIPS = HERE / "assets" / "real_fails"
QUALIA_CACHE = HERE / "assets" / "qualia_cache"
STEPS = "reach|grasp|lift|transport|place"
TYPES = ("slip_drop", "missed_grasp", "collision", "other", "none")


def known_clip(video: str) -> dict | None:
    """The clip's entry in the demo manifest (Filip's 6 DROID failures), if it is one of them."""
    name = pathlib.Path(video).name
    for e in json.loads((CLIPS / "manifest.json").read_text(encoding="utf-8-sig")):
        if e["file"] == name:
            return e
    return None


def qualia_cached(entry: dict | None) -> dict | None:
    if not entry:
        return None
    p = QUALIA_CACHE / (pathlib.Path(entry["qualia_folder"]).name.replace("_", "-") + ".json")
    if p.exists():
        ep = json.loads(p.read_text(encoding="utf-8-sig"))["episodes"][0]
        return {**ep, "source": "qualia (cached)"}
    return None


def frames(video: str, n: int = 8, around: float | None = None, span: float = 2.5, width: int = 448):
    """n evenly spaced frames (whole clip, or +-span s around a moment), shrunk to keep the request small."""
    allf = iio.imread(video, index=None)
    fps = float(iio.immeta(video).get("fps", 30) or 30)
    lo, hi = 0, len(allf) - 1
    if around is not None:
        lo, hi = max(0, int((around - span) * fps)), min(hi, int((around + span) * fps))
    out = []
    for i in np.linspace(lo, hi, n).astype(int):
        img = Image.fromarray(allf[i])
        img = img.resize((width, int(img.height * width / img.width)))
        out.append((f"frame at t={i / fps:.2f}s", np.asarray(img.convert("RGB"))))
    return out, len(allf) / fps


QUALIA_HINTS = {"slip_drop": ("slip", "drops", "dropped", "falls", "fell", "loses its grip", "out of the gripper"),
                "missed_grasp": ("never grasp", "misses", "missed", "without grasping", "fails to grasp", "beside",
                                 "returns empty", "not picked up", "never picks")}


def qualia_type_hint(summary: str) -> str | None:
    """Rough reading of Qualia's own sentence. Only used to FLAG disagreement, never to override:
    'the gripper rises empty' can mean a miss or a slip, and gripper data beats words."""
    s = (summary or "").lower()
    hits = [t for t, words in QUALIA_HINTS.items() if any(w in s for w in words)]
    return hits[0] if len(hits) == 1 else None


def _type(raw: str) -> str:
    raw = (raw or "").lower()
    return raw if raw in TYPES else "other"


def explain_with_vlm(task: str, video: str, q: dict | None, telemetry: dict | None) -> dict:
    hint = ""
    if q:
        hint += (f'\nA failure-detection system (Qualia) judged it {q["verdict"]} ({q["confidence"]:.0%}) and reported '
                 f'at t={q["time_seconds"]}s: "{q["summary"]}". The frames are around that moment.')
    if telemetry and telemetry.get("slip_s") is not None:
        hint += (f"\nGripper data: it closed on the object, lifted it {telemetry['lift_before_slip_m'] * 100:.0f} cm, "
                 f"and at t={telemetry['slip_s']}s the object slipped out and the gripper snapped shut.")
    around = q["time_seconds"] if q and q.get("time_seconds") is not None else (telemetry or {}).get("slip_s")
    imgs, duration = frames(video, 8, around=around)   # NVIDIA rejects requests with 16 images (HTTP 422)
    prompt = f"""You are a robotics failure analyst. The frames show one robot episode, task: "{task}".{hint}
Classify the failure:
- "slip_drop": the robot held the object but it slipped out or fell during grasp or lift
- "missed_grasp": the gripper never got hold of the object
- "collision": the robot hit something / knocked the object over
- "other": a different failure;  "none": the task succeeded
Give the failed primitive ({STEPS}), the earliest time the failure is visible (0-{duration:.1f} s), and one sentence
naming the PHYSICAL cause (e.g. smooth/glossy surface, too heavy, grasp point off-centre, lift too fast).
JSON: {{"failure_type": str, "failed_step": str, "failure_timestamp_sec": number, "root_cause": str, "confidence": number 0-1}}"""
    out = llm.llm_json(prompt, imgs)
    return {"failure_type": _type(out.get("failure_type")), "failed_step": out.get("failed_step"),
            "failure_timestamp_sec": out.get("failure_timestamp_sec"), "root_cause": out.get("root_cause", ""),
            "vlm_confidence": out.get("confidence"), "vlm_model": llm.last_model}


def get_qualia(video: str, task: str, entry: dict | None, live: bool, say=print) -> dict | None:
    """Qualia's verdict: Filip's cached result, our own cached live result, or (if live) a new live check."""
    import qualia_live
    q = qualia_cached(entry)
    if q:
        return q
    hit = qualia_live.cached(video)
    if hit:
        return {**hit, "source": "qualia (cached live run)"}
    if live:
        # Qualia rejects video-only uploads ("no action/state training channels"): a live check needs a real
        # recording with joint data, e.g. main.py --hf repo:episode. So a bare mp4 goes to the vision LLM only.
        say("qualia", "live Qualia needs a recording with joint data (use a Hugging Face LeRobot episode); "
                      "this plain video goes to the vision LLM")
    return None


def diagnose(video: str, task: str | None = None, live_qualia: bool = False, say=lambda s, m: print(f"[{s}] {m}"),
             qualia_result: dict | None = None) -> dict:
    """qualia_result: a verdict already obtained (e.g. a live check on a real LeRobot recording with joint data)."""
    entry = known_clip(video)
    task = task or (entry["failure_report"]["task"] if entry else "pick up the object and lift it")
    q = qualia_result or get_qualia(video, task, entry, live_qualia, say)
    if q and not qualia_result:                      # announce cached verdicts too (the live path announces its own)
        say("qualia", f"{q['verdict']} ({round((q.get('confidence') or 0) * 100)}%): {q.get('summary', '')}")
    tel = entry.get("telemetry") if entry else None
    fr = {"episode_id": pathlib.Path(video).stem, "task": task, "status": "failed", "evidence": "",
          "verdict": None, "confidence": None, "source": None}
    llm_error = None
    if q:
        fr.update(verdict=q["verdict"], confidence=q["confidence"], evidence=q["summary"],
                  failure_timestamp_sec=q["time_seconds"], status="failed" if q["verdict"] == "FAIL" else "succeeded")
    if llm.has_llm():
        try:
            v = explain_with_vlm(task, video, q, tel)
            if q:                                   # Qualia owns verdict + moment, the VLM adds the cause
                v.pop("failure_timestamp_sec")
            if tel and tel.get("slip_s") is not None:
                v["failure_type"] = "slip_drop"     # gripper data settles WHAT happened
                v["failed_step"] = "lift" if tel.get("lift_before_slip_m", 0) >= 0.01 else "grasp"
            fr.update(v, source=(q["source"] + " + " if q else "") + "vision LLM")
            if fr["confidence"] is None:
                fr["confidence"] = v.get("vlm_confidence")
        except Exception as e:
            llm_error = str(e)[:200]
            print(f"[diagnose] vision LLM failed: {e}")
    if q and fr.get("failure_type"):
        hint = qualia_type_hint(q.get("summary", ""))
        fr["qualia_type_hint"] = hint
        decider = "the robot's gripper data" if tel and tel.get("slip_s") is not None else "the vision LLM"
        fr["type_check"] = (f"Qualia's words fit more than one failure type (e.g. 'rises empty' can be a miss or a slip); "
                            f"{decider} decided '{fr['failure_type'].replace('_', ' ')}'") if hint is None else (
            "Qualia's words agree" if hint == fr["failure_type"] else
            f"Qualia's words suggest {hint.replace('_', ' ')}; kept {fr['failure_type'].replace('_', ' ')}"
            + (" (gripper data)" if tel and tel.get("slip_s") is not None else " (vision LLM)"))
    if not fr["source"] and entry:                 # no LLM: hand-written report for the demo clip
        m = entry["failure_report"]
        fr.update({k: m[k] for k in ("failure_timestamp_sec", "failed_step", "root_cause")},
                  failure_type="slip_drop", source=(q["source"] + " + " if q else "") + "manual")
    if not fr["source"]:
        fr.update(failure_type="unsupported", source="none",
                  root_cause="could not diagnose: no Qualia result, and " +
                             (f"the vision LLM failed ({llm_error})" if llm_error else "no LLM key was given"))
    if fr["status"] == "succeeded" or fr.get("failure_type") == "none":
        fr["failure_type"] = "unsupported"
        fr["unsupported_reason"] = "no failure found in this video"
    elif fr["failure_type"] == "other":
        fr["failure_type"] = "unsupported"
        fr["unsupported_reason"] = "the failure is not one of the types we can simulate (slip/drop, missed grasp, collision)"
    return fr                     # whether THIS robot can simulate the type is decided by main.py from its profile


if __name__ == "__main__":
    print(json.dumps(diagnose(sys.argv[1]), indent=2))
