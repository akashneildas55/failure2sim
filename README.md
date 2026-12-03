# Failure2Sim (F2S)

**Turn one real robot failure into tested knowledge: which fix works, and under which conditions.**

Built at Hack #7 "The Intelligence Layer" (Copenhagen). Core principle: **the LLM proposes, physics decides.**

## The problem
Tools like Qualia can tell you *that* a robot failed and *what* went wrong. They don't tell you
*what to do about it*, or whether a proposed fix actually holds. Retesting on a real robot is slow and expensive.

## What F2S does
Give it a failed robot recording (your own video, a clip from the demo set, or a LeRobot episode from Hugging Face).
It then:

1. **Diagnoses** the failure with Qualia (or a vision LLM as fallback) and cross-checks the cause.
2. **Rebuilds the scene** in a MuJoCo physics simulation of an SO-101 arm, with the right object (box, cylinder, bowl).
3. **Measures the limits** of the physics: friction, mass, grip range.
4. Has an **LLM design ~24 test variations**. Physics **rejects** any that are unrealistic, too easy, too hard or off-target.
5. Runs the **current skill vs. candidate fixes** on every variation and picks the cheapest fix that works.
6. **Re-tests** the best fix on fresh variations, then sweeps conditions to show **where the fix works and where it breaks**.
7. Produces a **report**, before/after **videos**, and a **LeRobot training pack** (checked again by Qualia).

```
real failure -> Qualia verdict + LLM cause -> MuJoCo scene -> LLM designs tests (physics filters)
-> 24 variations: skill vs fixes -> fresh re-test -> "where it works" sweep -> report + videos + training pack
```

Example result on a real SO-101 recording: Qualia flags the failure (98%), F2S finds a *missed grasp*, and the fix
"aim at where the camera sees the object" lifts success from about 25% to 58-75% on fresh variations.

## Run it
```bash
pip install -r requirements.txt
cp .env.example .env          # add your LLM key (and optionally a Qualia key)
python api.py                 # web console at http://127.0.0.1:8000
```
Command line, one full run:
```bash
python main.py --hf jackvial/so101_pickplace_recap_fail_1:0
python main.py --video path/to/failure.mp4
```
Options: `--n` number of variations, `--type` override the failure type, `--live-qualia` run a fresh Qualia check
(slow and billed), `--no-export` skip the training pack.

## Project map
| Path | What |
|---|---|
| `web/`, `api.py` | Web console and its server (Starlette + Uvicorn): key check, upload, live progress, results |
| `main.py`, `pipeline.py` | The full run and the pipeline: skill vs fixes, re-test, sweep, videos |
| `diagnose.py`, `qualia_live.py` | Qualia and vision-LLM diagnosis |
| `scenarios.py`, `sim.py` | Object choice, physics limits, LLM test design, MuJoCo SO-101 simulation |
| `export.py` | LeRobot v3 training pack export |
| `robots/so101.json` | Robot profile: failure types, fixes, objects |
| `assets/` | SO-101 model, demo failure clips, cached Qualia results |
| `deploy/` | Scripts for hosting on a cloud VM |
| `LOOP_DETAILED.md` | Every step of the loop, its guardrails and flexibility |

## Keys and safety
Keys live only in `.env` or the browser tab and are never logged or packaged. When hosted, the server's saved keys
sit behind an access code. Everyone else brings their own key.

## Tech
Python, MuJoCo, LeRobot, Starlette/Uvicorn, vanilla JS front end, Qualia, any OpenAI-compatible LLM.

## Credits
SO-101 robot model from the SO-ARM100 description (MuJoCo) (see `assets/so101/LICENSE`).
DROID failure clips from the DROID dataset.
