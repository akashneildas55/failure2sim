"""Physics only: load a robot from its profile, run one approach-grasp-lift episode, render videos.
Knows nothing about LLMs or the web page. Everything robot-specific comes from robots/<name>.json.

world = {friction, mass, offset_x, offset_y}                 how the scene differs from nominal
skill = {grip_strength, lift_time, approach_time, aim}       how the robot acts; aim = "blind" | "perceived"
outcome: held | dropped (grasped, then slipped out) | missed (jaws never closed on it) |
         bumped (pushed it away while approaching) | knocked_over | unstable

    python sim.py      -> quick check of every outcome on the SO-101
"""
import json, os, pathlib, sys
import numpy as np

if sys.platform.startswith("linux"):
    os.environ.setdefault("MUJOCO_GL", "egl")
import mujoco

HERE = pathlib.Path(__file__).parent
FPS = 30


def load_profile(name: str) -> dict:
    p = HERE / "robots" / f"{name}.json"
    if not p.exists():
        raise FileNotFoundError(f"no robot profile '{name}' (looked for {p})")
    return json.loads(p.read_text(encoding="utf-8-sig"))


def list_robots() -> list[str]:
    return sorted(p.stem for p in (HERE / "robots").glob("*.json"))


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return 10 * s ** 3 - 15 * s ** 4 + 6 * s ** 5          # min-jerk 0 -> 1


class Robot:
    """One loaded MuJoCo model + its profile. Physics knobs are reset before every episode."""

    SCENE_ATTRS = ("m", "d", "key", "obj_body", "obj_geom", "grip_act", "lift_act", "pan_act", "jaw_bodies", "jaw_geoms",
                   "obj_q", "mass0", "inertia0", "fric0", "gain0", "bias0", "frange0", "pan_pivot", "pan_sign", "obj_xy0",
                   "_renderer")

    def __init__(self, profile: dict | str, width=640, height=480):
        self.p = load_profile(profile) if isinstance(profile, str) else profile
        self.W, self.H = width, height
        self._scenes, self.current = {}, None
        self._use(self.p["nominal_world"].get("object", "box"))

    def scene_file(self, obj: str) -> pathlib.Path:
        """The MuJoCo scene with this object shape (generated once from the base scene)."""
        base = HERE / self.p["model"]
        spec = self.p.get("objects", {}).get(obj)
        if spec is None:
            raise ValueError(f"unknown object '{obj}' (profile has: {list(self.p.get('objects', {}))})")
        if not spec.get("geom") and not spec.get("rgba"):
            return base
        xml = base.read_text()
        if spec.get("geom"):
            xml = xml.replace(self.p["object_geom_line"], spec["geom"])
        if spec.get("rgba"):
            xml = xml.replace(self.p["object_rgba_line"], self.p["object_rgba_line"].replace('"0 1 0 1"', f'"{spec["rgba"]}"'))
        out = base.with_name(f"_generated_{obj}.xml")          # never the base file's own name
        if not out.exists() or out.read_text() != xml:
            out.write_text(xml)
        return out

    def _use(self, obj: str):
        """Switch to the scene for this object shape (loaded once, then kept)."""
        if obj == self.current:
            return
        if self.current is not None:
            self._scenes[self.current] = {a: getattr(self, a) for a in self.SCENE_ATTRS}
        if obj in self._scenes:
            for a, v in self._scenes[obj].items():
                setattr(self, a, v)
        else:
            self._load(obj)
        self.current = obj

    def _load(self, obj: str):
        m = self.m = mujoco.MjModel.from_xml_path(str(self.scene_file(obj)))
        self.d = mujoco.MjData(m)
        width, height = self.W, self.H
        m.vis.global_.offwidth, m.vis.global_.offheight = max(width, m.vis.global_.offwidth), max(height, m.vis.global_.offheight)
        nid = lambda kind, n: mujoco.mj_name2id(m, kind, n)
        p = self.p
        self.key = nid(mujoco.mjtObj.mjOBJ_KEY, p["start_keyframe"])
        self.obj_body = nid(mujoco.mjtObj.mjOBJ_BODY, p["object_body"])
        self.obj_geom = nid(mujoco.mjtObj.mjOBJ_GEOM, p["object_geom"])
        self.grip_act = nid(mujoco.mjtObj.mjOBJ_ACTUATOR, p["gripper_actuator"])
        self.lift_act = nid(mujoco.mjtObj.mjOBJ_ACTUATOR, p["lift_actuator"])
        self.pan_act = nid(mujoco.mjtObj.mjOBJ_ACTUATOR, p["pan_actuator"])
        found = {"start_keyframe": self.key, "object_body": self.obj_body, "object_geom": self.obj_geom,
                 "gripper_actuator": self.grip_act, "lift_actuator": self.lift_act, "pan_actuator": self.pan_act}
        missing = [k for k, v in found.items() if v < 0]
        if missing:
            raise ValueError(f"profile names not found in the model: {missing}")
        self.jaw_bodies = [nid(mujoco.mjtObj.mjOBJ_BODY, b) for b in p["gripper_bodies"]]
        self.jaw_geoms = [g for g in range(m.ngeom) if m.geom_bodyid[g] in self.jaw_bodies]
        self.obj_q = m.jnt_qposadr[m.body_jntadr[self.obj_body]]
        self.mass0 = float(m.body_mass[self.obj_body])
        self.inertia0 = m.body_inertia[self.obj_body].copy()
        self.fric0 = m.geom_friction[:, 0].copy()
        self.gain0 = m.actuator_gainprm[self.grip_act].copy()
        self.bias0 = m.actuator_biasprm[self.grip_act].copy()
        self.frange0 = m.actuator_forcerange[self.grip_act].copy()
        # where the base turns, and which way: measured from the model, not hard-coded
        mujoco.mj_resetDataKeyframe(m, self.d, self.key)
        mujoco.mj_forward(m, self.d)
        pan_j = m.actuator_trnid[self.pan_act, 0]
        self.pan_pivot = self.d.xanchor[pan_j][:2].copy()
        self.pan_sign = float(np.sign(self.d.xaxis[pan_j][2]) or 1.0)
        self.obj_xy0 = m.key_qpos[self.key][self.obj_q:self.obj_q + 2].copy()
        self._renderer = None

    # ---------- helpers ----------
    def nominal_world(self) -> dict:
        return dict(self.p["nominal_world"])

    def aim_angle(self, x, y) -> float:
        """Base turn that points the gripper at an object at (x, y) instead of the nominal spot."""
        px, py = self.pan_pivot
        x0, y0 = self.obj_xy0
        return self.pan_sign * float(np.arctan2(y - py, x - px) - np.arctan2(y0 - py, x0 - px))

    def _apply_world(self, w: dict, grip_strength: float):
        m = self.m
        m.geom_friction[:, 0] = self.fric0
        for g in [self.obj_geom, *self.jaw_geoms]:
            m.geom_friction[g, 0] = w["friction"]
        m.body_mass[self.obj_body] = w["mass"]
        m.body_inertia[self.obj_body] = self.inertia0 * (w["mass"] / self.mass0)
        m.actuator_gainprm[self.grip_act] = self.gain0
        m.actuator_biasprm[self.grip_act] = self.bias0
        m.actuator_gainprm[self.grip_act, 0] = self.gain0[0] * grip_strength
        m.actuator_biasprm[self.grip_act, 1] = self.bias0[1] * grip_strength
        m.actuator_forcerange[self.grip_act] = self.frange0 * grip_strength
        mujoco.mj_setConst(m, self.d)

    def _touching(self) -> set:
        d, out = self.d, set()
        for i in range(d.ncon):
            g1, g2 = d.contact[i].geom1, d.contact[i].geom2
            if self.obj_geom in (g1, g2):
                other = g2 if g1 == self.obj_geom else g1
                if other in self.jaw_geoms:
                    out.add(int(self.m.geom_bodyid[other]))
        return out

    # ---------- one episode ----------
    def simulate(self, world: dict, skill: dict, render=False):
        m, d, p = self.m, self.d, self.p
        w = {**self.nominal_world(), **world}
        for k, (lo, hi) in p["bounds"].items():
            if k in w:
                w[k] = float(np.clip(w[k], lo, hi))
        k = {**p["default_skill"], **skill}
        self._use(w.get("object", "box"))
        m, d = self.m, self.d
        self._apply_world(w, k["grip_strength"])
        mujoco.mj_resetDataKeyframe(m, d, self.key)

        pick = m.key_ctrl[self.key].copy()
        ox, oy = self.obj_xy0[0] + w["offset_x"], self.obj_xy0[1] + w["offset_y"]
        pan = 0.0
        if k["aim"] == "perceived":
            # the camera does not see the object perfectly: Gaussian error (profile: perception_noise_m), fixed per world
            seed = int(abs(round(ox, 5) * 1e5 + round(oy, 5) * 7e5 + round(w["mass"], 4) * 13e3 + round(w["friction"], 4) * 31e3))
            ex, ey = np.random.default_rng(seed).normal(0.0, p.get("perception_noise_m", 0.0), 2)
            pan = self.aim_angle(ox + ex, oy + ey)
        start = pick.copy()
        start[self.pan_act] = pick[self.pan_act] + pan
        start[self.lift_act] = pick[self.lift_act] + p["lift_delta"]            # start raised, gripper open
        n_arm = m.nu
        d.qpos[:n_arm] = start
        d.qpos[self.obj_q:self.obj_q + 2] = ox, oy
        upright = p.get("objects", {}).get(w.get("object", "box"), {}).get("upright_z")
        if upright is not None:                                                  # mugs, bowls: standing on the table
            d.qpos[self.obj_q + 2] = upright
            d.qpos[self.obj_q + 3:self.obj_q + 7] = [1.0, 0.0, 0.0, 0.0]
        d.ctrl[:] = start
        mujoco.mj_forward(m, d)
        R0 = d.xmat[self.obj_body].reshape(3, 3).copy()
        xy0 = d.xpos[self.obj_body][:2].copy()

        t_app, t_close = k["approach_time"], k["approach_time"] + p["close_time"]
        t_end = t_close + k["lift_time"] + p["hold_time"]
        t0, frames, traj = d.time, [], []
        pushed, grasped, max_z = 0.0, False, float(d.xpos[self.obj_body][2])
        if render and self._renderer is None:
            self._renderer = mujoco.Renderer(m, height=self.H, width=self.W)
            cam = self._cam = mujoco.MjvCamera()
            c = p["camera"]
            cam.lookat[:], cam.distance, cam.azimuth, cam.elevation = c["lookat"], c["distance"], c["azimuth"], c["elevation"]
        while d.time - t0 < t_end:
            t = d.time - t0
            c = start.copy()
            if t < t_app:                                                         # 1. approach (descend)
                c[self.lift_act] = start[self.lift_act] + (pick[self.lift_act] - start[self.lift_act]) * _smooth(t / t_app)
            else:
                c[self.grip_act] = p["grip_close_ctrl"]                           # 2. close
                c[self.lift_act] = pick[self.lift_act]
                if t > t_close:                                                   # 3. lift + hold
                    c[self.lift_act] = pick[self.lift_act] + p["lift_delta"] * _smooth((t - t_close) / k["lift_time"])
            d.ctrl[:] = c
            mujoco.mj_step(m, d)
            if t < t_close:
                pushed = max(pushed, float(np.linalg.norm(d.xpos[self.obj_body][:2] - xy0)))
            if not grasped and t >= t_app + 0.1:
                grasped = len(self._touching()) >= 2                              # both jaws on the object
            max_z = max(max_z, float(d.xpos[self.obj_body][2]))
            if len(traj) < (d.time - t0) * FPS:
                traj.append(np.concatenate([d.qpos[:n_arm], d.ctrl[:n_arm], d.xpos[self.obj_body]]).astype(np.float32))
                if render:
                    self._renderer.update_scene(d, camera=self._cam)
                    frames.append(self._renderer.render().copy())

        unstable = (d.warning[mujoco.mjtWarning.mjWARN_BADQVEL].number + d.warning[mujoco.mjtWarning.mjWARN_BADQACC].number) > 0
        z = float(d.xpos[self.obj_body][2])
        tilt = float(R0[:, 2] @ d.xmat[self.obj_body].reshape(3, 3)[:, 2])        # 1 = same orientation as at start
        held = z > p["hold_height"] and not unstable
        if unstable:
            outcome = "unstable"
        elif held:
            outcome = "held"
        elif grasped:
            outcome = "dropped"            # the jaws had it and lost it (a mug may end up tipped over: still a drop)
        elif tilt < 0.5:
            outcome = "knocked_over"       # never held, pushed over on the way in
        elif pushed > p["bump_distance"]:
            outcome = "bumped"
        else:
            outcome = "missed"
        res = {"held": held, "outcome": outcome, "final_z": round(z, 4), "max_z": round(max_z, 4), "grasped": grasped,
               "pushed_cm": round(pushed * 100, 2), "world": w, "skill": k}
        return res, frames, np.array(traj)


# ---------- video with a banner and an outcome badge ----------
BADGE = {"held": ("HELD", (46, 160, 90)), "dropped": ("DROPPED", (205, 70, 60)), "missed": ("MISSED", (205, 70, 60)),
         "bumped": ("BUMPED", (205, 70, 60)), "knocked_over": ("KNOCKED OVER", (205, 70, 60)),
         "unstable": ("UNSTABLE", (120, 120, 120))}


def _fonts():
    from PIL import ImageFont
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, 20), ImageFont.truetype(name, 40)
        except Exception:
            continue
    f = ImageFont.load_default()
    return f, f


def save_video(frames, path, label: str, outcome: str):
    import imageio
    from PIL import Image, ImageDraw
    font, big = _fonts()
    txt, col = BADGE.get(outcome, (outcome.upper(), (205, 70, 60)))
    n, out = len(frames), []
    for i, fr in enumerate(frames + [frames[-1]] * FPS):       # hold the last frame 1 s
        img = Image.fromarray(fr)
        dr = ImageDraw.Draw(img)
        dr.rectangle([0, 0, img.width, 40], fill=(14, 17, 24))
        dr.text((14, 9), label, fill=(235, 235, 235), font=font)
        dr.text((img.width - 70, 9), f"{min(i, n) / FPS:.1f}s", fill=(150, 160, 175), font=font)
        if i > 0.8 * n:
            dr.rounded_rectangle([14, img.height - 70, 14 + 26 * len(txt) + 30, img.height - 16], radius=10, fill=col)
            dr.text((28, img.height - 68), txt, fill=(255, 255, 255), font=big)
        out.append(np.asarray(img))
    imageio.mimsave(str(path), out, fps=FPS, quality=8, macro_block_size=8)
    return str(path)


if __name__ == "__main__":
    import time
    r = Robot("so101")
    tests = [("nominal, firm grip", {}, {"grip_strength": 1.0}),
             ("slippery + heavy, weak grip", {"friction": 0.12, "mass": 0.6}, {"grip_strength": 0.3}),
             ("slippery + heavy, firm grip", {"friction": 0.12, "mass": 0.6}, {"grip_strength": 1.0}),
             ("box 3 cm to the side, blind", {"offset_y": 0.03}, {}),
             ("box 3 cm to the side, aimed", {"offset_y": 0.03}, {"aim": "perceived"}),
             ("box -4 cm to the side, aimed", {"offset_y": -0.04}, {"aim": "perceived"}),
             ("box 1.5 cm aside, fast approach", {"offset_y": 0.015}, {"approach_time": 0.3}),
             ("box 1.5 cm aside, slow approach", {"offset_y": 0.015}, {"approach_time": 1.2})]
    for name, w, k in tests:
        t = time.time()
        res, _, _ = r.simulate(w, k)
        print(f"{name:34} -> {res['outcome']:12} z={res['final_z']:.3f} grasped={res['grasped']!s:5} "
              f"pushed={res['pushed_cm']:.1f}cm  ({time.time() - t:.2f}s)")
