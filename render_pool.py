"""Render many episodes in parallel (one MuJoCo renderer per worker process). Rendering is the slow part
(~50 ms per frame on one core), so this is what keeps videos and the LeRobot export fast."""
import os
from concurrent.futures import ProcessPoolExecutor

_robots = {}


def _render(args):
    robot, world, skill, w, h = args
    from sim import Robot
    key = (robot, w, h)
    if key not in _robots:
        _robots[key] = Robot(robot, width=w, height=h)
    res, frames, traj = _robots[key].simulate(world, skill, render=True)
    return res, frames, traj


def render_many(robot: str, jobs: list[tuple[dict, dict]], width=320, height=240, workers=None):
    """jobs = [(world, skill), ...] -> [(res, frames, traj), ...] in the same order."""
    if not jobs:
        return []
    workers = workers or max(1, min(len(jobs), (os.cpu_count() or 4) - 2, 10))
    if workers == 1:
        return [_render((robot, w, s, width, height)) for w, s in jobs]
    with ProcessPoolExecutor(workers) as ex:
        return list(ex.map(_render, [(robot, w, s, width, height) for w, s in jobs]))


if __name__ == "__main__":
    import time, json, pathlib
    meta = json.loads((pathlib.Path(__file__).parent / "runs/ep3710/pack/metadata.json").read_text())[:12]
    jobs = [(e["world"], e["skill"]) for e in meta]
    t = time.time()
    out = render_many("so101", jobs)
    print(f"{len(out)} episodes, {sum(len(f) for _, f, _ in out)} frames in {time.time() - t:.1f}s with {os.cpu_count()} cores")
