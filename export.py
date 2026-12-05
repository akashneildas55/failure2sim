"""Step 7: LeRobot v3 datasets (Parquet tables + MP4 video), the standard robot-learning format.
  export_pack(run_dir)        -> runs/<x>/experience_pack/  : every physics-verified episode, re-simulated with camera
  video_to_lerobot(mp4, dir)  -> a one-episode LeRobot folder from a plain video (what Qualia needs as input)

    python export.py runs/ep3710
    python export.py --video clip.mp4 out_dir
"""
import json, pathlib, shutil, sys
import numpy as np
import imageio.v3 as iio
from PIL import Image
from lerobot.datasets.lerobot_dataset import LeRobotDataset
from sim import Robot

HERE = pathlib.Path(__file__).parent
W, H = 320, 240


def _features(nu: int, names: list[str], h=H, w=W, state=True) -> dict:
    f = {"observation.images.front": {"dtype": "video", "shape": (h, w, 3), "names": ["height", "width", "channels"]}}
    if state:
        f["observation.state"] = {"dtype": "float32", "shape": (nu,), "names": names}
        f["action"] = {"dtype": "float32", "shape": (nu,), "names": names}
    return f


def export_pack(run_dir: str, task: str | None = None, progress=None) -> pathlib.Path:
    say = progress or (lambda stage, msg, frac=None: print(f"[{stage}] {msg}"))
    run = pathlib.Path(run_dir)
    log = json.loads((run / "run.json").read_text())
    # the task label names the object that was really simulated (box / cylinder / bowl), not a generic default
    task = task or f"pick up the {log.get('object', 'box')} and lift it"
    meta = json.loads((run / "pack" / "metadata.json").read_text())
    r = Robot(log["robot"], width=W, height=H)
    nu = r.m.nu
    names = [r.m.actuator(i).name for i in range(nu)]
    root = run / "experience_pack"
    shutil.rmtree(root, ignore_errors=True)
    ds = LeRobotDataset.create(repo_id=f"failure2sim/{run.name}", fps=30, features=_features(nu, names), root=root,
                               robot_type=log["robot"], use_videos=True, vcodec="h264")
    for i, ep in enumerate(meta):
        res, frames, traj = r.simulate(ep["world"], ep["skill"], render=True)
        assert res["held"], "only physics-verified episodes may enter the pack"
        for img, row in zip(frames, traj):
            ds.add_frame({"observation.images.front": img, "observation.state": row[:nu], "action": row[nu:2 * nu],
                          "task": task})
        ds.save_episode()
        say("export", f"episode {i + 1}/{len(meta)}", (i + 1) / len(meta))
    ds.finalize()
    manifest = {"made_by": "Failure2Sim", "robot": log["robot"], "failure_type": log.get("failure_type"),
                "diagnosis": log["diagnosis"], "test_designs": log["designs"],
                "summary": {k: v for k, v in log["summary"].items() if k != "fix_scores"},
                "episodes": meta, "honest_limits": "simulation only; sim friction/grip are not calibrated to a real robot"}
    (root / "failure2sim_manifest.json").write_text(json.dumps(manifest, indent=2))
    shutil.rmtree(root / "images", ignore_errors=True)       # LeRobot's temporary frame images, not part of the dataset
    shutil.make_archive(str(run / "experience_pack"), "zip", root)
    say("export", f"LeRobot pack: {len(meta)} episodes -> {root}")
    return root


def video_to_lerobot(video: str, out_dir: str, task: str, width=320) -> pathlib.Path:
    """Plain mp4 -> one-episode LeRobot v3 folder (video only: a plain clip has no joint data)."""
    frames = iio.imread(video, index=None)
    fps = int(round(float(iio.immeta(video).get("fps", 30) or 30)))
    h = int(frames.shape[1] * width / frames.shape[2]) // 2 * 2
    root = pathlib.Path(out_dir)
    shutil.rmtree(root, ignore_errors=True)
    ds = LeRobotDataset.create(repo_id=f"failure2sim/{root.name}", fps=fps, features=_features(0, [], h, width, state=False),
                               root=root, use_videos=True, vcodec="h264")
    for f in frames:
        ds.add_frame({"observation.images.front": np.asarray(Image.fromarray(f).resize((width, h))), "task": task})
    ds.save_episode()
    ds.finalize()
    return root


if __name__ == "__main__":
    if sys.argv[1] == "--video":
        print(video_to_lerobot(sys.argv[2], sys.argv[3], "pick up the object and lift it"))
    else:
        export_pack(sys.argv[1])
