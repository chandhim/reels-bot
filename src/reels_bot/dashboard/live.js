/* Live run progress, run results, and "what went wrong / what to do" panels.
   Loaded before the main script in ui.html; uses its globals (state, $, esc, startJob, ...) when called. */

function fmtDuration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

function secondsSince(iso) {
  return iso ? (Date.now() - new Date(iso).getTime()) / 1000 : 0;
}

/* --------------------------------------------------------------- progress */

function runningJob() {
  // Later retries wait for the first job, so the oldest running job is the one doing the work.
  const jobs = (state.jobs.running || []).filter((j) => PRODUCTION.includes(j.command));
  return jobs[jobs.length - 1] || null;
}

function etaText(p) {
  const elapsed = secondsSince(p.video_started_at);
  if (!p.video_id || p.percent < 15 || elapsed < 30 || state.liveStartPercent === null) return "";
  const gained = p.percent - state.liveStartPercent;
  const watched = (Date.now() - state.liveStartAt) / 1000;
  if (gained < 5 || watched < 20) return "";
  return ` · about ${fmtDuration((watched / gained) * (100 - p.percent))} left`;
}

function trackLivePace(p) {
  if (!p || !p.video_id || p.video_id !== state.liveVideoId || p.percent < state.liveLastPercent) {
    state.liveVideoId = p ? p.video_id : null;
    state.liveStartPercent = p && p.video_id ? p.percent : null;
    state.liveStartAt = Date.now();
  }
  state.liveLastPercent = p ? p.percent : 0;
}

function progressHtml(p) {
  const stages = p.stages || [];
  const current = stages.findIndex((s) => s.key === p.stage);
  const name = p.video_id ? `#${p.video_id} ${p.video_name || ""}` : p.title;
  const job = runningJob();
  const waiting = (state.jobs.running || []).filter((j) => PRODUCTION.includes(j.command)).length - (job ? 1 : 0);
  return `
    <div class="live-head">
      <span class="pulse"></span>
      <strong class="live-name">${esc(name)}</strong>
      <span class="faint">${fmtDuration(secondsSince(p.started_at))} elapsed${etaText(p)}</span>
      <div class="live-actions">
        ${p.video_id ? `<button class="btn btn-sm" data-live-open="${p.video_id}">Open video</button>` : ""}
        <button class="btn btn-sm" data-ctl="stop-after" data-on="${!p.stopping}">${p.stopping ? "Carry on after this video" : "Stop after this video"}</button>
        ${job ? `<button class="btn btn-sm" id="dock-toggle" aria-expanded="${state.jobDockExpanded}">${state.jobDockExpanded ? "Hide" : "Show"} output</button>
                 <button class="btn btn-danger btn-sm" id="dock-cancel">Stop run</button>`
              : `<span class="faint">Started outside Studio</span>`}
      </div>
    </div>
    <div class="live-bar-row">
      <div class="progress live-bar" role="progressbar" aria-label="Video progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p.percent}">
        <div class="progress-fill" style="width:${p.percent}%"></div>
      </div>
      <strong class="mono">${p.percent}%</strong>
    </div>
    <ol class="live-steps">
      ${stages.map((s, i) => {
        const cls = i < current ? "done" : i === current ? "now" : "";
        return `<li class="${cls}" ${i === current ? 'aria-current="step"' : ""}><span class="live-mark">${i < current ? "✓" : i + 1}</span>${esc(s.label)}</li>`;
      }).join("")}
    </ol>
    <div class="live-detail">${esc(p.detail || "")}${p.stopping ? " · stops after this video" : ""}${waiting > 0 ? ` · ${waiting} more ${waiting === 1 ? "run" : "runs"} waiting` : ""}</div>`;
}

/* ------------------------------------------------------------ run results */

const PRODUCTION = ["produce", "run-once", "retry", "make"];

function resultHtml(job) {
  const run = state.jobs.last_run;
  const isProduction = PRODUCTION.includes(job.command);
  const mine = isProduction && run && job.finished_at && new Date(run.finished_at) >= new Date(job.started_at) ? run : null;
  let tone = job.status === "succeeded" ? "green" : job.status === "cancelled" ? "amber" : "red";
  let title = job.status === "succeeded" ? `${job.label}: done` : job.status === "cancelled" ? "Run stopped" : `${job.label}: failed`;
  let body = "";
  if (job.status === "cancelled" && isProduction) {
    body = "Finished steps are kept. Use Continue on the video to pick it up again.";
  } else if (job.status === "failed") {
    const lines = (job.output || []).filter((l) => l.trim());
    body = esc((mine && mine.error) || lines[lines.length - 1] || "The process ended without a message.");
  } else if (mine) {
    const ready = mine.results.filter((r) => r.state === "queued" || r.state === "posted").length;
    const bad = mine.results.filter((r) => r.state === "rejected" || r.state === "failed");
    if (!mine.results.length) {
      tone = "amber";
      title = "No video was made";
      body = "The queue is already full, or no usable ideas were found.";
    } else {
      tone = bad.length ? (ready ? "amber" : "red") : "green";
      const held = mine.results.filter((r) => r.state === "scripted").length;
      title = held && !bad.length && !ready ? `${held} script${held === 1 ? "" : "s"} waiting for your OK` : `${ready} video${ready === 1 ? "" : "s"} ready, ${bad.length} not usable`;
      body = bad.slice(0, 4).map((r) => {
        const video = state.videos.find((v) => v.id === r.video_id);
        const why = video && video.diagnosis ? video.diagnosis.title : r.reason;
        return `<button class="link-btn" data-live-open="${r.video_id}">#${r.video_id} ${esc(r.name || "")}</button>: ${esc(why || r.state)}`;
      }).join("<br />");
    }
  } else if ((job.output || []).some((l) => l.startsWith("Skipped:"))) {
    tone = "amber";
    title = "Nothing was started";
    body = "Another run of the same kind was still active.";
  }
  return `
    <div class="live-head">
      <span class="status-chip chip-${tone}">${esc(title)}</span>
      <div class="live-actions">
        <button class="btn btn-sm" id="dock-toggle" aria-expanded="${state.jobDockExpanded}">${state.jobDockExpanded ? "Hide" : "Show"} output</button>
        <button class="btn btn-sm" id="dock-dismiss">Dismiss</button>
      </div>
    </div>
    ${body ? `<div class="live-detail">${body}</div>` : ""}`;
}

function busyHtml(job) {
  const lines = (job.output || []).filter((l) => l.trim());
  return `
    <div class="live-head">
      <span class="pulse"></span>
      <strong>${esc(job.label)}</strong>
      <span class="faint">${fmtDuration(secondsSince(job.started_at))} elapsed</span>
      <div class="live-actions">
        <button class="btn btn-sm" id="dock-toggle" aria-expanded="${state.jobDockExpanded}">${state.jobDockExpanded ? "Hide" : "Show"} output</button>
        <button class="btn btn-danger btn-sm" id="dock-cancel">Stop run</button>
      </div>
    </div>
    <div class="live-detail">${esc(lines[lines.length - 1] || "Starting up...")}</div>`;
}

function renderJobDock() {
  const dock = $("job-dock");
  const progress = state.jobs.progress;
  const active = runningJob() || (state.jobs.running || [])[0] || null;
  const job = active || (state.jobs.recent || [])[0] || null;
  const showResult = !progress && !active && job && state.jobDockDismissedId !== job.id;
  if (!progress && !active && !showResult) {
    dock.classList.remove("open");
    dock.innerHTML = "";
    return;
  }
  trackLivePace(progress);
  syncProduceButtons();
  const focusId = dock.contains(document.activeElement) ? document.activeElement.id : null;
  const oldConsole = $("dock-console");
  const pinned = !oldConsole || oldConsole.scrollHeight - oldConsole.scrollTop - oldConsole.clientHeight < 24;
  const oldScroll = oldConsole ? oldConsole.scrollTop : 0;
  const output = job ? (job.output || []).slice(-80).join("\n") : "";
  dock.classList.add("open");
  dock.innerHTML = `
    ${progress ? progressHtml(progress) : active ? busyHtml(active) : resultHtml(job)}
    ${job && state.jobDockExpanded ? `<div class="job-console" id="dock-console" tabindex="0">${esc(output || "No output yet.")}</div>` : ""}`;

  const toggle = $("dock-toggle");
  if (toggle) toggle.onclick = () => { state.jobDockExpanded = !state.jobDockExpanded; renderJobDock(); };
  const stop = $("dock-cancel");
  if (stop && active) stop.onclick = () => {
    const production = PRODUCTION.includes(active.command);
    if (window.confirm(production ? "Stop this run? The step in progress is lost, finished steps are kept." : "Stop this run?")) cancelJob(active.id);
  };
  const dismiss = $("dock-dismiss");
  if (dismiss) dismiss.onclick = () => { state.jobDockDismissedId = job.id; renderJobDock(); };
  dock.querySelectorAll("[data-live-open]").forEach((el) => {
    el.onclick = () => openVideoDrawer(Number(el.dataset.liveOpen));
  });
  const con = $("dock-console");
  if (con) con.scrollTop = pinned ? con.scrollHeight : oldScroll;
  if (focusId && $(focusId)) $(focusId).focus();
}

/* ------------------------------------------------------- problems & retry */

function needsAttention() {
  return state.videos.filter((v) => v.diagnosis);
}

function diagnosisHtml(v) {
  const d = v.diagnosis;
  if (!d) return "";
  return `
    <section class="diag ${d.action === "review" ? "diag-review" : ""}" aria-label="${d.action === "review" ? "Waiting for you" : "What went wrong"}">
      <h3>${esc(d.title)}</h3>
      <p>${esc(d.reason)}</p>
      <p class="diag-next"><strong>What to do:</strong> ${esc(d.next_step)}</p>
      <div class="diag-actions">
        ${d.action === "doctor" ? `<button class="btn btn-primary btn-sm" data-run-doctor>Run Doctor</button>` : ""}
        ${d.action === "review" ? `<button class="btn btn-sm" data-ctl="review-script" data-id="${v.id}">Read the script</button>` : ""}
        ${d.action === "skip" ? `<button class="btn btn-primary btn-sm" data-produce-new>Produce a new video</button>` : ""}
        <button class="btn btn-sm ${["retry", "review"].includes(d.action) ? "btn-primary" : ""}" data-inline-retry="${v.id}">${esc(d.action_label)}</button>
      </div>
      ${v.last_error && !d.reason.includes(v.last_error) ? `<details><summary>Technical details</summary><div class="code-box">${esc(v.last_error)}</div></details>` : ""}
    </section>`;
}

const ATTENTION_SHOWN = 3;

/* Scripts waiting for approval are never part of "Retry all": each one needs reading first. */
function retryable() {
  return needsAttention().filter((v) => v.diagnosis.action !== "review");
}

function attentionHtml() {
  const list = needsAttention();
  if (!list.length) return "";
  return `
    <section class="card attention" aria-labelledby="attention-title">
      <div class="card-header">
        <div>
          <h2 class="card-title" id="attention-title">Needs attention (${list.length})</h2>
          <div class="card-sub">Videos that did not make it to the queue, and what to do about each</div>
        </div>
        ${retryable().length > 1 ? `<button class="btn btn-sm" data-retry-all>Retry all ${retryable().length}</button>` : ""}
      </div>
      ${list.slice(0, ATTENTION_SHOWN).map((v) => `
        <div class="attention-row">
          <div class="attention-text">
            <button class="link-btn" data-open-video="${v.id}">#${v.id} ${esc(v.idea_name)}</button>
            <div><strong>${esc(v.diagnosis.title)}.</strong> <span class="muted">${esc(v.diagnosis.reason)}</span></div>
            <div class="faint">${esc(v.diagnosis.next_step)}</div>
          </div>
          ${v.diagnosis.action === "review"
            ? `<button class="btn btn-sm btn-primary" data-ctl="review-script" data-id="${v.id}">Review script</button>`
            : `<button class="btn btn-sm" data-inline-retry="${v.id}">${esc(v.diagnosis.action_label)}</button>`}
        </div>`).join("")}
      ${list.length > ATTENTION_SHOWN ? `<button class="link-btn" data-jump-state="issues">Show all ${list.length}</button>` : ""}
    </section>`;
}

async function retryVideos(ids) {
  if (ids.some(editingScript) && !dropScriptDraft()) return;
  try {
    await api("/api/actions/retry-video", { method: "POST", body: JSON.stringify({ video_ids: ids }) });
    state.jobDockDismissedId = null;
    const busy = Boolean(state.jobs.progress);
    const what = ids.length === 1 ? `Video #${ids[0]}` : `${ids.length} videos`;
    toast(busy ? `${what} will start after the current run` : `${what}: retry started`, "success");
    await pollJobs();
  } catch (err) {
    toast(err.message, "error");
  }
}

function retryAll() {
  const ids = retryable().map((v) => v.id).slice(0, 25);
  if (window.confirm(`Retry ${ids.length} videos one after another? Each one takes several minutes.`)) retryVideos(ids);
}

function bindDiagnosisEvents(root) {
  root.querySelectorAll("[data-inline-retry]").forEach((el) => {
    el.onclick = (e) => { e.stopPropagation(); retryVideos([Number(el.dataset.inlineRetry)]); };
  });
  root.querySelectorAll("[data-run-doctor]").forEach((el) => { el.onclick = () => startJob("doctor"); });
  root.querySelectorAll("[data-produce-new]").forEach((el) => { el.onclick = () => startJob("produce", { count: 1 }); });
  root.querySelectorAll("[data-retry-all]").forEach((el) => { el.onclick = retryAll; });
}

/* ------------------------------------------------------------ page helpers */

function videoChip(v) {
  if (v.running) return `<span class="status-chip chip-sky"><span class="pulse"></span>Working</span>`;
  if (v.diagnosis && v.diagnosis.action === "review") return `<span class="status-chip chip-amber">Needs your OK</span>`;
  if (v.diagnosis && v.state !== "failed" && v.state !== "rejected") {
    return `<span class="status-chip chip-amber" title="Last finished step: ${esc(v.state.replace(/_/g, " "))}">Stopped</span>`;
  }
  return stateChip(v.state);
}

function videoStamp(v) {
  return `${v.state}|${v.running}|${v.updated_at}`;
}

/* Changes whenever a run starts, ends, or moves to another video or step. */
function runStamp(jobs) {
  const p = jobs.progress;
  return [(jobs.running || []).map((j) => j.id).join(), p ? `${p.video_id}:${p.state}` : "idle"].join("|");
}

function syncProduceButtons() {
  const busy = Boolean(state.jobs.progress || runningJob());
  document
    .querySelectorAll(`[data-run-cmd="produce"], [data-run-cmd="run-once"], [data-quick-job="produce"], [data-produce-new]`)
    .forEach((b) => {
      b.disabled = busy;
      b.title = busy ? "A run is already in progress" : "";
    });
}

function setOffline(offline) {
  if (offline === state.offline && !state.closed) return;
  state.offline = offline;
  const el = $("conn-lost");
  el.classList.toggle("open", offline);
  if (!offline) return;
  if (state.closed) {
    el.textContent = "Studio has shut down. You can close this window.";
    return;
  }
  const since = state.loadedAt ? ` What you see is from ${state.loadedAt.toLocaleTimeString()}.` : "";
  el.innerHTML = `<span>Studio is not responding. Reopen it if this does not clear.${esc(since)}</span><button class="btn btn-sm">Try again</button>`;
  el.querySelector("button").onclick = () => loadCore();
}

/* Clickable rows and tiles work with Tab and Enter too. */
function makeKeyboardClickable(root) {
  root.querySelectorAll("[data-open-video], [data-jump-state], [data-goto], [data-log-idx]").forEach((el) => {
    if (el.tagName === "BUTTON") return;
    el.tabIndex = 0;
    if (el.tagName !== "TR" && !el.querySelector("button")) el.setAttribute("role", "button");
    el.onkeydown = (e) => {
      if (e.target === el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); el.click(); }
    };
  });
}

/* A selector that finds the focused control again after the view is redrawn. */
function focusSelector() {
  const el = document.activeElement;
  if (!el || !$("view-root").contains(el)) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  const data = [...el.attributes].find((a) => a.name.startsWith("data-"));
  return data ? `#view-root ${el.tagName}[${data.name}="${CSS.escape(data.value)}"]` : null;
}

/* Keep keyboard focus inside the open dialog or drawer, and give it back on close. */
function watchOverlays() {
  const shell = document.querySelector(".shell");
  const drawer = $("video-drawer");
  const modals = [...document.querySelectorAll(".modal-backdrop")];
  let returnTo = null;
  const sync = () => {
    const modal = modals.find((m) => m.classList.contains("open"));
    const drawerOpen = drawer.classList.contains("open");
    const top = modal || (drawerOpen ? drawer : null);
    if (top && !shell.inert && !top.contains(document.activeElement)) returnTo = { el: document.activeElement, selector: focusSelector() };
    shell.inert = Boolean(top);
    drawer.inert = !drawerOpen || Boolean(modal);
    if (top && !top.contains(document.activeElement)) top.querySelector("input, button")?.focus();
    if (!top && returnTo) {
      const target = returnTo.el.isConnected ? returnTo.el : returnTo.selector && document.querySelector(returnTo.selector);
      if (target) target.focus({ preventScroll: true });
      returnTo = null;
    }
  };
  const observer = new MutationObserver(sync);
  [drawer, ...modals].forEach((el) => observer.observe(el, { attributes: true, attributeFilter: ["class"] }));
}
