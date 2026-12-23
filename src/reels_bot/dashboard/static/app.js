// reels-bot edit bay. All server data is written with textContent, never as HTML.
"use strict";

const TOKEN = document.querySelector('meta[name="dashboard-token"]').content;
const REFRESH_MS = 30000;
const TOAST_MS = 6000;
const NOTE_PREVIEW_CHARS = 180;
const SCORE_NAMES = ["hook", "clarity", "usefulness", "visual"];
const PLATFORM_NAMES = { youtube: "YouTube", instagram: "Instagram", facebook: "Facebook", tiktok: "TikTok" };
const STATE_LABELS = { queued: "Ready to post", posted: "Posted", rejected: "Rejected", failed: "Failed" };
const SETTLED = ["queued", "posted", "rejected", "failed"];

// Lanes in the order they are shown. "Needs you" holds what waits on a decision.
const LANES = [
  { id: "needs", label: "Needs you", test: (v) => v.state === "queued" || v.state === "failed", urgent: true },
  { id: "progress", label: "In progress", test: (v) => !SETTLED.includes(v.state), hideEmpty: true },
  { id: "posted", label: "Posted", test: (v) => v.state === "posted" },
  { id: "rejected", label: "Rejected", test: (v) => v.state === "rejected" },
  { id: "all", label: "All", test: () => true },
];

const view = { overview: null, videos: [], lane: null, selected: null, stageId: null, stageKey: "", listKey: "" };
let toastTimer = 0;

// ------------------------------------------------------------ helpers
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function button(label, className, onClick) {
  const node = el("button", `btn ${className}`.trim(), label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

function externalLink(label, href) {
  const link = el("a", null, label);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

const platformName = (p) => PLATFORM_NAMES[p] || p;
const capitalize = (text) => PLATFORM_NAMES[text] || `${text[0].toUpperCase()}${text.slice(1)}`;
const stateLabel = (s) => STATE_LABELS[s] || "In progress";
const laneOf = (id) => LANES.find((l) => l.id === id) || LANES[LANES.length - 1];
const platformList = () => view.overview.platforms.map(platformName).join(" and ") || "the platforms";

function setStatus(message, isError = false) {
  const toast = document.getElementById("status");
  toast.textContent = message;
  toast.classList.toggle("toast--error", isError);
  toast.hidden = false;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => { toast.hidden = true; }, isError ? TOAST_MS * 2 : TOAST_MS);
}

async function api(path, method = "GET") {
  const options = { method, headers: {} };
  if (method !== "GET") options.headers["X-Dashboard-Token"] = TOKEN;
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

function when(iso, style = "medium") {
  if (!iso) return "";
  const date = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`);
  return date.toLocaleString(undefined, { dateStyle: style, timeStyle: "short" });
}

function dot(state) {
  return el("span", `dot dot--${SETTLED.includes(state) ? state : "progress"}`);
}

// ------------------------------------------------------------ URL state: #lane=posted&v=15
function readHash() {
  const params = new URLSearchParams(location.hash.slice(1));
  return { lane: params.get("lane"), id: Number(params.get("v")) || null };
}

function writeHash() {
  const params = new URLSearchParams({ lane: view.lane });
  if (view.selected) params.set("v", String(view.selected));
  history.replaceState(null, "", `#${params}`);
}

// ------------------------------------------------------------ top bar
function renderTop() {
  const o = view.overview;
  const mode = document.getElementById("mode");
  mode.replaceChildren(
    o.dry_run ? el("span", "tag tag--dry", "Dry run: the schedule does not post") : el("span", "tag tag--live", "Live: the schedule posts"),
    el("span", "tag", `Posts to ${platformList()}`),
  );

  document.getElementById("pause").hidden = !o.paused;
  document.getElementById("pause-reason").textContent = o.pause_reason;

  const usage = document.getElementById("usage");
  usage.replaceChildren();
  const others = el("dl", "calls");
  for (const row of o.usage) {
    if (row.limit) usage.append(quota(row));
    else {
      const cell = el("div");
      cell.append(el("dt", null, capitalize(row.service)), el("dd", "num", row.calls));
      others.append(cell);
    }
  }
  if (others.childElementCount) usage.append(others);
}

function quota(row) {
  const share = Math.min(1, row.calls / row.limit);
  const wrap = el("div", "quota");
  wrap.title = `${row.service} calls today`;
  const bar = el("div", "quota__bar");
  const fill = el("div", share > 0.8 ? "quota__fill quota__fill--hot" : "quota__fill");
  fill.style.width = `${share * 100}%`;
  bar.append(fill);
  const count = el("span");
  count.append(el("span", "num", row.calls), document.createTextNode(` of ${row.limit}`));
  wrap.append(el("span", null, `${capitalize(row.service)} today`), bar, count);
  return wrap;
}

// ------------------------------------------------------------ lanes and list
function renderLanes() {
  const nav = document.getElementById("lanes");
  nav.replaceChildren();
  for (const lane of LANES) {
    const count = view.videos.filter(lane.test).length;
    if (lane.hideEmpty && !count && view.lane !== lane.id) continue;
    const node = el("button", count && lane.urgent ? "lane lane--urgent" : "lane");
    node.type = "button";
    node.dataset.lane = lane.id;
    node.setAttribute("aria-pressed", String(view.lane === lane.id));
    node.append(el("span", null, lane.label), el("span", "lane__n", count));
    nav.append(node);
  }
}

function laneVideos() {
  return view.videos.filter(laneOf(view.lane).test);
}

function renderList() {
  const list = document.getElementById("list");
  const shown = laneVideos();
  const key = JSON.stringify([view.lane, shown.map((v) => [v.id, v.state, v.title, v.has_video])]);
  if (key === view.listKey) { // unchanged: keep the loaded thumbnails, just move the highlight
    for (const row of list.querySelectorAll(".row")) row.setAttribute("aria-current", String(Number(row.dataset.id) === view.selected));
    return;
  }
  view.listKey = key;
  list.replaceChildren(...shown.map(listRow));
  if (!shown.length) list.append(el("li", "queue__empty", emptyLaneText()));
  list.setAttribute("aria-busy", "false");
}

function emptyLaneText() {
  if (view.lane === "needs") return "Nothing is waiting on you. New videos land here once they pass the quality check.";
  if (view.lane === "posted") return "Nothing posted yet. Post a video from Needs you.";
  return "No videos here.";
}

function listRow(v) {
  const item = el("li");
  const row = el("button", "row");
  row.type = "button";
  row.dataset.id = String(v.id);
  row.setAttribute("aria-current", String(v.id === view.selected));
  const thumb = el("span", v.has_video ? "row__thumb" : "row__thumb row__thumb--none");
  if (v.has_video) {
    const still = el("video");
    still.muted = true;
    still.preload = "metadata";
    still.src = `/media/${v.id}#t=2`;
    still.setAttribute("aria-hidden", "true");
    still.tabIndex = -1;
    thumb.append(still);
  }
  const text = el("span", "row__text");
  const sub = el("span", "row__sub");
  sub.append(dot(v.state), el("span", null, `#${v.id}`), el("span", null, stateLabel(v.state)));
  text.append(el("span", "row__title", v.title), sub);
  row.append(thumb, text);
  row.addEventListener("click", () => select(v.id, true));
  item.append(row);
  return item;
}

// ------------------------------------------------------------ stage
function renderStage(force = false) {
  const stage = document.getElementById("stage");
  const v = view.videos.find((x) => x.id === view.selected);
  if (!v) {
    view.stageId = null;
    view.stageKey = "";
    stage.replaceChildren(el("p", "stage__empty", "Pick a video from the list to watch it here."));
    return;
  }
  const key = JSON.stringify(v);
  const busy = stage.querySelector(".confirm, .kit");
  if (!force && v.id === view.stageId && (key === view.stageKey || busy)) return;

  const sameVideo = v.id === view.stageId && stage.querySelector(".monitor");
  const monitor = sameVideo ? stage.querySelector(".monitor") : buildMonitor(v);
  stage.replaceChildren(monitor, buildSheet(v));
  view.stageId = v.id;
  view.stageKey = key;
}

function buildMonitor(v) {
  const monitor = el("div", v.has_video ? "monitor" : "monitor monitor--empty");
  if (!v.has_video) {
    monitor.append(el("p", "monitor__none", "This video was never rendered, so there is nothing to play."));
    return monitor;
  }
  const video = el("video");
  video.controls = true;
  video.preload = "metadata";
  video.src = `/media/${v.id}`;
  video.setAttribute("aria-label", `Video ${v.id}: ${v.title}`);
  monitor.append(video);
  return monitor;
}

function buildSheet(v) {
  const sheet = el("div", "sheet");
  sheet.append(sheetHead(v));
  const actions = actionsBlock(v);
  if (actions) sheet.append(actions);
  if (v.note && v.state !== "posted") sheet.append(noteBlock(v));
  if (v.posts.length) sheet.append(outletsBlock(v));
  sheet.append(scoresBlock(v));
  if (v.hashtags.length) sheet.append(tagsBlock(v));
  return sheet;
}

function sheetHead(v) {
  const head = el("header", "sheet__head");
  const meta = el("div", "sheet__meta");
  const state = el("span", "state");
  state.append(dot(v.state), document.createTextNode(stateLabel(v.state)));
  meta.append(state, el("span", null, `#${v.id}`), el("span", null, v.format.replaceAll("_", " ")));
  if (v.tools.length) meta.append(el("span", null, v.tools.join(", ")));
  if (v.created_at) meta.append(el("span", null, `Made ${when(v.created_at)}`));
  head.append(meta, el("h2", "sheet__title", v.title));
  if (v.hook) {
    const hook = el("p", "sheet__hook");
    hook.append(document.createTextNode("Opens with "), el("q", null, v.hook));
    head.append(hook);
  }
  return head;
}

// ------------------------------------------------------------ sheet blocks
function actionsBlock(v) {
  const row = el("div", "actions");
  if (v.can_publish) row.append(button(`Post to ${platformList()}`, "btn--post", () => confirmPublish(v, row)));
  if (v.has_video && !v.tiktok_done) row.append(button("Upload to TikTok", "", (e) => tiktokKit(v, e.currentTarget, row)));
  if (v.can_reject) row.append(button("Reject", "btn--quiet", () => confirmReject(v, row)));
  return row.childElementCount ? row : null;
}

function noteBlock(v) {
  const block = el("section", v.state === "rejected" ? "note note--rejected" : "note");
  const heading = v.state === "rejected" ? "Why it was rejected" : "What went wrong";
  const firstLine = plainNote(v.note);
  const short = firstLine.length > NOTE_PREVIEW_CHARS ? `${firstLine.slice(0, NOTE_PREVIEW_CHARS)}…` : firstLine;
  const lead = el("p");
  lead.append(el("strong", null, `${heading}: `), document.createTextNode(short));
  block.append(lead);
  if (short !== v.note) {
    const more = el("details");
    more.append(el("summary", null, "Full message"), el("pre", null, v.note));
    block.append(more);
  }
  return block;
}

// Known failures, said in plain words. Anything else shows its own first line.
function plainNote(note) {
  if (/429|quota/i.test(note) && /gemini/i.test(note)) {
    return "Gemini's free daily limit ran out before the quality check finished. It resets each day; the next produce run picks this video up again.";
  }
  return note.split("\n")[0];
}

function outletsBlock(v) {
  const block = el("section", "block");
  block.append(el("h3", null, "Where it is"));
  const list = el("ul", "outlets");
  for (const post of v.posts) list.append(outletRow(post));
  block.append(list);
  return block;
}

function outletRow(post) {
  const item = el("li", post.status === "posted" ? "outlet" : "outlet outlet--bad");
  item.append(el("span", "outlet__name", platformName(post.platform)));
  if (post.status !== "posted") {
    item.append(el("span", "muted", post.error ? `${post.status}: ${post.error}` : post.status));
    return item;
  }
  if (post.url) item.append(externalLink("Watch", post.url));
  else item.append(el("span", null, "Uploaded by you"));
  if (post.url) item.append(el("span", "muted", post.views === null ? "Views not collected yet" : `${post.views} views`));
  if (post.posted_at) item.append(el("span", "muted", when(post.posted_at)));
  return item;
}

function scoresBlock(v) {
  const block = el("section", "block");
  block.append(el("h3", null, "Quality check"));
  if (!v.scores) {
    block.append(el("p", "muted", "Not scored. The check did not run for this video."));
    return block;
  }
  const gate = view.overview.gate;
  const verdict = v.scores.passed
    ? el("p", "verdict verdict--pass", `Passed with an average of ${v.scores.average.toFixed(1)}`)
    : el("p", "verdict verdict--fail", `Did not pass: needs an average of ${gate.min_avg} and nothing under ${gate.min_single}`);
  const scores = el("div", "scores");
  for (const name of SCORE_NAMES) scores.append(scoreRow(name, v.scores[name], gate.min_single));
  scores.append(scoreRow("Average", v.scores.average, gate.min_avg, true));
  block.append(verdict, scores);
  const reasons = Object.entries(v.scores.reasons || {});
  if (reasons.length) {
    const why = el("details");
    const list = el("dl", "reasons");
    for (const [name, text] of reasons) list.append(el("dt", null, name), el("dd", null, text));
    why.append(el("summary", null, "Why it scored this way"), list);
    block.append(why);
  }
  return block;
}

function scoreRow(name, value, passMark, isAverage = false) {
  const row = el("div", isAverage ? "score score--avg" : "score");
  const track = el("div", "score__track");
  const fill = el("div", value < passMark ? "score__fill score__fill--low" : "score__fill");
  fill.style.width = `${value * 10}%`;
  const line = el("div", "score__pass");
  line.style.left = `${passMark * 10}%`;
  line.title = `Pass mark ${passMark}`;
  track.append(fill, line);
  row.append(el("span", "score__name", capitalize(name)), track, el("span", "score__value", value.toFixed(1)));
  return row;
}

function tagsBlock(v) {
  const block = el("section", "block");
  block.append(el("h3", null, "Hashtags"));
  const list = el("ul", "tags");
  for (const tag of v.hashtags) list.append(el("li", null, tag));
  block.append(list);
  return block;
}

// ------------------------------------------------------------ actions
function confirmPanel(row, { danger, lines, confirmLabel, onConfirm }) {
  const panel = el("div", danger ? "confirm confirm--danger" : "confirm");
  for (const line of lines) panel.append(line);
  const buttons = el("div", "actions");
  const go = button(confirmLabel, danger ? "btn--danger" : "btn--post", () => onConfirm(go));
  const cancel = button("Cancel", "btn--quiet", () => panel.replaceWith(row));
  buttons.append(go, cancel);
  panel.append(buttons);
  row.replaceWith(panel);
  go.focus();
}

function confirmPublish(v, row) {
  const lines = [el("p", null, `This posts the video publicly on ${platformList()} right now.`)];
  if (!v.scores) lines.push(el("p", "confirm__warn", "It has not been through the quality check."));
  else if (!v.scores.passed) lines.push(el("p", "confirm__warn", "It did not pass the quality check."));
  confirmPanel(row, { danger: false, lines, confirmLabel: "Post now", onConfirm: (go) => publishVideo(v, go) });
}

function confirmReject(v, row) {
  const lines = [el("p", null, "The bot will never post this video. You can't undo this here.")];
  confirmPanel(row, { danger: true, lines, confirmLabel: "Reject video", onConfirm: (go) => rejectVideo(v, go) });
}

async function publishVideo(v, go) {
  go.disabled = true;
  go.textContent = "Posting…";
  setStatus(`Posting #${v.id}. Uploads can take a few minutes.`);
  try {
    const result = await api(`/api/videos/${v.id}/publish`, "POST");
    const summary = Object.entries(result.results).map(([p, s]) => `${platformName(p)} ${s}`).join(", ");
    setStatus(`Posted #${v.id}: ${summary}.`);
  } catch (error) {
    setStatus(`#${v.id} was not posted: ${error.message}`, true);
  }
  await refresh(true);
}

async function rejectVideo(v, go) {
  go.disabled = true;
  try {
    await api(`/api/videos/${v.id}/reject`, "POST");
    setStatus(`Rejected #${v.id}.`);
  } catch (error) {
    setStatus(`Could not reject #${v.id}: ${error.message}`, true);
  }
  await refresh(true);
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

async function tiktokKit(v, trigger, row) {
  trigger.disabled = true;
  let kit;
  try {
    kit = await api(`/api/videos/${v.id}/tiktok`, "POST");
  } catch (error) {
    setStatus(`Could not prepare the TikTok upload for #${v.id}: ${error.message}`, true);
    trigger.disabled = false;
    return;
  }
  const copied = await copyText(kit.caption);
  document.querySelector(".kit")?.remove();
  row.after(kitPanel(v, kit, copied));
  trigger.disabled = false;
  setStatus(copied ? "Caption copied. The video's folder is open." : "The video's folder is open. Copy the caption from the panel.");
}

function kitPanel(v, kit, copied) {
  const panel = el("section", "kit");
  panel.setAttribute("aria-label", "Upload to TikTok");
  const first = el("li");
  first.append(externalLink("Open TikTok Studio", kit.upload_url), document.createTextNode(" and drag in final.mp4 from the folder that just opened."));
  const steps = el("ol");
  steps.append(
    first,
    el("li", null, copied ? "Paste the caption. It is already copied." : "Copy the caption below and paste it."),
    el("li", null, "In the settings, turn on “AI-generated content”: the voice is synthetic."),
    el("li", null, "Post it, then mark it as posted here."),
  );
  const caption = el("textarea", null, kit.caption);
  caption.readOnly = true;
  caption.rows = 4;
  caption.setAttribute("aria-label", "TikTok caption");
  const buttons = el("div", "actions");
  buttons.append(
    button("Mark as posted on TikTok", "", (e) => markTikTokDone(v, e.currentTarget)),
    button("Copy caption", "btn--quiet", async () => setStatus(await copyText(kit.caption) ? "Caption copied." : "Copy failed. Select the caption and press Ctrl+C.")),
    button("Close", "btn--quiet", () => panel.remove()),
  );
  panel.append(el("h3", null, "Upload to TikTok"), steps, caption, buttons);
  return panel;
}

async function markTikTokDone(v, trigger) {
  trigger.disabled = true;
  try {
    await api(`/api/videos/${v.id}/tiktok/done`, "POST");
    setStatus(`Marked #${v.id} as posted on TikTok.`);
  } catch (error) {
    setStatus(`Could not mark #${v.id}: ${error.message}`, true);
  }
  await refresh(true);
}

async function resumePosting() {
  try {
    view.overview = await api("/api/resume", "POST");
    renderTop();
    setStatus("Posting resumed.");
  } catch (error) {
    setStatus(`Could not resume: ${error.message}`, true);
  }
}

// ------------------------------------------------------------ selection
function select(id, focusStage = false) {
  view.selected = id;
  writeHash();
  for (const row of document.querySelectorAll(".row")) {
    row.setAttribute("aria-current", String(Number(row.dataset.id) === id));
  }
  renderStage();
  if (focusStage && window.matchMedia("(max-width: 900px)").matches) {
    document.getElementById("stage").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function chooseLane(id) {
  view.lane = id;
  const shown = laneVideos();
  if (!shown.some((v) => v.id === view.selected)) view.selected = shown[0]?.id ?? null;
  writeHash();
  renderLanes();
  renderList();
  renderStage();
}

function step(delta) {
  const shown = laneVideos();
  if (!shown.length) return;
  const at = shown.findIndex((v) => v.id === view.selected);
  const next = shown[Math.max(0, Math.min(shown.length - 1, at + delta))];
  select(next.id);
  document.querySelector(`.row[data-id="${next.id}"]`)?.focus();
}

function pickInitialView() {
  const { lane, id } = readHash();
  if (lane && LANES.some((l) => l.id === lane)) view.lane = lane;
  else if (view.videos.some(laneOf("needs").test)) view.lane = "needs";
  else if (view.videos.some(laneOf("posted").test)) view.lane = "posted";
  else view.lane = "all";
  const shown = laneVideos();
  view.selected = shown.some((v) => v.id === id) ? id : shown[0]?.id ?? null;
  writeHash();
}

// ------------------------------------------------------------ boot
async function refresh(force = false) {
  try {
    [view.overview, view.videos] = await Promise.all([api("/api/overview"), api("/api/videos")]);
  } catch (error) {
    setStatus(`Could not load the dashboard: ${error.message}. Is reels-bot dashboard still running?`, true);
    return;
  }
  if (view.lane === null) pickInitialView();
  if (!view.videos.some((v) => v.id === view.selected)) view.selected = laneVideos()[0]?.id ?? null;
  renderTop();
  renderLanes();
  renderList();
  renderStage(force);
}

document.getElementById("lanes").addEventListener("click", (event) => {
  const lane = event.target.closest("button[data-lane]");
  if (lane) chooseLane(lane.dataset.lane);
});
document.getElementById("resume").addEventListener("click", resumePosting);
document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.target.closest("input, textarea, video, select")) return;
  if (event.key === "ArrowDown" || event.key === "j") { event.preventDefault(); step(1); }
  if (event.key === "ArrowUp" || event.key === "k") { event.preventDefault(); step(-1); }
});
window.setInterval(() => { if (document.visibilityState === "visible") refresh(); }, REFRESH_MS);
refresh();
