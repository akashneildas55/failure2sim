"""The demo website.   streamlit run app.py      (settings in .streamlit/config.toml: dark theme, localhost only)
Paste an LLM key (or use the local .env), pick a failure, press Run. The key lives only in this session's memory."""
import json, os, pathlib
import pandas as pd
import streamlit as st
import llm, main
from diagnose import CLIPS
from pipeline import describe_ranges
from sim import list_robots, load_profile

HERE = pathlib.Path(__file__).parent
RUNS = HERE / "runs"
st.set_page_config(page_title="Failure2Sim", page_icon="🤖", layout="wide")
st.markdown("""<style>
#MainMenu, footer {visibility: hidden;}
.block-container {padding-top: 2rem; max-width: 1200px;}
[data-testid="stMetricValue"] {font-size: 2rem;}
.f2s-sub {color: #9AA3B2; font-size: 1.1rem; margin-top: -0.6rem;}
.f2s-flow {color: #9AA3B2; font-size: 0.9rem; letter-spacing: .02em;}
.f2s-card {background: #181B22; border: 1px solid #262B35; border-radius: 14px; padding: 1.2rem 1.4rem; margin: .4rem 0 1rem;}
.f2s-card h3 {margin: 0 0 .4rem 0;}
.f2s-card p {color: #C9CED8; margin: 0; font-size: 1.05rem; line-height: 1.55;}
</style>""", unsafe_allow_html=True)

OUTCOME = {"held": "held", "dropped": "dropped it", "missed": "missed it", "bumped": "bumped it",
           "knocked_over": "knocked it over", "unstable": "unstable"}
SKILL = {"grip_strength": "grip strength {}", "lift_time": "lift in {} s", "approach_time": "approach in {} s",
         "aim": "{}"}
AIM = {"perceived": "aim at where the camera sees the object", "blind": "go to the usual spot"}


def skill_text(s: dict | None) -> str:
    if not s:
        return ""
    return ", ".join(SKILL[k].format(AIM.get(v, v) if k == "aim" else v) for k, v in s.items() if k in SKILL)


def saved_runs() -> list[str]:
    out = []
    for p in sorted(RUNS.glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        log = json.loads(p.read_text())
        if p.parent.name.startswith("test_"):
            continue
        if log.get("status") == "unsupported" or log.get("failure_label"):      # skip runs from older versions
            out.append(p.parent.name)
    return out


def pretty(name: str) -> str:
    names = {"so101-pickplace-recap-fail-1-ep0": "Real SO-101 · missed the cube (live Qualia)",
             "ep3710": "DROID · yellow mug slipped",
             "real_fail_droid_ep3716_green_mug": "DROID · green mug slipped",
             "real_fail_droid_ep1625_bowl": "DROID · bowl slipped (some variations not fixable)",
             "fail2-so101-tray-blue-ep3": "Real SO-101 · tray, Qualia says PASS → honest stop"}
    return names.get(name) or name.removeprefix("real_fail_droid_").replace("_", " ").replace("-", " ")


# ---------------- sidebar ----------------
with st.sidebar:
    st.markdown("### ⚙️ Settings")
    typed = st.text_input("LLM API key (NVIDIA)", type="password", help="Kept in memory for this session only.")
    env_key = os.environ.get("F2S_LLM_API_KEY", "")
    llm.set_key(typed or env_key)
    st.caption("🔑 " + ("key from this session" if typed else "key from local .env" if env_key else "no key: fallbacks only"))
    robot = st.selectbox("Robot", list_robots(), format_func=lambda r: load_profile(r)["label"])
    prof = load_profile(robot)
    st.caption("Can test: " + " · ".join(v["label"].split(" (")[0].lower() for v in prof["failure_types"].values()))
    with st.expander("Advanced"):
        n_worlds = st.slider("Variations to test", 8, 48, 24, step=8)
        forced = st.selectbox("Failure type", ["auto (from diagnosis)"] + list(prof["failure_types"]),
                              help="Override only for testing; the run is then marked 'forced'.")
        live_q = st.checkbox("Live Qualia check", value=False,
                             help="Only for recordings with joint data (~4 min, ~$0.05). Demo clips use cached results.")

# ---------------- header ----------------
st.markdown("# Failure2Sim")
st.markdown('<p class="f2s-sub">Every robot failure becomes a tested fix.</p>', unsafe_allow_html=True)
st.markdown('<p class="f2s-flow">real failure → <b>Qualia</b> says what failed → <b>LLM</b> designs test variations → '
            '<b>MuJoCo</b> physics decides which fix holds → verified training data</p>', unsafe_allow_html=True)

# ---------------- input ----------------
manifest = json.loads((CLIPS / "manifest.json").read_text(encoding="utf-8-sig"))
t_demo, t_up, t_saved = st.tabs(["🎬  Demo clips", "⬆️  Upload a video", "📂  Saved runs"])
start = None
with t_demo:
    a, b = st.columns([2, 3])
    with a:
        clip = st.selectbox("Real robot failure (DROID dataset)", [e["file"] for e in manifest],
                            format_func=lambda f: f.removeprefix("real_fail_droid_").removesuffix(".mp4").replace("_", " "))
        if st.button("▶  Run Failure2Sim", type="primary", key="run_demo", width="stretch"):
            start = CLIPS / clip
    b.video(str(CLIPS / clip))
with t_up:
    up = st.file_uploader("mp4 video of a robot failure", type=["mp4"])
    if up:
        (RUNS / "uploads").mkdir(parents=True, exist_ok=True)
        path = RUNS / "uploads" / pathlib.Path(up.name).name
        path.write_bytes(up.getbuffer())
        if st.button("▶  Run Failure2Sim", type="primary", key="run_up"):
            start = path
with t_saved:
    runs = saved_runs()
    if runs:
        pick = st.selectbox("Saved run", runs, format_func=pretty)
        if st.button("Open", key="open_saved"):
            st.session_state.view = pick
    else:
        st.caption("No saved runs yet.")

# ---------------- run ----------------
if start:
    out = RUNS / pathlib.Path(start).stem
    with st.status("Running Failure2Sim…", expanded=True) as box:
        bar = st.progress(0.0, text="starting")
        icons = {"diagnose": "🔎", "qualia": "🟣", "plan": "🧭", "measure": "📏", "design": "🧪", "check": "✅",
                 "render": "🎥", "done": "🏁", "stop": "⛔", "source": "📦"}

        def progress(stage, msg, frac=None):
            if frac is not None:
                bar.progress(frac, text=msg)
            else:
                st.write(f"{icons.get(stage, '•')} {msg}")
        log = main.run(str(start), robot, str(out), n_worlds, progress=progress, live_qualia=live_q, export=False,
                       force_type=None if forced.startswith("auto") else forced)
        box.update(label="Stopped: unsupported failure" if log["status"] == "unsupported" else f"Done in {log['seconds']} s",
                   state="complete", expanded=False)
    st.session_state.view = out.name


# ---------------- results ----------------
def report_md(log: dict, s: dict | None) -> str:
    fr = log["diagnosis"]
    lines = [f"# Failure2Sim report: {log['video']}", "", "## Diagnosis",
             f"- Verdict: {fr.get('verdict') or fr['status']}" + (f" ({fr['confidence']:.0%})" if fr.get("confidence") else ""),
             f"- Failure type: {fr['failure_type']}", f"- Failed step: {fr.get('failed_step')}",
             f"- Moment: {fr.get('failure_timestamp_sec')} s", f"- Cause: {fr.get('root_cause')}", f"- Source: {fr['source']}"]
    if fr.get("evidence"):
        lines.append(f"- Qualia: {fr['evidence']}")
    if log["status"] == "unsupported":
        return "\n".join(lines + ["", f"**Unsupported:** {log['reason']}. Nothing was simulated."])
    lines += ["", f"## Tests on the {log['robot_label']}", f"- Failure tested: {log['failure_label']}"]
    lines += [f"- Design {i + 1}: {describe_ranges(d['knobs'])} → current skill works in {d['field_setup_holds']:.0%}"
              + (" (used)" if d.get("chosen") else "") for i, d in enumerate(log["designs"])]
    lines += ["", "## Result", f"- Current skill: {s['success_rate_baseline']:.0%} of {s['scenarios']} variations",
              f"- With the fix: {s['success_rate_with_fix']:.0%}", f"- Recovered: {s['recovered']}, not fixable: {s['not_fixable']}"]
    if s.get("recommended_fix"):
        f = s["recommended_fix"]
        lines.append(f"- Best single fix: {skill_text(f)} (rescues {f['rescued']} of {f['of']})")
    lines += ["", "## Fix comparison"] + [f"- {skill_text(f)}: rescues {f['rescued']} of {f['of']}" for f in s.get("fix_scores", [])]
    lines += ["", "Simulation only: a fix that holds in simulation still needs a test on the real robot."]
    return "\n".join(lines)


def show(run_dir: pathlib.Path):
    log = json.loads((run_dir / "run.json").read_text())
    fr, s = log["diagnosis"], log.get("summary")
    st.divider()

    if log["status"] == "unsupported":
        if "no failure found" in (log.get("reason") or ""):
            title, body = "✅ No failure found → nothing to fix", "Qualia judged this episode a success, so nothing is simulated."
        else:
            title, body = "⛔ Not something we can simulate (yet)", f"{log['reason']}."
        st.markdown(f"""<div class="f2s-card"><h3>{title}</h3>
        <p>{body}<br>No result is faked.</p></div>""", unsafe_allow_html=True)
        if fr.get("evidence"):
            st.caption(f"Qualia ({fr.get('verdict')} {fr.get('confidence') or 0:.0%}): “{fr['evidence']}”")
        l, r = st.columns([3, 2])
        l.video(str(run_dir / "failure.mp4"))
        r.metric("Diagnosis", fr["failure_type"].replace("_", " "))
        r.caption(f"by {fr['source']}: {fr.get('root_cause', '')}")
        return

    ftype = log["failure_type"]
    field = load_profile(log["robot"])["failure_types"][ftype]["field_skill"]
    best = s.get("recommended_fix") or {}
    fix_words = skill_text({k: v for k, v in best.items() if k not in ("rescued", "of")})
    was = skill_text({k: field[k] for k in best if k in field})
    fails = s["scenarios"] - s["unstable_skipped"] - round(s["success_rate_baseline"] * (s["scenarios"] - s["unstable_skipped"]))
    how = ", ".join(f"{OUTCOME.get(k, k)} ×{v}" for k, v in s.get("baseline_failure_modes", {}).items())
    real = " (real SO-101 recording)" if log.get("source_dataset") else ""
    sentence = (f"The robot{real} failed: <b>{log['failure_label'].split(' (')[0].lower()}</b>. We rebuilt the situation in "
                f"<b>{s['scenarios']} physics variations</b> on a simulated {log['robot_label'].split(' (')[0]}"
                + (f" with a <b>{log['object_label'].split(' (')[0]}</b>" if log.get("object_label") else "") + ". "
                f"Its current skill failed in <b>{fails}</b> of them ({how}). "
                + (f"<b>{fix_words.capitalize()}</b>" + (f" (instead of {was})" if was else "")
                   + f" fixed <b>{best['rescued']} of {best['of']}</b>." if best else "No fix was needed.")
                + (f" {s['not_fixable']} variations could not be fixed by anything we tried." if s["not_fixable"] else ""))
    title = log["failure_label"].split(" (")[0]
    st.markdown(f'<div class="f2s-card"><h3>🏁 {title} → {s["fix_label"]}</h3><p>{sentence}</p></div>',
                unsafe_allow_html=True)

    a, b, c, d = st.columns(4)
    a.metric("Diagnosis", f"{fr.get('verdict') or 'FAIL'}" + (f" · {fr['confidence']:.0%}" if fr.get("confidence") else ""),
             help=fr["source"])
    b.metric("Current skill", f"{s['success_rate_baseline']:.0%}", help="share of variations where it succeeds")
    c.metric("With the fix", f"{s['success_rate_with_fix']:.0%}", f"+{s['success_rate_with_fix'] - s['success_rate_baseline']:.0%}")
    d.metric("Verified episodes", s["pack_episodes"], help="re-simulated and checked by physics")
    checks = []
    if s.get("validation"):
        v = s["validation"]
        checks.append(f"✅ **Fresh test:** on {v['worlds']} new variations the fix was never tuned on: "
                      f"{v['current_skill']:.0%} → **{v['with_best_fix']:.0%}**")
    if s.get("same_failure_share") is not None:
        checks.append(f"{'✅' if s.get('failure_reproduced') else '⚠️'} **Same failure:** "
                      f"{s['same_failure_share']:.0%} of simulated failures look like the real one "
                      f"({' / '.join(s.get('matching_outcomes', []))})")
    if load_profile(log["robot"]).get("perception_noise_m") and ftype == "missed_grasp":
        checks.append(f"📷 The re-aim fix sees the object through a camera with "
                      f"~{load_profile(log['robot'])['perception_noise_m'] * 100:.0f} cm error, not perfectly")
    if checks:
        st.markdown("  \n".join(checks))

    st.markdown("#### The real failure")
    l, r = st.columns([3, 2])
    l.video(str(run_dir / "failure.mp4"), start_time=max(0, int((fr.get("failure_timestamp_sec") or 0) - 2)))
    with r:
        if fr.get("evidence"):
            st.markdown(f"**Qualia** · {fr.get('verdict')} {fr.get('confidence', 0):.0%}" +
                        (f" at {fr['failure_timestamp_sec']:.1f} s" if fr.get("failure_timestamp_sec") else ""))
            st.caption(f"“{fr['evidence']}”")
        st.markdown("**Physical cause** (vision LLM)")
        st.caption(fr.get("root_cause", ""))
        if fr.get("type_check"):
            st.caption(f"🔁 Cross-check: {fr['type_check']}")
        if log.get("object_label"):
            st.markdown("**Simulated object**")
            st.caption(f"{log['object_label']}: {log.get('object_why', '')}")
        if log.get("type_note"):
            st.caption(f"ℹ️ {log['type_note']}")

    pairs = [(p, p.with_name(p.name.replace("_before", "_after"))) for p in sorted((run_dir / "videos").glob("*_before.mp4"))]
    if pairs:
        st.markdown("#### In simulation: current skill vs. fix")
        before, after = pairs[0]
        l, r = st.columns(2)
        l.caption("Current skill")
        l.video(str(before))
        r.caption("With the fix")
        if after.exists():
            r.video(str(after))
        else:
            r.error("No fix held here.")
        if len(pairs) > 1:
            with st.expander(f"More examples ({len(pairs) - 1})"):
                for before, after in pairs[1:]:
                    l, r = st.columns(2)
                    l.video(str(before))
                    if after.exists():
                        r.video(str(after))
                    else:
                        r.error("Nothing held in this variation: a real limit, reported.")

    with st.expander("How the tests were designed (LLM proposes, physics checks)"):
        st.caption("Physics measured first:")
        st.code(log.get("physics_card", ""), language=None)
        for i, dz in enumerate(log["designs"]):
            ok = 0.15 <= dz["field_setup_holds"] <= 0.85
            verdict = "useful" if ok else ("too easy" if dz["field_setup_holds"] > 0.85 else "too hard")
            st.write(f"{'✅' if dz.get('chosen') else '↩️'} **Design {i + 1}**: {describe_ranges(dz['knobs'])} → "
                     f"current skill works in **{dz['field_setup_holds']:.0%}** → {verdict}" + (" → **used**" if dz.get("chosen") else ""))
            if dz.get("rationale"):
                st.caption(dz["rationale"])
    with st.expander("Which fixes work"):
        st.dataframe(pd.DataFrame([{"fix": skill_text(f), "failed variations rescued": f"{f['rescued']} / {f['of']}"}
                                   for f in s.get("fix_scores", [])]), hide_index=True, width="stretch")
    with st.expander("All variations"):
        rows = json.loads((run_dir / "results.json").read_text())
        res = {"nominal": "works already", "recovered": "fixed", "not_fixable": "not fixable", "unstable": "skipped"}
        st.dataframe(pd.DataFrame([{**{k: x[k] for k in s["knobs"]}, "current skill": OUTCOME.get(x["baseline_outcome"]),
                                    "result": res.get(x["outcome"]), "fix used": skill_text(x["fix"])} for x in rows]),
                     hide_index=True, width="stretch")

    st.markdown("#### Downloads")
    l, r = st.columns(2)
    l.download_button("📄  Report (readable summary)", report_md(log, s), file_name=f"{run_dir.name}_report.md",
                      width="stretch")
    pack = run_dir / "experience_pack.zip"
    with r:
        if pack.exists():
            st.download_button(f"🤖  Training data · LeRobot ({s['pack_episodes']} episodes)", pack.read_bytes(),
                               file_name=f"{run_dir.name}_lerobot.zip", width="stretch")
        elif st.button(f"🤖  Build training data · LeRobot ({s['pack_episodes']} episodes, ~30 s)", width="stretch"):
            from export import export_pack
            bar = st.progress(0.0, text="building")
            export_pack(str(run_dir), progress=lambda stage, msg, frac=None: bar.progress(frac or 1.0, text=msg))
            st.rerun()
        st.caption("For robot-learning software: joint states, actions and camera video of every physics-verified episode.")


if st.session_state.get("view"):
    show(RUNS / st.session_state.view)

st.divider()
with st.expander("Honest limits"):
    st.markdown("""- **Simulation only.** A fix that holds in simulation still needs a test on the real robot.
- One simulated arm (SO-101) and one object (a box). Failure types: object slips out, gripper misses/bumps the object; others are refused.
- The demo clips are a different robot (DROID / Franka) and objects; we test the same *kind* of failure on the SO-101.
- Friction, grip strength and offsets are simulator values, not calibrated to a real robot.
- Without Qualia, the vision-LLM diagnosis is unreliable; the system then says "unsupported" instead of guessing.
- Clips: DROID (CC-BY-4.0, Khazatsky et al. 2024) and jackvial/so101_pickplace_recap_fail_1 (Apache-2.0). Qualia results for demo clips are cached.""")
