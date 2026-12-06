"""Smoke test: every object shape gives sensible outcomes (firm grip holds, weak grip on slippery drops, offset misses)."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
from sim import Robot

r = Robot("so101")
for obj in ("box", "cylinder", "bowl", "box"):
    a = r.simulate({"object": obj}, {"grip_strength": 1.0})[0]
    b = r.simulate({"object": obj, "friction": 0.15, "mass": 0.5}, {"grip_strength": 0.3})[0]
    c = r.simulate({"object": obj, "offset_y": 0.03}, {})[0]
    e = r.simulate({"object": obj, "offset_y": 0.03}, {"aim": "perceived"})[0]
    print(f"{obj:9} firm: {a['outcome']:8} weak+slippery: {b['outcome']:8} 3cm off blind: {c['outcome']:8} "
          f"re-aimed: {e['outcome']}")
