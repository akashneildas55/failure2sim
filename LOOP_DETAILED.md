# F2S (Failure2Sim): the full loop, guardrails, checks and flexibility

**Core idea:** Qualia sees *what* failed. F2S works out *what to do about it* and proves it in physics.
**Principle:** the LLM proposes, physics decides.

```
INPUT ─► 1 GATE ─► 2 SOURCE ─► 3 QUALIA ─► 4 DIAGNOSE ─► 5 SUPPORTED? ─► 6 OBJECT ─► 7 MEASURE
      ─► 8 DESIGN (LLM ⇄ physics) ─► 9 TEST 24 WORLDS ─► 10 VERIFY ─► 11 VIDEOS ─► 12 REPORT
      ─► 13 TRAINING PACK ─► 14 QUALIA RE-VERIFY ─► OUTPUT
```

---

## 1. Gate (the key vault)
- **What:** you enter an API key, optionally a Qualia key (or the access code on the cloud).
- **Checks:** every key gets a **real test call** (one LLM call; a free Qualia "list tasks"). The gate shows exactly which
  key failed and why (rejected, wrong scope, unknown format) and only opens on success.
- **Guardrails:** keys live only in `.env` or the browser tab; never printed, logged or packaged. On the cloud, the
  server's saved keys need the **access code**; everyone else must bring their own key.
- **Flexibility:** any LLM provider, auto-detected from the key (NVIDIA tested; OpenAI, Claude, Gemini, OpenRouter
  supported). Qualia is optional.

## 2. Source: what failed
- **What:** a demo clip (DROID), **your own uploaded video + a task line**, or a **real LeRobot recording from
  Hugging Face** (`owner/dataset:episode`).
- **Guardrails:** uploads are mp4 only, max 200 MB, and need the access code or your own key on the cloud. Recordings
  that were copied before are reused.
- **Flexibility:** any LeRobot v3 dataset with joint data.

## 3. Qualia: did it fail?
- **What:** Qualia judges the recording: FAIL/PASS, confidence, a sentence, sometimes a moment in time.
- **Checks:** results are **cached** (each recording is paid for once); live checks are optional.
- **Guardrails:** plain videos are never sent (Qualia needs joint data). If Qualia fails, the run continues with the
  vision LLM and says so.
- **Flexibility:** live, cached, or none.

## 4. Diagnose: why did it fail?
- **What:** a vision LLM looks at frames around the failure and names the **physical cause** and the **failure type**
  (slip/drop, missed grasp, collision, other, none).
- **Checks:**
  - **Gripper data beats words:** with joint data, the gripper's behaviour settles "slip vs miss".
  - **Qualia cross-check:** flags when Qualia's sentence points to a different type (shown, never silently overridden).
  - Invalid JSON from the LLM: asked once more, with the error.
- **Flexibility:** works with Qualia, without Qualia, or from a hand-written report.

## 5. Supported? (the honest stops)
- **Guardrails:**
  - **"No failure found"** when Qualia says PASS: nothing is simulated.
  - **"Unsupported"** for failure types the robot profile cannot simulate, with the reason.
  - Nothing is ever faked.
- **Flexibility:** supported types come from the **robot profile** (now slip/drop and missed/bumped grasp; collision is
  mapped to missed grasp, with the reason shown).

## 6. Object: what to simulate
- **What:** the shape is chosen from the task text: box, **cylinder** (mug, cup, bottle, glass) or **small bowl**
  (a 6 cm disc, the widest the SO-101 gripper can hold).
- **Guardrails:** whole-word matching only; unknown objects say *"the box stands in for it"*.
- **Flexibility:** shapes are defined in the robot profile; new shapes are easy to add.

## 7. Measure: physics first
- **What:** before any LLM guess, physics sweeps each setting (friction, weight, offsets) and records where the
  **current skill** and the **strongest fix** hold, drop, miss or bump.
- **Guardrail:** the LLM designs from **measured facts**, not assumptions.

## 8. Design: the LLM proposes, physics decides
- **What:** the LLM picks a range per setting, linked to the diagnosis.
- **Checks:** physics runs each design (no videos) and gives a verdict:
  - **useful:** the current skill fails in 15-85 % of worlds, **mostly the same way as the real robot**
  - **too easy / too hard / wrong failure:** the LLM redesigns (up to 3 times), then the profile's known-good ranges
- **Guardrails:** all ranges are **clipped to hard limits** per robot. If nothing is useful, the closest design is used
  and **labelled honestly**.

## 9. Test 24 worlds
- **What:** in every variation, the **current skill** (what failed) against the **fixes** from the profile, cheapest
  first: grip strength, lift speed, approach speed, "re-aim at where the camera sees the object".
- **Checks:**
  - **Outcomes come from contact physics:** held / dropped (both jaws touched it, then lost it) / missed / bumped /
    knocked over / unstable.
  - **Camera error (~1 cm)** for re-aiming, so the fix cannot cheat with perfect knowledge.
- **Results:** cheapest working fix per world, best single fix, and the worlds **nothing could fix** (reported, not hidden).

## 10. Verify
- **Same-failure check:** share of simulated failures that match the real failure; "reproduced" only if ≥ 50 %.
- **Fresh re-test:** the best fix on **24 new, unseen variations**, the **honest headline number**.
- **"Where the fix works":** each setting swept over a **wider** range, each step tested **3 times with tiny nudges**,
  reported as one approximate limit (≈).
- **Fix findings:** what made no difference; what made things **worse** (flagged as a **possible simulator effect** when
  it contradicts real-world physics); a **gentler fix** that is nearly as good.

## 11. Videos
- **What:** before/after simulation videos for the hardest worlds, plus one "nothing held" case.
- **Flexibility:** GPU on the laptop (fast), software rendering on the cloud (slower).

## 12. Report
- **Order:** a one-line verdict → **where the fix works** → **what else the comparison shows** → **recommendation**
  (what to change, and what to test on the real robot) → **evidence** (Qualia quote, cross-check, scores, test designs
  with repeats labelled, fixes, Qualia re-verification, video links).
- **Guardrail:** always ends with *"Simulation only: a fix that holds in simulation still needs a test on the real robot."*

## 13. Training pack
- **What:** a LeRobot v3 dataset (Parquet + MP4): camera video, joint states and commands for every success.
- **Guardrails:** **every episode is re-simulated and must pass physics again**; the task label names the real simulated
  object.

## 14. Qualia re-verifies (the end)
- **What:** the pack is uploaded to Qualia; its **task check** judges each episode, its **data checks** scan the joint data.
- **Result (real SO-101 run):** **19/19 PASS** (96-98 %), with honest warnings: **frozen joints** and **idle time**
  (the motion is scripted).
- **Guardrail:** a button ("Verify with Qualia"), not automatic, because it uses Qualia credits.

---

## Product-level guardrails
- **Cloud:** access code, **automatic stop at 02:00**, budget alerts (1,700 DKK), one run at a time, only the
  permissions it needs.
- **Laptop:** localhost only; behaviour unchanged when no access code is set.
- **Reproducibility:** every run saves its diagnosis, designs, worlds, results, videos and report, and reopens instantly
  from the film reel.

## Flexibility at a glance
| Axis | Supports |
|---|---|
| LLM | NVIDIA (tested), OpenAI, Claude, Gemini, OpenRouter |
| Diagnosis | Qualia live / cached / none, vision LLM, gripper data, hand-written report |
| Input | demo clips, uploads with a task line, Hugging Face LeRobot recordings |
| Robot | defined by a profile file (SO-101 now); a new robot = a new profile + model |
| Failure types | slip/drop, missed/bumped grasp (+ collision); others refused |
| Objects | box, cylinder, small bowl |
| Where | laptop (GPU) or cloud (CPU), same code |
| Screens | wide, laptop, tablet, phone |

## Honest limits
Simulation only; one simulated arm; simple shapes; two failure types; fixes from a short list per type; simulator
values not calibrated to a real robot; results vary from run to run (the LLM's designs differ, physics keeps each run
valid); the vision LLM is weak without Qualia; the training pack is a small scripted starter set (Qualia flags this too).

> Status note (28 Nov 2026): the Qualia re-verify button (step 14) is in the laptop version; the cloud copy still runs
> the earlier code until it is updated.
