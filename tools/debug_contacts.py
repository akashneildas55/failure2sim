"""Debug helper: which gripper parts touch the box over time (weak vs firm grip on a slippery heavy box)."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
import mujoco
from sim import Robot

r = Robot("so101")
m = r.m
orig, log = mujoco.mj_step, []


def spy(m_, d_):
    orig(m_, d_)
    touch = set()
    for i in range(d_.ncon):
        g1, g2 = d_.contact[i].geom1, d_.contact[i].geom2
        if r.obj_geom in (g1, g2):
            o = g2 if g1 == r.obj_geom else g1
            touch.add(f"{m.body(m.geom_bodyid[o]).name}/{m.geom(o).name or o}")
    log.append((d_.time, sorted(touch), float(d_.qpos[5]), float(d_.xpos[r.obj_body][2])))


mujoco.mj_step = spy
for name, k in (("weak", {"grip_strength": 0.3}), ("firm", {"grip_strength": 1.0})):
    log.clear()
    res, _, _ = r.simulate({"friction": 0.12, "mass": 0.6}, k)
    t0 = log[0][0]
    print(name, res["outcome"], "grasped", res["grasped"])
    for t, c, gq, z in log[::40][:22]:
        print(f"  t={t - t0:4.2f} jaw_q={gq:+.3f} box_z={z:.3f} touching={c}")
