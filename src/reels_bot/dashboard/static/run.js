// Run view: start the jobs the schedule normally runs, and watch their output.
"use strict";

const JOB_POLL_FAST_MS = 2000;
const JOB_POLL_SLOW_MS = 15000;
const JOBS = [
  {
    kind: "produce",
    label: "Make videos",
    help: "Finds a tool, writes the script, records the site, adds the voice, renders and checks each video. Several minutes per video.",
    count: true,
  },
  { kind: "publish-due", label: "Post what's due", help: "Posts the next queued video whose time slot has passed. The schedule does this every 30 minutes." },
  { kind: "collect-stats", label: "Collect stats", help: "Fetches views for videos posted 48 hours and 7 days ago." },
  { kind: "cleanup", label: "Clean up old files", help: "Deletes the work folders of videos posted more than 7 days ago." },
];

const runState = { jobs: [], timer: 0, rows: new Map(), built: false };

function buildRunView() {
  const root = document.getElementById("run");
  const start = section("Run a job now", "These are the same jobs the schedule runs. Each one runs on its own; you can keep using the dashboard.");
  const list = el("div", "jobs");
  for (const job of JOBS) list.append(jobStarter(job));
  start.append(list);
  const recent = section("Recent runs");
  const runs = el("ul", "runs");
  runs.id = "runs";
  recent.append(runs);
  root.replaceChildren(start, recent);
  runState.built = true;
}

function jobStarter(job) {
  const row = el("div", "job");
  const text = el("div", "job__text");
  text.append(el("h3", null, job.label), el("p", "muted", job.help));
  const controls = el("div", "job__controls");
  let count = null;
  if (job.count) {
    const label = el("label", "field field--inline");
    count = el("input");
    count.type = "number";
    count.min = "1";
    count.max = "5";
    count.value = "1";
    count.id = "produce-count";
    label.append(el("span", null, "How many"), count);
    controls.append(label);
  }
  const go = button(job.label, "", () => startJob(job, count, go));
  go.dataset.kind = job.kind;
  controls.append(go);
  row.append(text, controls);
  return row;
}

async function startJob(job, countInput, go) {
  const body = countInput ? { count: Number(countInput.value) } : {};
  go.disabled = true;
  try {
    runState.jobs = await api(`/api/jobs/${job.kind}`, "POST", body);
    setStatus(`${job.label} started.`);
  } catch (error) {
    setStatus(`${job.label} did not start: ${error.message}`, true);
  }
  renderRuns();
  scheduleJobPoll();
}

function jobStatus(job) {
  if (job.running) return { text: "Running", cls: "run__state--running" };
  if (job.stopped) return { text: "Stopped", cls: "run__state--stopped" };
  if (job.exit_code === 0) return { text: "Finished", cls: "run__state--ok" };
  return { text: `Failed (code ${job.exit_code})`, cls: "run__state--failed" };
}

function runRow(job) {
  const item = el("li", "run");
  const head = el("div", "run__head");
  const title = el("span", "run__title", job.detail ? `${job.label}: ${job.detail}` : job.label);
  const state = el("span", "run__state");
  const started = el("span", "muted");
  const stop = button("Stop", "btn--quiet", () => stopJob(job.id, stop));
  head.append(title, state, started, stop);
  const log = el("details", "run__log");
  const pre = el("pre");
  log.append(el("summary", null, "Output"), pre);
  log.open = job.running;
  item.append(head, log);
  return { item, state, started, stop, pre, log };
}

function updateRunRow(row, job) {
  const status = jobStatus(job);
  row.state.textContent = status.text;
  row.state.className = `run__state ${status.cls}`;
  row.started.textContent = `Started ${when(job.started_at)}`;
  row.stop.hidden = !job.running;
  const atBottom = row.pre.scrollTop + row.pre.clientHeight >= row.pre.scrollHeight - 8;
  if (row.pre.textContent !== job.log) {
    row.pre.textContent = job.log || "No output yet.";
    if (atBottom) row.pre.scrollTop = row.pre.scrollHeight;
  }
}

function renderRuns() {
  const list = document.getElementById("runs");
  if (!list) return;
  if (!runState.jobs.length) {
    list.replaceChildren(el("li", "muted", "Nothing has run from the dashboard yet. Scheduled runs write to data/logs."));
    runState.rows.clear();
    return;
  }
  const items = runState.jobs.map((job) => {
    let row = runState.rows.get(job.id);
    if (!row) {
      row = runRow(job);
      runState.rows.set(job.id, row);
    }
    updateRunRow(row, job);
    return row.item;
  });
  list.replaceChildren(...items);
  const running = new Set(runState.jobs.filter((j) => j.running).map((j) => j.kind));
  for (const go of document.querySelectorAll(".job button[data-kind]")) go.disabled = running.has(go.dataset.kind);
}

async function stopJob(id, stop) {
  stop.disabled = true;
  try {
    runState.jobs = await api(`/api/job-stop/${id}`, "POST");
    setStatus("Job stopped.");
  } catch (error) {
    setStatus(`Could not stop the job: ${error.message}`, true);
  }
  renderRuns();
}

async function pollJobs() {
  try {
    runState.jobs = await api("/api/jobs");
  } catch (error) {
    setStatus(`Could not read the jobs: ${error.message}`, true);
  }
  renderRuns();
  scheduleJobPoll();
}

function scheduleJobPoll() {
  window.clearTimeout(runState.timer);
  if (currentView !== "run") return;
  const busy = runState.jobs.some((j) => j.running);
  runState.timer = window.setTimeout(pollJobs, busy ? JOB_POLL_FAST_MS : JOB_POLL_SLOW_MS);
}

VIEWS.run = {
  enter: () => {
    if (!runState.built) buildRunView();
    setHash({});
    pollJobs();
  },
  leave: () => window.clearTimeout(runState.timer),
};
