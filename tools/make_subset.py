"""Copy a few episodes of a Hugging Face LeRobot v3 dataset into a new small LeRobot dataset (real joint data + video),
so Qualia only checks (and bills) the episodes we care about.

    python tools/make_subset.py anuma/fail2_so101_tray_blue 3,22 runs/qualia_upload/so101-tray-ep3-ep22
"""
import json, pathlib, shutil, sys
import numpy as np
from huggingface_hub import snapshot_download
from lerobot.datasets.lerobot_dataset import LeRobotDataset

ROOT = pathlib.Path(__file__).parents[1]


def make_subset(repo_id: str, episodes: list[int], out_dir: str, mp4: str | None = None) -> pathlib.Path:
    """Also writes the first camera of the first episode to `mp4` (for the vision LLM and the web page)."""
    src_dir = ROOT / "runs" / "hf" / repo_id.replace("/", "__")
    snapshot_download(repo_id, repo_type="dataset", local_dir=src_dir,
                      allow_patterns=["meta/*", "meta/**", "data/**", "videos/**"])
    src = LeRobotDataset(repo_id, root=src_dir)
    auto = {"timestamp", "frame_index", "episode_index", "index", "task_index"}
    feats = {k: v for k, v in src.meta.features.items() if k not in auto}
    for k, v in feats.items():
        if v["dtype"] == "video":
            feats[k] = {kk: vv for kk, vv in v.items() if kk != "info"}
    out = pathlib.Path(out_dir)
    shutil.rmtree(out, ignore_errors=True)
    dst = LeRobotDataset.create(repo_id=f"failure2sim/{out.name}", fps=src.fps, features=feats, root=out,
                                robot_type=src.meta.robot_type, use_videos=True, vcodec="h264")
    ep_index = src.meta.episodes
    cam = next(k for k, v in feats.items() if v["dtype"] == "video")
    clip = []
    for n, ep in enumerate(episodes):
        start, end = int(ep_index[ep]["dataset_from_index"]), int(ep_index[ep]["dataset_to_index"])
        for i in range(start, end):
            item = src[i]
            frame = {"task": item["task"]}
            for k, v in feats.items():
                x = item[k].numpy()
                if v["dtype"] == "video":
                    x = (np.clip(x, 0, 1) * 255).astype(np.uint8).transpose(1, 2, 0)    # CHW float -> HWC uint8
                frame[k] = x.astype(v["dtype"]) if v["dtype"] != "video" else x
            if n == 0:
                clip.append(frame[cam])
            dst.add_frame(frame)
        dst.save_episode()
        print(f"copied episode {ep} ({end - start} frames, task: {item['task']!r})")
    dst.finalize()
    (out / "source.json").write_text(json.dumps({"repo_id": repo_id, "episodes": episodes, "task": item["task"],
                                                 "camera": cam, "fps": src.fps}, indent=2))
    if mp4:
        import imageio
        imageio.mimsave(mp4, clip, fps=src.fps, quality=8, macro_block_size=8)
    return out


if __name__ == "__main__":
    print(make_subset(sys.argv[1], [int(x) for x in sys.argv[2].split(",")], sys.argv[3]))
