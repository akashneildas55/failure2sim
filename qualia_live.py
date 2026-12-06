"""Live Qualia via its CLI (adapted from Filip's qualia.py): mp4 -> LeRobot folder -> upload -> link to a Task ->
`check run` -> verdict + moment. Every result is cached in assets/qualia_cache/, so a clip is only paid for once.
Cost: ~$15 per hour of video (a 15 s clip ~ $0.06). Time: ~4 min per new clip."""
import json, os, pathlib, shutil, subprocess
import llm  # noqa: F401  (loads .env -> QUALIA_API_KEY)

HERE = pathlib.Path(__file__).parent
CACHE = HERE / "assets" / "qualia_cache"
EXE = shutil.which("qualia") or str(pathlib.Path.home() / ".local" / "bin" / ("qualia.exe" if os.name == "nt" else "qualia"))


def available() -> bool:
    return pathlib.Path(EXE).exists() and bool(os.environ.get("QUALIA_API_KEY"))


def _q(*args, timeout=900) -> str:
    env = {**os.environ, "QUALIA_BASE_URL": os.environ.get("QUALIA_BASE_URL", "https://api.qualia.dev")}
    r = subprocess.run([EXE, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env={**env, "PYTHONIOENCODING": "utf-8"})
    if r.returncode != 0:
        raise RuntimeError(f"qualia {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


def _qj(*args, timeout=900):
    return json.loads(_q(*args, "--json", timeout=timeout))


def _id(name: str) -> str:
    return name.rstrip("/").split("/")[-1]


def cache_name(video: str) -> str:
    return "f2s-" + pathlib.Path(video).stem.lower().replace("_", "-")[:50]


def cached(video: str) -> dict | None:
    p = CACHE / f"{cache_name(video)}.json"
    return json.loads(p.read_text(encoding="utf-8-sig")) if p.exists() else None


def ensure_task(name: str, description: str) -> str:
    for t in _qj("task", "list", "-n", "500")["tasks"]:
        if t["displayName"] == name:
            return t["name"]
    return _qj("task", "create", "--name", name, "-d", description)["name"]


def evaluate(video: str, task: str, say=print) -> dict:
    """Judge one failure video with Qualia. Returns {verdict, confidence, summary, time_seconds, ...} (cached).
    Note: Qualia rejects video-only folders ("no action/state training channels"), so this needs real joint data."""
    hit = cached(video)
    if hit:
        return hit
    from export import video_to_lerobot
    name = cache_name(video)
    say("qualia", "converting the video to a LeRobot folder")
    folder = video_to_lerobot(video, str(HERE / "runs" / "qualia_upload" / name), task)
    res = evaluate_folder(str(folder), name, task, say)[0]
    (CACHE / f"{name}.json").write_text(json.dumps(res, indent=2))
    return res


def evaluate_folder(folder: str, name: str, task: str, say=print) -> list[dict]:
    """Upload a LeRobot v3 folder (with joint data) and judge every episode. Cached per dataset name."""
    p = CACHE / f"{name}.episodes.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8-sig"))
    say("qualia", "uploading to Qualia")
    receipt = _qj("dataset", "upload", str(folder), name, "--source-format", "lerobot_v3", "--standalone")
    ds = receipt["dataset_id"]
    say("qualia", f"uploaded ({receipt.get('ingest_verdict')}); Qualia is preparing the data (~2-4 min)")
    _q("dataset", "preparation", ds, "--wait", "--timeout", "900")
    task_name = task.capitalize()                       # the real task text, also as the description (no invented goals)
    if len(task_name) > 32:                             # Qualia: "Task names can be at most 32 characters"
        task_name = task_name[:29].rstrip() + "..."
    t = ensure_task(task_name, f"{task.capitalize()}.")
    eps = _qj("dataset", "episodes", ds, "-n", "50")["episodes"]
    for e in eps:                       # link to OUR task, otherwise Qualia invents its own for small datasets
        _q("dataset", "link-episode", _id(e["name"]), "-d", ds, "-t", t)
    est = _qj("check", "estimate", ds)
    credits = est.get("estimate", est)["credits"]
    say("qualia", f"checking against task '{task_name}' (~{credits} credits)")
    _q("check", "run", ds, "--max-cost", str(int(credits) + 2), "--wait")
    found = _qj("dataset", "checks", "findings", ds, "--check", "graph.evaluate", "-n", "100")["checkFindings"]
    moments = {(_id(i["episode"]), i.get("text")): i.get("timeSeconds")
               for i in _qj("check", "findings", ds, "-n", "100").get("issues", [])}
    results = []
    for e in sorted(eps, key=lambda e: e["index"]):
        mine = [f for f in found if _id(f["episode"]) == _id(e["name"]) and _id(f["taskRevision"]).startswith(_id(t))]
        mine = mine or [f for f in found if _id(f["episode"]) == _id(e["name"])]
        if not mine:
            continue
        f = max(mine, key=lambda f: f["createTime"])
        results.append({"episode_index": e["index"], "verdict": f["verdict"], "confidence": f["confidence"],
                        "summary": f["summary"].removeprefix("task review: "),
                        "time_seconds": moments.get((_id(f["episode"]), f["summary"])), "dataset_id": ds,
                        "task": task_name, "credits": credits})
    if not results:
        raise RuntimeError("Qualia returned no verdict")
    CACHE.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(results, indent=2))
    return results
