"""Step 3: failure.json -> test worlds (variations.json), for any failure type the robot profile supports.
1. physics_card(): measure, by simulation, where the field setup and the strongest fix start failing on each knob.
2. The LLM picks a [low, high] range per knob (within hard bounds) using that card + the diagnosis.
3. Code clips the ranges and spreads N worlds evenly over them. LLM failure -> the profile's default ranges.
Physics then checks the worlds actually recreate the failure (main.py), with one redesign if not.

    python scenarios.py runs/x/failure.json slip_drop
"""
import json, pathlib, sys
import numpy as np
import llm
from sim import Robot, load_profile


def choose_object(failure: dict, profile: dict) -> tuple[str, str]:
    """Pick the simulated object shape from the task text and diagnosis ('pick up the mug' -> cylinder)."""
    import re
    for field in ("task", "evidence", "root_cause"):          # the task text is the most reliable source
        text = str(failure.get(field, "")).lower()
        for name, spec in profile.get("objects", {}).items():
            hit = next((w for w in spec.get("words", []) if re.search(rf"\b{re.escape(w)}(e?s)?\b", text)), None)
            if hit:
                return name, f"the {'task' if field == 'task' else 'diagnosis'} mentions '{hit}'"
    default = profile["nominal_world"].get("object", "box")
    return default, "the real object has no matching shape in this simulator, so the default box stands in for it"


def physics_card(robot: str, failure_type: str, steps=13, obj: str | None = None) -> str:
    """Plain-text facts measured right now: for each knob, which values make the field setup / best fix fail."""
    r = Robot(robot)
    ft = r.p["failure_types"][failure_type]
    obj = obj or r.p["nominal_world"].get("object", "box")
    field, strong = ft["field_skill"], {**ft["field_skill"], **ft["fixes"][-1]}
    lines = [f"Outcomes per tested value (field setup / strongest fix). The real failure looks like: "
             f"{' or '.join(ft['matching_outcomes'])}."]
    for knob in ft["knobs"]:
        lo, hi = r.p["bounds"][knob]
        vals = np.linspace(lo, hi, steps)
        base = {k: (a + b) / 2 for k, (a, b) in ft["knobs"].items() if k != knob}
        base["object"] = obj
        cells = []
        for v in vals:
            f_out = r.simulate({**base, knob: v}, field)[0]["outcome"]
            s_out = r.simulate({**base, knob: v}, strong)[0]["outcome"]
            cells.append(f"{v:.3g}: {f_out}/{s_out}")
        others = {k: round(v, 3) for k, v in base.items() if k != "object"}
        lines.append(f"- {knob} (object: {obj}; other knobs at {json.dumps(others)}): " + "; ".join(cells))
    return "\n".join(lines)


def _clip(knobs: dict, profile: dict, allowed) -> dict:
    out = {}
    for k in allowed:
        lo, hi = profile["bounds"][k]
        a, b = knobs.get(k, profile["_default_knobs"][k])
        a, b = sorted((float(np.clip(a, lo, hi)), float(np.clip(b, lo, hi))))
        out[k] = [round(a, 4), round(b, 4)]
    return out


def _ask(prompt: str, profile: dict, allowed) -> dict:
    out = llm.llm_json(prompt)
    knobs = {k: [float(x) for x in out["knobs"][k]] for k in allowed if k in out.get("knobs", {})}
    return {"knobs": _clip(knobs, profile, allowed), "rationale": str(out.get("rationale", ""))[:400],
            "source": f"llm:{llm.last_model}"}


def _prompt_head(failure: dict, profile: dict, ftype: str, card: str) -> str:
    ft = profile["failure_types"][ftype]
    bounds = {k: profile["bounds"][k] for k in ft["knobs"]}
    return f"""A real robot failed. Diagnosis: {json.dumps(failure)}
We test this failure type in a MuJoCo simulation of the {profile['label']}: "{ft['label']}".
Knobs we can vary, with hard bounds: {json.dumps(bounds)} (friction [-], mass [kg], offsets [m], offset_y = sideways).
Physics measurements made just now:
{card}"""


def propose(failure: dict, profile: dict, ftype: str, card: str) -> dict:
    allowed = list(profile["failure_types"][ftype]["knobs"])
    profile = {**profile, "_default_knobs": profile["failure_types"][ftype]["knobs"]}
    if llm.has_llm():
        prompt = _prompt_head(failure, profile, ftype, card) + f"""
Choose a [low, high] range for each knob so the worlds RECREATE this failure and its neighbours: the range must
cross the boundary where the field setup starts failing (some worlds easy, some as hard as the real failure),
and should mostly stay where the strongest fix still works. Keep a knob narrow if the diagnosis gives no reason to vary it.
JSON: {{"knobs": {{{", ".join(f'"{k}": [low, high]' for k in allowed)}}}, "rationale": "one sentence linking the diagnosis to the ranges"}}"""
        try:
            return _ask(prompt, profile, allowed)
        except Exception as e:
            print(f"[scenarios] LLM failed, using the profile's default ranges: {e}")
    return {"knobs": _clip({}, profile, allowed), "source": "profile default",
            "rationale": "default ranges for this failure type (no LLM available)"}


def verdict(check: dict) -> str:
    """useful | too easy | too hard | wrong failure. Useful tests make the field setup fail in some worlds
    but not all, and mostly in the SAME way as the real robot (e.g. 'missed' for a missed grasp)."""
    if check["rate"] > 0.85:
        return "too easy"
    if check["rate"] < 0.15:
        return "too hard"
    if check["match"] < 0.5:
        return "wrong failure"
    return "useful"


def needs_redesign(check) -> bool:
    if isinstance(check, (int, float)):                    # old callers pass just the success rate
        return not (0.15 <= check <= 0.85)
    return verdict(check) != "useful"


def refine(failure: dict, spec: dict, check, profile: dict, ftype: str, card: str) -> dict:
    allowed = list(profile["failure_types"][ftype]["knobs"])
    profile = {**profile, "_default_knobs": profile["failure_types"][ftype]["knobs"]}
    check = check if isinstance(check, dict) else {"rate": check, "modes": {}, "match": 1.0, "matching_outcomes": []}
    v = verdict(check)
    problem = {"too easy": f"did NOT recreate the failure: the field setup still succeeded in {check['rate']:.0%} of worlds",
               "too hard": f"are too hard to learn from: the field setup succeeded in only {check['rate']:.0%} of worlds",
               "wrong failure": f"recreated the WRONG kind of failure: the field setup failed as {check['modes']}, but the "
                                f"real robot's failure was {' or '.join(check['matching_outcomes'])}"}.get(v, "")
    if llm.has_llm():
        prompt = _prompt_head(failure, profile, ftype, card) + f"""
These ranges {problem}: {json.dumps(spec['knobs'])}.
Redesign them so the field setup fails in roughly 30-70% of worlds, mostly as {' or '.join(check['matching_outcomes']) or 'the real failure'}
(use the per-value outcomes in the measurements above).
JSON: {{"knobs": {{{", ".join(f'"{k}": [low, high]' for k in allowed)}}}, "rationale": "one sentence"}}"""
        try:
            new = _ask(prompt, profile, allowed)
            new["source"] += " (redesigned)"
            return new
        except Exception as e:
            print(f"[scenarios] LLM redesign failed: {e}")
    return {"knobs": _clip({}, profile, allowed), "source": "profile default (redesigned)",
            "rationale": "fell back to the profile's default ranges, which are known to cross the boundary"}


def sample(knobs: dict, n: int = 24, seed: int = 0) -> list[dict]:
    """Spread n worlds evenly over each range (stratified), sorted for readable tables."""
    rng = np.random.default_rng(seed)
    cols = {}
    for k, (lo, hi) in knobs.items():
        u = (rng.permutation(n) + rng.uniform(size=n)) / n if hi > lo else np.zeros(n)
        cols[k] = lo + u * (hi - lo)
    worlds = [{k: round(float(cols[k][i]), 4) for k in knobs} for i in range(n)]
    return sorted(worlds, key=lambda w: tuple(w.values()))


if __name__ == "__main__":
    path, ftype = pathlib.Path(sys.argv[1]), sys.argv[2]
    failure, profile = json.loads(path.read_text(encoding="utf-8-sig")), load_profile("so101")
    card = physics_card("so101", ftype)
    print(card)
    spec = propose(failure, profile, ftype, card)
    print(json.dumps(spec, indent=2))
