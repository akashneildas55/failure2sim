
  // =========================================================
  // CONSOLE LOGIC (after the vault): sources -> GO -> live process tree -> result; film reel of past runs
  // =========================================================
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const pct = (x) => (x == null ? "?" : `${Math.round(x * 100)}%`);
  const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : "");

  async function api(url, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (state.apiKey) headers["X-API-Key"] = state.apiKey;
    if (state.qualiaKey) headers["X-Qualia-Key"] = state.qualiaKey;
    if (state.apiKey && state.provider) headers["X-LLM-Provider"] = state.provider;
    const res = await fetch(url, Object.assign({}, options, { headers }));
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try { msg = (await res.json()).error || msg; } catch (_) {}
      throw new Error(msg);
    }
    return res.json();
  }

  // ---------------- source selection (the last thing you touched wins) ----------------
  const source = { type: null, value: null, label: "" };
  function setSource(type, value, label) {
    Object.assign(source, { type, value, label });
    $("dropZone").classList.toggle("src-active", type === "upload");
    $("hfInput").classList.toggle("src-active", type === "hf");
    $("clipSelect").classList.toggle("src-active", type === "clip");
    $("goSource").innerHTML = type ? `Ready to test: <b>${esc(label)}</b>` : "Choose a failure on the left";
    $("goBtn").disabled = !type;
  }

  const fileInput = $("fileInput");
  $("dropZone").addEventListener("click", () => fileInput.click());
  $("dropZone").addEventListener("dragover", (e) => { e.preventDefault(); $("dropZone").classList.add("drag"); });
  $("dropZone").addEventListener("dragleave", () => $("dropZone").classList.remove("drag"));
  $("dropZone").addEventListener("drop", (e) => {
    e.preventDefault(); $("dropZone").classList.remove("drag");
    if (e.dataTransfer.files[0]) uploadFile(e.dataTransfer.files[0]);
  });
  fileInput.addEventListener("change", () => fileInput.files[0] && uploadFile(fileInput.files[0]));

  async function uploadFile(file) {
    if (!/\.mp4$/i.test(file.name)) { $("dropSub").textContent = "only .mp4 videos"; return; }
    $("dropTitle").textContent = `Uploading ${file.name}…`;
    try {
      const r = await fetch(`/api/upload?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.status);
      $("dropZone").classList.add("has-file");
      $("dropTitle").textContent = file.name;
      $("dropSub").textContent = `${(j.bytes / 1e6).toFixed(1)} MB uploaded · click to replace`;
      setSource("upload", j.name, file.name);
      $("taskInput").focus();
    } catch (err) {
      $("dropTitle").textContent = "Upload failed";
      $("dropSub").textContent = String(err.message || err);
    }
  }
  $("hfInput").addEventListener("input", () => {
    const v = $("hfInput").value.trim();
    if (/^[\w.\-]+\/[\w.\-]+:\d+$/.test(v)) setSource("hf", v, `${v} (real recording)`);
    else if (source.type === "hf") setSource(null);
  });
  $("clipSelect").addEventListener("change", () => {
    const o = $("clipSelect").selectedOptions[0];
    if (o && o.value) setSource("clip", o.value, `DROID demo · ${o.textContent}`); else if (source.type === "clip") setSource(null);
  });

  // ---------------- process tree (built live from the real run log) ----------------
  const tree = $("tree");
  const queue = [];
  let pumping = null, treeNodes = {}, tiles = [];

  function pump() {
    if (pumping) return;
    pumping = setInterval(() => {
      const item = queue.shift();
      if (!item) { clearInterval(pumping); pumping = null; return; }
      item.fn();
    }, 280);
  }
  function enqueue(fn) { queue.push({ fn }); pump(); }

  function addNode(key, lvl, title, sub, cls) {
    const el = document.createElement("div");
    el.className = `node ${cls || ""}`;
    el.style.setProperty("--lvl", lvl);
    el.innerHTML = `<div class="n-title">${esc(title)}</div>${sub ? `<div class="n-sub">${esc(sub)}</div>` : ""}`;
    tree.appendChild(el);
    tree.scrollTop = tree.scrollHeight;
    if (key) treeNodes[key] = el;
    return el;
  }
  function setNode(key, cls, title, sub) {
    const el = treeNodes[key];
    if (!el) return;
    el.className = `node ${cls || ""}`;
    if (title) el.querySelector(".n-title").textContent = title;
    if (sub !== undefined) {
      let s = el.querySelector(".n-sub");
      if (!s) { s = document.createElement("div"); s.className = "n-sub"; el.appendChild(s); }
      s.textContent = sub;
    }
  }
  function addTiles(n) {
    const el = addNode("worlds", 4, `⚙️ ${n} physics variations: current skill vs fixes`, "", "work");
    const grid = document.createElement("div");
    grid.className = "mini-grid";
    grid.innerHTML = Array.from({ length: n }, () => "<span></span>").join("");
    el.appendChild(grid);
    tiles = [...grid.children];
  }
  function resetTree(title) {
    queue.length = 0; tree.innerHTML = ""; treeNodes = {}; tiles = [];
    addNode("src", 0, `🎥 ${title}`, "", "ok");
  }

  // Translate one real log line into tree changes
  function handleLog(e) {
    const m = e.msg || "";
    switch (e.stage) {
      case "source": enqueue(() => addNode("copy", 1, "📦 copying the recording (joint data + camera)", m, "ok")); break;
      case "qualia": {
        const v = m.match(/^(FAIL|PASS) \((\d+)%\): (.*)$/);
        if (v) enqueue(() => { treeNodes.qualia ? setNode("qualia", v[1] === "FAIL" ? "bad" : "ok", `🟣 Qualia: ${v[1]} ${v[2]}%`, v[3])
                                                 : addNode("qualia", 1, `🟣 Qualia: ${v[1]} ${v[2]}%`, v[3], v[1] === "FAIL" ? "bad" : "ok"); });
        else enqueue(() => { if (!treeNodes.qualia) addNode("qualia", 1, "🟣 Qualia is judging the episode", m, "work"); });
        break;
      }
      case "diagnose":
        if (/reading the failure video/.test(m)) enqueue(() => addNode("vlm", 2, "🔎 vision LLM reads frames around the failure", "", "work"));
        else enqueue(() => {
          const [type, ...rest] = m.split(":");
          const t = `🔎 cause: ${type}`;
          treeNodes.vlm ? setNode("vlm", /unsupported/.test(type) ? "bad" : "ok", t, rest.join(":").trim()) : addNode("vlm", 2, t, rest.join(":").trim(), "ok");
        });
        break;
      case "plan":
        if (/simulated object/.test(m)) enqueue(() => addNode("obj", 3, `📦 ${m.replace(/^simulated object: /, "object: ").split(" (")[0]}`, (m.match(/\(([^()]*)\)$/) || [])[1] || "", "ok"));
        else enqueue(() => addNode("plan", 3, "🧭 " + m.replace(/ on the .*$/, ""), "", "ok"));
        break;
      case "measure": enqueue(() => addNode("measure", 3, "📏 physics measures where the current skill breaks", "", "ok")); break;
      case "design": {
        const d = m.match(/^test design (\d+): (.*) → current skill works in (\d+%)(.*)→ (useful|too easy|too hard|wrong failure)$/);
        if (d) enqueue(() => addNode(`d${d[1]}`, 4, `🧪 LLM test design ${d[1]}: ${d[5]} ${d[5] === "useful" ? "✓" : "✗"}`,
                                      `${d[2]} → current skill works in ${d[3]}${d[4].trim() ? " " + d[4].trim() : ""}`, d[5] === "useful" ? "ok" : "bad"));
        else if (/^using test design/.test(m)) enqueue(() => {});
        break;
      }
      case "physics": {
        const p = m.match(/variation (\d+)\/(\d+): current skill ([a-z ]+?)( → fix held)?$/i);
        if (!p) break;
        const i = +p[1] - 1, n = +p[2], outcome = p[3].trim(), fixed = !!p[4];
        if (i === 0) enqueue(() => addTiles(n));
        queue.push({ fn: () => { if (tiles[i]) tiles[i].className = outcome === "held" ? "grey" : fixed ? "green" : "red"; } });
        pump();
        break;
      }
      case "validate": enqueue(() => { setNode("worlds", "ok"); addNode("fresh", 5, "✅ fresh re-test on unseen variations", m.replace(/^on /, ""), "ok"); }); break;
      case "check": enqueue(() => addNode("check", 5, /NOT/.test(m) ? "⚠️ failure not properly reproduced" : "✅ same kind of failure as the real robot", m, /NOT/.test(m) ? "bad" : "ok")); break;
      case "render": enqueue(() => { setNode("worlds", "ok"); addNode("render", 5, "🎥 recording before / after videos", "", "ok"); }); break;
      case "done": enqueue(() => addNode("done", 5, "🏁 " + m, "", "ok")); break;
      case "stop": enqueue(() => addNode("stop", 2, "⛔ stopped: nothing simulated", m.replace(/^UNSUPPORTED - /, ""), "bad")); break;
    }
  }

  // Static tree for a saved run (same shape, from its saved data)
  function treeFromRun(run) {
    resetTree(run.title || run.id);
    const d = run.diagnosis || {};
    if (d.evidence) addNode("qualia", 1, `🟣 Qualia: ${d.verdict} ${pct(d.confidence)}`, d.evidence, d.verdict === "FAIL" ? "bad" : "ok");
    addNode("vlm", 2, `🔎 cause: ${(d.failure_type || "").replace(/_/g, " ")}`, d.root_cause, run.status === "unsupported" ? "bad" : "ok");
    if (run.status === "unsupported") { addNode("stop", 2, "⛔ stopped: nothing simulated", run.reason, "bad"); return; }
    addNode("plan", 3, `🧭 testing '${run.failure_label}'`, "", "ok");
    if (run.object_label) addNode("obj", 3, `📦 object: ${run.object_label.split(" (")[0]}`, run.object_why, "ok");
    addNode("measure", 3, "📏 physics measures where the current skill breaks", "", "ok");
    (run.designs || []).forEach((dz, i) => addNode(`d${i}`, 4, `🧪 LLM test design ${i + 1}: ${dz.verdict} ${dz.verdict === "useful" ? "✓" : "✗"}${dz.chosen ? "  (used)" : ""}`,
                                                   `${dz.knobs_text} → current skill works in ${pct(dz.field_setup_holds)}`, dz.verdict === "useful" ? "ok" : "bad"));
    const vs = run.variations || [];
    addTiles(vs.length || 24);
    setNode("worlds", "ok");
    vs.forEach((v, i) => { if (tiles[i]) tiles[i].className = v.baseline_outcome === "held" ? "grey" : v.result === "fixed" ? "green" : "red"; });
    const val = (run.summary || {}).validation;
    if (val) addNode("fresh", 5, "✅ fresh re-test on unseen variations", `${val.worlds} variations: current skill ${pct(val.current_skill)} → with the best fix ${pct(val.with_best_fix)}`, "ok");
  }

  // ---------------- GO ----------------
  let pollTimer = null, seen = 0;
  $("goBtn").addEventListener("click", async () => {
    if (!source.type) return;
    const body = source.type === "hf" ? { hf: source.value, live_qualia: $("liveQualia").checked }
               : source.type === "clip" ? { clip: source.value } : { upload: source.value, task: $("taskInput").value };
    $("goBtn").disabled = true; $("goBtn").classList.add("running"); $("goBtn").textContent = "RUNNING";
    $("goStatus").textContent = "starting…"; $("goHint").textContent = "Watch the left side: every step appears as it really happens.";
    $("inputPanel").style.display = "none"; $("treePanel").classList.add("show"); $("reelPanel").classList.add("collapsed");
    $("result").classList.remove("show"); $("goWrap").style.display = "flex";
    resetTree(source.label); seen = 0;
    try {
      const { job_id } = await api("/api/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      pollTimer = setInterval(() => poll(job_id), 700);
    } catch (err) { finishGo(); $("goStatus").textContent = `Could not start: ${err.message}`; }
  });

  async function poll(jid) {
    let job;
    try { job = await api(`/api/jobs/${jid}`); } catch (_) { return; }
    (job.log || []).slice(seen).forEach(handleLog);
    seen = (job.log || []).length;
    $("goStatus").textContent = job.progress_text || "";
    if (job.status === "running") return;
    clearInterval(pollTimer); pollTimer = null;
    if (job.status === "error") { finishGo(); $("goStatus").textContent = `Error: ${job.progress_text}`; return; }
    const wait = setInterval(async () => {                         // let the tree finish drawing, then show the result
      if (queue.length) return;
      clearInterval(wait);
      await loadReel();
      await showRun(job.run_id, false);
    }, 300);
  }
  function finishGo() {
    $("goBtn").classList.remove("running"); $("goBtn").textContent = "GO"; $("goBtn").disabled = !source.type;
  }
  $("newTestBtn").addEventListener("click", () => {
    $("inputPanel").style.display = ""; $("treePanel").classList.remove("show"); $("reelPanel").classList.remove("collapsed");
    $("result").classList.remove("show"); $("goWrap").style.display = "flex"; finishGo();
    $("goStatus").textContent = ""; document.querySelectorAll(".frame-card").forEach((c) => c.classList.remove("active"));
  });

  // ---------------- result (right side) ----------------
  async function showRun(id, rebuildTree = true) {
    let run;
    try { run = await api(`/api/runs/${encodeURIComponent(id)}`); } catch (err) { $("goStatus").textContent = err.message; return; }
    state.currentRun = run;
    if (rebuildTree) { $("inputPanel").style.display = "none"; $("treePanel").classList.add("show"); treeFromRun(run); }
    $("reelPanel").classList.remove("collapsed");
    document.querySelectorAll(".frame-card").forEach((c) => c.classList.toggle("active", c.dataset.id === id));
    finishGo();
    $("goWrap").style.display = "none";
    const R = $("result");
    R.classList.add("show");
    const d = run.diagnosis || {};
    const realVid = `<div class="vid"><video src="${esc(run.video_url)}" controls muted playsinline></video>
        <div class="vt"><span>real robot</span><span class="tag ${d.verdict === "PASS" ? "pass" : "fail"}">${esc(d.verdict || "")} ${d.confidence ? pct(d.confidence) : ""}</span></div></div>`;
    if (run.status === "unsupported") {
      R.innerHTML = `<div class="stop-card"><h3>${run.no_failure ? "✅ No failure found → nothing to fix" : "⛔ Not something we can simulate (yet)"}</h3>
        <p>${esc(run.no_failure ? "Qualia judged this episode a success, so nothing was simulated." : run.reason)} No result is faked.</p></div>
        ${d.evidence ? `<div class="qualia-quote">“${esc(d.evidence)}”<div class="qualia-meta">Qualia · ${esc(d.verdict)} ${pct(d.confidence)}</div></div>` : ""}
        <div class="vids" style="grid-template-columns:1fr;max-width:420px">${realVid}</div>
        <div class="res-actions"><a class="btn-download" href="${esc(run.report_url)}">↓ Report</a></div>`;
      return;
    }
    const s = run.summary || {}, v = s.validation, best = s.recommended_fix;
    const big = v ? [v.current_skill, v.with_best_fix] : [s.success_rate_baseline, s.success_rate_with_fix];
    const pair = (run.videos || [])[0];
    const simV = (url, label, tag, cls) => url ? `<div class="vid"><video src="${esc(url)}" controls muted playsinline></video>
        <div class="vt"><span>${label}</span><span class="tag ${cls}">${tag}</span></div></div>`
        : `<div class="vid"><div class="ph">Nothing held in this variation: a real limit, reported.</div><div class="vt"><span>${label}</span><span class="tag fail">NOT FIXABLE</span></div></div>`;
    const badges = [];
    if (v) badges.push(`✅ <b>Fresh test:</b> ${v.worlds} new variations the fix was never tuned on: ${pct(v.current_skill)} → <b>${pct(v.with_best_fix)}</b>`);
    if (s.same_failure_share != null) badges.push(`${s.failure_reproduced ? "✅" : "⚠️"} <b>Same failure:</b> ${pct(s.same_failure_share)} of simulated failures look like the real one (${esc((s.matching_outcomes || []).join(" / "))})`);
    if (run.perception_noise_cm) badges.push(`📷 The re-aim fix sees the object through a camera with ~${Math.round(run.perception_noise_cm)} cm error, not perfectly`);
    if (d.type_check) badges.push(`🔁 Cross-check: ${esc(d.type_check)}`);
    R.innerHTML = `
      <div class="res-top"><span class="badge">${esc(run.robot_label || "")}${run.object_label ? " · " + esc(run.object_label.split(" (")[0]) : ""}</span>
        <span class="badge accent">The LLM proposes, physics decides.</span></div>
      <div>
        <div class="res-label">${v ? "Success on fresh, unseen variations" : "Success in the tested variations"}</div>
        <div class="res-big"><span class="b">${pct(big[0])}</span><span class="arr">→</span><span class="a">${pct(big[1])}</span></div>
        <div class="res-small">${v ? `in the ${s.scenarios} tested variations: ${pct(s.success_rate_baseline)} → ${pct(s.success_rate_with_fix)} · ` : ""}${s.recovered} rescued · ${s.not_fixable} not fixable · ${s.pack_episodes} verified episodes</div>
      </div>
      <div class="res-line">${esc(run.failure_label)} <span style="color:var(--text-muted)">→</span> <span class="fix">${esc(cap(best ? best.text : run.fix_label))}</span></div>
      <div class="res-sentence">${esc(run.summary_sentence || "")}</div>
      <div class="vids">${realVid}${pair ? simV(pair.before_url, "sim · current skill", esc((pair.before_outcome || "").replace(/_/g, " ").toUpperCase()), "fail") + simV(pair.after_url, "sim · with the fix", "HELD", "pass") : ""}</div>
      <div class="badges">${badges.map((b) => `<div class="badge-line">${b}</div>`).join("")}</div>
      <div class="res-actions">
        <button class="btn-download" id="detailsBtn">Details</button>
        <a class="btn-download" href="${esc(run.report_url)}">↓ Report</a>
        ${run.pack_url ? `<a class="btn-download primary" href="${esc(run.pack_url)}">↓ Training data (LeRobot, ${s.pack_episodes} eps)</a>`
                       : `<button class="btn-download primary" id="buildPackBtn">Build training data (LeRobot, ~30 s)</button>`}
      </div>`;
    $("detailsBtn").onclick = () => openDetails(run);
    const bp = $("buildPackBtn");
    if (bp) bp.onclick = () => buildPack(run, bp);
  }

  async function buildPack(run, btn) {
    btn.disabled = true; btn.textContent = "building…";
    try {
      const { job_id } = await api(`/api/runs/${encodeURIComponent(run.id)}/pack`, { method: "POST" });
      const t = setInterval(async () => {
        const job = await api(`/api/jobs/${job_id}`);
        btn.textContent = job.progress_text || "building…";
        if (job.status === "done") { clearInterval(t); showRun(run.id, false); }
        if (job.status === "error") { clearInterval(t); btn.textContent = "failed: " + job.progress_text; }
      }, 800);
    } catch (err) { btn.textContent = "failed: " + err.message; }
  }

  function openDetails(run) {
    const s = run.summary || {};
    const rows = (arr, cols) => `<table><thead><tr>${cols.map((c) => `<th>${c[0]}</th>`).join("")}</tr></thead><tbody>${
      arr.map((r, i) => `<tr>${cols.map((c) => `<td class="mono">${esc(c[1](r, i))}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    $("modalTitle").textContent = run.title || run.id;
    $("modalBody").innerHTML =
      `<h3>How the tests were designed</h3><pre>${esc(run.physics_card || "")}</pre>` +
      rows(run.designs || [], [["#", (r, i) => i + 1], ["ranges", (r) => r.knobs_text], ["current skill works", (r) => pct(r.field_setup_holds)],
                              ["verdict", (r) => r.verdict + (r.chosen ? " (used)" : "")], ["rationale", (r) => r.rationale]]) +
      `<h3>Which fixes work</h3>` + rows(s.fix_scores || [], [["fix", (r) => r.text], ["failed variations rescued", (r) => `${r.rescued} / ${r.of}`]]) +
      `<h3>All variations</h3>` + rows(run.variations || [], [["#", (r, i) => i + 1], ["scene", (r) => r.knobs_text], ["current skill", (r) => r.baseline_outcome],
                                                              ["result", (r) => r.result.replace(/_/g, " ")], ["fix used", (r) => r.fix_text]]);
    $("detailsModal").classList.add("show");
  }
  $("modalClose").onclick = () => $("detailsModal").classList.remove("show");
  $("detailsModal").addEventListener("click", (e) => { if (e.target.id === "detailsModal") $("detailsModal").classList.remove("show"); });

  // ---------------- film reel ----------------
  async function loadReel() {
    let runs = [];
    try { runs = await api("/api/runs"); } catch (_) { $("reel").innerHTML = `<div class="go-hint">Backend not reachable: start it with python api.py</div>`; return; }
    $("reelCount").textContent = `${runs.length} runs`;
    $("reel").innerHTML = runs.map((r) => {
      const num = r.status === "unsupported" ? "honest stop" : r.fresh_with_fix != null ? `${pct(r.fresh_baseline)} → <b>${pct(r.fresh_with_fix)}</b>` : `${pct(r.baseline)} → <b>${pct(r.with_fix)}</b>`;
      return `<div class="frame-card" data-id="${esc(r.id)}"><img src="/api/runs/${encodeURIComponent(r.id)}/thumb.jpg" alt="" loading="lazy">
        <div class="fc-title">${esc(r.title)}</div><div class="fc-num">${num}</div></div>`;
    }).join("");
    document.querySelectorAll(".frame-card").forEach((c) => c.addEventListener("click", () => showRun(c.dataset.id, true)));
  }

  async function bootConsole() {
    try {
      const clips = await api("/api/clips");
      $("clipSelect").innerHTML = `<option value="">Demo clip (DROID)…</option>` +
        clips.map((c) => `<option value="${esc(c.file)}">${esc(c.title)}</option>`).join("");
    } catch (_) {}
    await loadReel();
  }
  bootConsole();
})();
