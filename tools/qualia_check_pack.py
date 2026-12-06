"""Qualia re-verifies one of OUR training packs (LeRobot v3 with joint data) at the end of a run:
its task check gives PASS/FAIL per episode, its heuristic checks look for data problems.
Saves runs/<id>/qualia_pack_check.json. Costs Qualia credits (~$15 per hour of video; a 19-episode pack ~ $0.50-0.80).

    python tools/qualia_check_pack.py so101-pickplace-recap-fail-1-ep0
"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
import qualia_live as q

ROOT = pathlib.Path(__file__).parents[1]
CHECK_TEXT = {"heuristic.frozen": "frozen commands (some joints never move: scripted motion)",
              "heuristic.idle": "idle time (the robot pauses for long stretches)",
              "heuristic.joint_limits": "joint limits", "heuristic.black_frames": "black frames",
              "heuristic.frame_rate": "frame-rate drops", "heuristic.non_finite": "broken values"}


def check_pack(rid: str, say=print) -> dict:
    run = ROOT / "runs" / rid
    pack = run / "experience_pack"
    if not (pack / "meta" / "info.json").exists():
        say("pack", "building the training pack first")
        from export import export_pack
        export_pack(str(run), progress=lambda s, m, f=None: say(s, m))
    info = json.loads((pack / "meta" / "info.json").read_text())
    log = json.loads((run / "run.json").read_text())
    task = f"pick up the {log.get('object', 'box')} and lift it"
    name = f"f2s-pack-{rid}"[:60].lower().replace("_", "-")
    say("qualia", f"Qualia checks {info['total_episodes']} episodes against '{task}'")
    verdicts = q.evaluate_folder(str(pack), name, task, say=say)
    ds = verdicts[0]["dataset_id"] if verdicts else None
    checks = {}
    if ds:
        for f in q._qj("dataset", "checks", "findings", ds, "-n", "1000").get("checkFindings", []):
            c = f.get("name", "").split("/checks/")[-1].split("/")[0] or "?"
            g = checks.setdefault(c, {"PASS": 0, "FAIL": 0, "other": 0, "example": ""})
            v = f.get("verdict")
            g[v if v in ("PASS", "FAIL") else "other"] += 1
            if v == "FAIL" and not g["example"]:
                g["example"] = (f.get("summary") or "")[:200]
    warnings = [{"check": c, "text": CHECK_TEXT.get(c, c), "episodes": g["FAIL"], "example": g["example"]}
                for c, g in checks.items() if c != "graph.evaluate" and g["FAIL"]]
    res = {"dataset": name, "dataset_id": ds, "task": task, "episodes": len(verdicts),
           "pass": sum(e["verdict"] == "PASS" for e in verdicts), "fail": sum(e["verdict"] == "FAIL" for e in verdicts),
           "warnings": warnings, "per_episode": verdicts, "checks": checks}
    (run / "qualia_pack_check.json").write_text(json.dumps(res, indent=2))
    say("qualia", f"Qualia: {res['pass']}/{res['episodes']} PASS" + (f" · warnings: {', '.join(w['text'].split(' (')[0] for w in warnings)}" if warnings else ""))
    return res


if __name__ == "__main__":
    r = check_pack(sys.argv[1], say=lambda s, m, f=None: print(f"[{s}] {m}"))
    print(json.dumps({k: v for k, v in r.items() if k != "per_episode"}, indent=2))
