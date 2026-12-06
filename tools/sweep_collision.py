"""Calibration helper: which approach speeds / offsets make the SO-101 bump the box?"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
from sim import Robot

r = Robot("so101")
res, _, _ = r.simulate({"friction": 0.12, "mass": 0.6}, {"grip_strength": 0.3})
print("slippery weak grip ->", res["outcome"], "grasped", res["grasped"], "max_z", res["max_z"])
print("approach_time x offset_y -> outcome(pushed cm)")
for mass in (0.05, 0.1):
    for at in (0.08, 0.12, 0.18, 0.3):
        row = []
        for oy in (0.0, 0.01, 0.02, 0.025, 0.03):
            res, _, _ = r.simulate({"offset_y": oy, "mass": mass}, {"approach_time": at})
            row.append(f"{oy * 100:.1f}cm:{res['outcome'][:7]}({res['pushed_cm']:.1f})")
        print(f" m={mass} t={at}: " + "  ".join(row))
