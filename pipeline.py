"""run_pipeline(worlds, failure_type) -> physics-verified results.
For every world: run the field setup (the skill that failed). If it fails, try the fixes for this failure type
from the robot profile, cheapest first. Only runs that physics says HELD go into the pack. No LLM, no web code.

    python pipeline.py slip_drop      -> default worlds for that failure type on the SO-101
"""
import json, pathlib, sys, time
import numpy as np
from sim import Robot, save_video, load_profile

HERE = pathlib.Path(__file__).parent


def resolve_type(profile: dict, failure_type: str) -> tuple[str | None, str | None]:
    """Map a diagnosed failure type to one this robot can simulate. Returns (type, note) or (None, reason)."""
    if failure_type in profile["failure_types"]:
        return failure_type, None
    alias = profile.get("failure_aliases", {}).get(failure_type)
    if alias:
        return alias["to"], alias["why"]
    supported = ", ".join(profile["failure_types"])
    return None, f"failure type '{failure_type}' cannot be simulated for {profile['label']} (supported: {supported})"


def default_worlds(profile: dict, failure_type: str, n=24) -> list[dict]:
    from scenarios import sample
    return sample(profile["failure_types"][failure_type]["knobs"], n)


def baseline_check(worlds: list[dict], robot="so101", failure_type="slip_drop") -> dict:
    """Quick check, no videos: how often does the unchanged field setup succeed, and HOW does it fail?
    match = share of its failures that are the same kind as the real one (e.g. 'missed' for a missed grasp)."""
    r = Robot(robot)
    ft = r.p["failure_types"][failure_type]
    outs = [r.simulate(w, ft["field_skill"])[0]["outcome"] for w in worlds]
    fails = [o for o in outs if o != "held"]
    modes = {o: fails.count(o) for o in sorted(set(fails))}
    match = sum(o in ft["matching_outcomes"] for o in fails) / len(fails) if fails else 0.0
    return {"rate": outs.count("held") / len(outs) if outs else 0.0, "modes": modes, "match": match,
            "matching_outcomes": ft["matching_outcomes"]}


def baseline_rate(worlds: list[dict], robot="so101", failure_type="slip_drop") -> float:
    return baseline_check(worlds, robot, failure_type)["rate"]


KNOB_TEXT = {"friction": ("friction", 1, ""), "mass": ("weight", 1, " kg"),
             "offset_x": ("forward/back offset", 100, " cm"), "offset_y": ("sideways offset", 100, " cm")}


def describe_ranges(knobs: dict) -> str:
    """{"friction": [0.3, 0.5], "offset_y": [-0.02, 0.02]} -> 'friction 0.3–0.5 · sideways offset -2–2 cm'"""
    out = []
    for k, (lo, hi) in knobs.items():
        name, scale, unit = KNOB_TEXT.get(k, (k, 1, ""))
        a, b = lo * scale, hi * scale
        out.append(f"{name} {a:.3g}{unit}" if abs(a - b) < 1e-9 else f"{name} {a:.3g}–{b:.3g}{unit}")
    return " · ".join(out)


def _segments(vals, ok):
    """Contiguous runs of True in ok -> [(first value, last value), ...]"""
    segs, start = [], None
    for v, o in zip(list(vals) + [None], list(ok) + [False]):
        if o and start is None:
            start = prev = v
        elif o:
            prev = v
        elif start is not None:
            segs.append((start, prev))
            start = None
    return segs


def _fmt(knob, v):
    name, scale, unit = KNOB_TEXT.get(knob, (knob, 1, ""))
    return f"{v * scale:.2g}{unit}"


def _describe_region(knob, vals, rates, what) -> str:
    """Turn per-step hold rates into one plain sentence: 'holds above ≈0.24', 'holds between ≈-4 and ≈3 cm', ..."""
    ok = [x >= 0.5 for x in rates]
    lo, hi = vals[0], vals[-1]
    if all(x >= 0.9 for x in rates):
        return f"{what} holds across the whole range ({_fmt(knob, lo)} to {_fmt(knob, hi)})"
    if not any(ok):
        return f"{what} fails across the whole range ({_fmt(knob, lo)} to {_fmt(knob, hi)})"
    segs = _segments(vals, ok)
    a, b = max(segs, key=lambda s: s[1] - s[0])                  # the main working region (ignore single-step blips)
    if a == lo and b == hi:
        return f"{what} mostly holds across the range ({_fmt(knob, lo)} to {_fmt(knob, hi)}), with some failures"
    if b == hi:
        return f"{what} holds above ≈{_fmt(knob, a)}"
    if a == lo:
        return f"{what} holds below ≈{_fmt(knob, b)}"
    return f"{what} holds between ≈{_fmt(knob, a)} and ≈{_fmt(knob, b)}"


def boundary_sweep(r: Robot, ft: dict, best: dict, ranges: dict, obj: str, steps=13, trials=3) -> list[dict]:
    """Where does the fix work? Move one knob at a time across a range a bit WIDER than the tested one (others at the
    middle), test each step `trials` times with tiny nudges to the other knobs, and record how often the current
    skill / the best fix holds. Single-step flips at the edge are simulation noise, so we report hold RATES and one
    main region. ~5-10 s of physics."""
    field = ft["field_skill"]
    fx = {k: v for k, v in best.items() if k not in ("rescued", "of")}
    mids = {k: (lo + hi) / 2 for k, (lo, hi) in ranges.items()}
    rng = np.random.default_rng(7)
    out = []
    for knob, (lo, hi) in ranges.items():
        if hi - lo < 1e-9:
            continue
        blo, bhi = r.p["bounds"][knob]
        span = hi - lo
        a, b = max(blo, lo - 0.5 * span), min(bhi, hi + 0.5 * span)
        vals = [float(v) for v in np.linspace(a, b, steps)]
        cur_rate, fix_rate, fails = [], [], set()
        for v in vals:
            c_ok = x_ok = 0
            for _ in range(trials):
                w = {k: m + rng.uniform(-0.02, 0.02) * (ranges[k][1] - ranges[k][0]) for k, m in mids.items()}
                w.update({knob: v, "object": obj})
                c = r.simulate(w, field)[0]["outcome"]
                x = c if c == "held" else r.simulate(w, {**field, **fx})[0]["outcome"]
                c_ok += c == "held"
                x_ok += x == "held"
                if x != "held":
                    fails.add(x.replace("_", " "))
            cur_rate.append(round(c_ok / trials, 2))
            fix_rate.append(round(x_ok / trials, 2))
        name = KNOB_TEXT.get(knob, (knob,))[0]
        text = _describe_region(knob, vals, fix_rate, "the fix") + (f"; outside that it fails ({', '.join(sorted(fails))})"
                                                                     if fails and not all(x >= 0.9 for x in fix_rate) else "")
        out.append({"knob": knob, "name": name, "values": [round(v, 4) for v in vals], "tested_range": [lo, hi],
                    "current_rate": cur_rate, "fix_rate": fix_rate,
                    # kept for the web strips: an outcome per step from the rates
                    "current": ["held" if x >= 0.5 else "failed" for x in cur_rate],
                    "with_fix": ["held" if x >= 0.5 else "failed" for x in fix_rate],
                    "text": text, "current_text": _describe_region(knob, vals, cur_rate, "the current skill")})
    return out


CHANGE_TEXT = {"lift_time": "lifting slower ({} s)", "approach_time": "approaching slower ({} s)",
               "grip_strength": "grip strength {}", "aim": "aim '{}'"}


def fix_findings(fix_scores: list[dict], ft: dict) -> list[str]:
    """Plain findings from comparing the fixes:
    - one line per extra change that did not help (merged across fix variants, 0-vs-0 comparisons ignored)
    - a flag when something that normally helps made things worse (likely a simulator effect: check on the real robot)
    - a gentler fix that is nearly as good as the best one."""
    strip = lambda f: {k: v for k, v in f.items() if k not in ("rescued", "of")}
    groups = {}
    for f in fix_scores:
        for g in fix_scores:
            fk, gk = strip(f), strip(g)
            extra = {k: v for k, v in fk.items() if gk.get(k) != v}
            if f is g or not extra or any(fk.get(k) != v for k, v in gk.items()) or (f["rescued"] == 0 and g["rescued"] == 0):
                continue
            key = tuple(sorted(extra.items()))
            groups.setdefault(key, []).append((f["rescued"], g["rescued"]))
    out = []
    expected = ft.get("expected_helpful", {})
    for key, pairs in groups.items():
        change = ", ".join(CHANGE_TEXT.get(k, k + " {}").format(v) for k, v in key)
        worse = [p for p in pairs if p[0] < p[1]]
        same = [p for p in pairs if p[0] == p[1]]
        if worse and len(worse) == len(pairs):
            span = lambda xs: f"{min(xs)}" if min(xs) == max(xs) else f"{min(xs)}–{max(xs)}"
            after, before = [p[0] for p in worse], [p[1] for p in worse]
            line = (f"{change} made the fix worse every time it was added (rescued {span(after)} instead of {span(before)})"
                    if len(worse) > 1 else f"{change} made the fix worse (rescued {after[0]} instead of {before[0]})")
            hint = next((why for k, _ in key for kk, why in expected.items() if k == kk), None)
            if hint:
                line += (f". Unexpected: {hint}, so this may be a simulator effect (MuJoCo's soft contacts let objects "
                         f"creep slowly, and a longer motion gives them more time to slide). Check it on the real robot before trusting it")
            out.append(line)
        elif same and not worse:
            out.append(f"{change} made no difference ({same[0][0]} rescued either way)")
    # gentler alternative: an earlier (cheaper) fix nearly as good as the best
    if fix_scores:
        best = max(fix_scores, key=lambda s: s["rescued"])
        for f in fix_scores[:fix_scores.index(best)]:
            if best["rescued"] and f["rescued"] >= 0.85 * best["rescued"] and len(strip(f)) <= len(strip(best)):
                fx = ", ".join(CHANGE_TEXT.get(k, k + " {}").format(v) for k, v in strip(f).items())
                out.append(f"a gentler option is nearly as good: {fx} rescues {f['rescued']} vs {best['rescued']}; "
                           f"prefer it if the object is fragile")
                break
    return out


def _desc(w: dict, knobs) -> str:
    out = []
    for k in knobs:
        name, scale, unit = KNOB_TEXT.get(k, (k, 1, ""))
        out.append(f"{name.replace('forward/back offset', 'fwd offset').replace('sideways offset', 'side offset')} "
                   f"{w[k] * scale:.2g}{unit}")
    return " | ".join(out)


def _skill_desc(s: dict) -> str:
    return f"grip {s['grip_strength']}, lift {s['lift_time']} s, approach {s['approach_time']} s, aim {s['aim']}"


def run_pipeline(worlds: list[dict], robot="so101", failure_type="slip_drop", out_dir="runs/demo", n_videos=3,
                 progress=None, ranges: dict | None = None) -> dict:
    """ranges: the knob ranges the worlds were drawn from; used to re-test the chosen fix on FRESH, unseen variations."""
    say = progress or (lambda stage, msg, frac=None: print(f"[{stage}] {msg}"))
    out = pathlib.Path(out_dir)
    (out / "videos").mkdir(parents=True, exist_ok=True)
    (out / "pack").mkdir(parents=True, exist_ok=True)
    for old in (out / "videos").glob("*.mp4"):
        old.unlink()
    r = Robot(robot)
    ft = r.p["failure_types"][failure_type]
    knobs = list(ft["knobs"])
    field, fixes = ft["field_skill"], ft["fixes"]
    rows, t0 = [], time.time()

    # 1. field setup + cheapest fix that holds, per world
    for i, w in enumerate(worlds):
        res, _, _ = r.simulate(w, field)
        row = {**{k: res["world"][k] for k in knobs}, "world": res["world"], "baseline_outcome": res["outcome"],
               "baseline_held": res["held"], "fix": None, "fix_outcome": None,
               "outcome": "nominal" if res["held"] else "not_fixable"}
        if res["outcome"] == "unstable":
            row["outcome"] = "unstable"
        elif not res["held"]:
            last = None
            for fx in fixes:
                fr, _, _ = r.simulate(w, {**field, **fx})
                last = fr["outcome"]
                if fr["held"]:
                    row.update(fix=fx, fix_outcome="held", outcome="recovered")
                    break
            row["fix_outcome"] = row["fix_outcome"] or last
        rows.append(row)
        say("physics", f"variation {i + 1}/{len(worlds)}: current skill {res['outcome'].replace('_', ' ')}"
                       + (" → fix held" if row["outcome"] == "recovered" else ""), (i + 1) / len(worlds))

    # 2. one fix for the whole robot: the candidate that rescues the most failed worlds (cheapest first on ties)
    failed = [x for x in rows if x["outcome"] in ("recovered", "not_fixable")]
    score = [{**fx, "rescued": sum(r.simulate(x["world"], {**field, **fx})[0]["held"] for x in failed), "of": len(failed)}
             for fx in fixes]
    best = max(score, key=lambda s: s["rescued"]) if score and failed else None

    # 2b. honest score: the chosen fix was picked on these worlds, so re-test it on fresh ones it has never seen
    validation = None
    if ranges and best:
        from scenarios import sample
        fresh = [dict(w, object=worlds[0].get("object", "box")) for w in sample(ranges, len(worlds), seed=1)]
        fx = {k: v for k, v in best.items() if k not in ("rescued", "of")}
        f_ok = sum(r.simulate(w, field)[0]["held"] for w in fresh)
        x_ok = sum(r.simulate(w, field)[0]["held"] or r.simulate(w, {**field, **fx})[0]["held"] for w in fresh)
        validation = {"worlds": len(fresh), "current_skill": round(f_ok / len(fresh), 3),
                      "with_best_fix": round(x_ok / len(fresh), 3)}
        say("validate", f"on {len(fresh)} fresh, unseen variations: current skill {f_ok / len(fresh):.0%} → "
                        f"with the best fix {x_ok / len(fresh):.0%}")

    # 2c. where does the fix work, and where does it stop? (one knob at a time)
    boundaries = []
    if ranges and best:
        boundaries = boundary_sweep(r, ft, best, ranges, worlds[0].get("object", "box"))
        for b in boundaries:
            say("boundary", f"{b['name']}: {b['text']}")

    # 3. did the tests reproduce the failure?
    valid = [x for x in rows if x["outcome"] != "unstable"]
    n = len(valid)
    base_rate = sum(x["baseline_held"] for x in valid) / n if n else 0.0
    fix_rate = sum(x["outcome"] in ("nominal", "recovered") for x in valid) / n if n else 0.0
    modes = {}
    for x in valid:
        if not x["baseline_held"]:
            modes[x["baseline_outcome"]] = modes.get(x["baseline_outcome"], 0) + 1
    n_fail = sum(modes.values())
    same = sum(c for m, c in modes.items() if m in ft["matching_outcomes"]) / n_fail if n_fail else 0.0
    reproduced = n > 0 and base_rate <= 0.85 and same >= 0.5
    how = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in modes.items())
    if reproduced:
        say("check", f"the current skill fails in {1 - base_rate:.0%} of variations ({how}); {same:.0%} of those "
                     f"are the same kind of failure as the real robot: failure reproduced")
    else:
        say("check", f"warning: failure NOT properly reproduced (current skill works in {base_rate:.0%}; failures: {how or 'none'}; "
                     f"same kind as the real robot: {same:.0%})")

    # 4. before/after videos (spread over the recovered worlds) + one world nothing could fix
    say("render", "recording before/after videos")
    rec = [x for x in rows if x["outcome"] == "recovered"]
    pick = [rec[int(i)] for i in np.linspace(0, len(rec) - 1, min(n_videos, len(rec)))] if rec else []
    show = pick + [x for x in rows if x["outcome"] == "not_fixable"][:1]
    for j, x in enumerate(show):
        tag = f"w{rows.index(x):02d}"
        res, fr, _ = r.simulate(x["world"], field, render=True)
        x["video_before"] = save_video(fr, out / "videos" / f"{tag}_before.mp4",
                                       f"{_desc(res['world'], knobs)} | current skill", res["outcome"])
        if x["fix"]:
            res, fr, _ = r.simulate(x["world"], {**field, **x["fix"]}, render=True)
            x["video_after"] = save_video(fr, out / "videos" / f"{tag}_after.mp4",
                                          f"{_desc(res['world'], knobs)} | with the fix", res["outcome"])

    # 5. pack: only physics-verified runs (re-simulated and re-checked)
    pack = []
    for x in rows:
        if x["outcome"] not in ("nominal", "recovered"):
            continue
        skill = field if x["outcome"] == "nominal" else {**field, **x["fix"]}
        res, _, traj = r.simulate(x["world"], skill)
        if not res["held"]:
            continue                                              # never trust, always re-verify
        ep = f"ep_{len(pack):03d}"
        nu = r.m.nu
        np.savez(out / "pack" / f"{ep}.npz", fps=30, state=traj[:, :nu], action=traj[:, nu:2 * nu], object_pos=traj[:, 2 * nu:])
        pack.append({"episode": ep, "source": x["outcome"], "world": res["world"], "skill": res["skill"]})

    summary = {"robot": robot, "failure_type": failure_type, "knobs": knobs, "fix_label": ft["fix_label"],
               "scenarios": len(rows), "unstable_skipped": len(rows) - n,
               "success_rate_baseline": round(base_rate, 3), "success_rate_with_fix": round(fix_rate, 3),
               "baseline_failure_modes": modes,
               "recovered": sum(x["outcome"] == "recovered" for x in rows),
               "not_fixable": sum(x["outcome"] == "not_fixable" for x in rows),
               "failure_reproduced": reproduced, "same_failure_share": round(same, 3),
               "matching_outcomes": ft["matching_outcomes"], "recommended_fix": best, "fix_scores": score,
               "validation": validation, "boundaries": boundaries, "no_effect": fix_findings(score, ft),
               "pack_episodes": len(pack), "seconds": round(time.time() - t0, 1)}
    (out / "results.json").write_text(json.dumps(rows, indent=2))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    (out / "pack" / "metadata.json").write_text(json.dumps(pack, indent=2))
    say("done", f"current skill {base_rate:.0%} → with fix {fix_rate:.0%} · {len(pack)} physics-verified episodes")
    return summary


if __name__ == "__main__":
    ftype = sys.argv[1] if len(sys.argv) > 1 else "slip_drop"
    prof = load_profile("so101")
    s = run_pipeline(default_worlds(prof, ftype), failure_type=ftype, out_dir=str(HERE / "runs" / f"sweep_{ftype}"))
    print(json.dumps({k: v for k, v in s.items() if k != "fix_scores"}, indent=2))
