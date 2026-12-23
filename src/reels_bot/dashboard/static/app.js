// reels-bot desk. All server data is written with textContent, never as HTML.
"use strict";

const TOKEN = document.querySelector('meta[name="dashboard-token"]').content;
const STATE_LABELS = {
  idea_selected: "Idea", scripted: "Scripted", recorded: "Recorded", voiced: "Voiced",
  broll_ready: "B-roll", rendered: "Rendered", checked: "Checked", queued: "Queued",
  posted: "Posted", rejected: "Rejected", failed: "Failed",
};
const PLATFORM_NAMES = { youtube: "YouTube", instagram: "Instagram", facebook: "Facebook", tiktok: "TikTok" };
const platformName = (p) => PLATFORM_NAMES[p] || p;
const COUNTED = ["queued", "posted", "rejected", "failed"];
const FILTERS = {
  all: () => true,
  ready: (v) => v.state === "queued",
  posted: (v) => v.state === "posted",
  rejected: (v) => v.state === "rejected",
  failed: (v) => v.state === "failed",
};

let overview = null;
let videos = [];
let filter = "all";

// ------------------------------------------------------------ helpers
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function setStatus(message, isError = false) {
  const status = document.getElementById("status");
  status.textContent = message;
  status.classList.toggle("status--error", isError);
}

async function api(path, method = "GET") {
  const options = { method, headers: {} };
  if (method !== "GET") options.headers["X-Dashboard-Token"] = TOKEN;
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

function when(iso) {
  if (!iso) return "";
  const date = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`);
  return date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// ------------------------------------------------------------ overview
function renderOverview() {
  const mode = document.getElementById("mode");
  mode.replaceChildren();
  mode.append(overview.dry_run
    ? el("span", "chip chip--dry", "Dry run: automation does not post")
    : el("span", "chip chip--live", "Live: automation posts"));
  mode.append(el("span", "chip", `Pass mark ${overview.gate.min_avg}`));
  for (const platform of overview.platforms) mode.append(el("span", "chip", platformName(platform)));

  const pause = document.getElementById("pause");
  pause.hidden = !overview.paused;
  document.getElementById("pause-reason").textContent = overview.pause_reason;

  const counts = document.getElementById("counts");
  counts.replaceChildren();
  const inProgress = Object.entries(overview.counts)
    .filter(([state]) => !COUNTED.includes(state))
    .reduce((sum, [, n]) => sum + n, 0);
  for (const [label, value] of [
    ["Queued", overview.counts.queued], ["Posted", overview.counts.posted],
    ["In progress", inProgress], ["Failed", overview.counts.failed], ["Rejected", overview.counts.rejected],
  ]) {
    const cell = el("div");
    cell.append(el("dt", null, label), el("dd", null, value ?? 0));
    counts.append(cell);
  }

  const usage = document.getElementById("usage");
  usage.replaceChildren(el("p", "eyebrow", "API calls today"));
  for (const row of overview.usage) {
    const meter = el("div", "meter");
    const label = el("div", "meter__label");
    const limit = row.limit ? ` / ${row.limit}` : "";
    label.append(el("span", null, row.service), el("b", null, `${row.calls}${limit}`));
    meter.append(label);
    if (row.limit) {
      const share = Math.min(1, row.calls / row.limit);
      const bar = el("div", "meter__bar");
      const fill = el("div", share > 0.8 ? "meter__fill meter__fill--hot" : "meter__fill");
      fill.style.width = `${share * 100}%`;
      bar.append(fill);
      meter.append(bar);
    }
    usage.append(meter);
  }
}

// ------------------------------------------------------------ cards
function scoreRow(name, value, passMark, isAverage = false) {
  const row = el("div", isAverage ? "score score--avg" : "score");
  const track = el("div", "score__track");
  const fill = el("div", value < passMark ? "score__fill score__fill--low" : "score__fill");
  fill.style.width = `${value * 10}%`;
  const line = el("div", "score__pass");
  line.style.left = `${passMark * 10}%`;
  line.title = `pass mark ${passMark}`;
  track.append(fill, line);
  row.append(el("span", "score__name", name), track, el("span", "score__value", value.toFixed(1)));
  return row;
}

function renderScores(container, v) {
  if (!v.scores) {
    container.append(el("p", "scores__none", "Not scored yet"));
    return;
  }
  const gate = overview.gate;
  for (const name of ["hook", "clarity", "usefulness", "visual"]) {
    container.append(scoreRow(name, v.scores[name], gate.min_single));
  }
  container.append(scoreRow("average", v.scores.average, gate.min_avg, true));
}

function renderCard(v) {
  const node = document.getElementById("card").content.firstElementChild.cloneNode(true);
  if (v.state === "posted") node.classList.add("card--posted");
  if (v.state === "queued") node.classList.add("card--ready");

  const media = node.querySelector(".card__media");
  if (v.has_video) {
    const video = el("video");
    video.controls = true;
    video.preload = "metadata";
    video.src = `/media/${v.id}`;
    video.setAttribute("aria-label", `Video ${v.id}: ${v.title}`);
    media.append(video);
  } else {
    media.append(el("p", null, "No rendered file"));
  }

  const badge = node.querySelector(".badge");
  badge.textContent = STATE_LABELS[v.state] || v.state;
  badge.classList.add(`badge--${v.state}`);
  node.querySelector(".card__id").textContent = `#${v.id}`;
  node.querySelector(".card__format").textContent = v.format.replaceAll("_", " ");
  node.querySelector(".card__title").textContent = v.title;
  node.querySelector(".card__tools").textContent = v.tools.join(" · ");
  node.querySelector(".card__tags").textContent = v.hashtags.join(" ");
  node.querySelector(".card__note").textContent = v.state === "posted" ? "" : v.note;
  renderScores(node.querySelector(".scores"), v);

  const posts = node.querySelector(".card__posts");
  for (const post of v.posts) {
    const item = el("li");
    if (post.status === "posted" && post.url) {
      const link = el("a", null, `${platformName(post.platform)} ↗`);
      link.href = post.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      item.append(link);
      const views = post.views === null ? "views not collected yet" : `${post.views} views`;
      item.append(document.createTextNode(` · ${views} · ${when(post.posted_at)}`));
    } else if (post.status === "posted") {
      item.append(el("strong", "card__done", `${platformName(post.platform)} ✓`));
      item.append(document.createTextNode(` · uploaded by you · ${when(post.posted_at)}`));
    } else {
      item.textContent = `${platformName(post.platform)}: ${post.status}${post.error ? ` (${post.error})` : ""}`;
    }
    posts.append(item);
  }

  const reasons = node.querySelector(".reasons");
  const why = node.querySelector(".card__why");
  if (v.scores && v.scores.reasons) {
    for (const [name, text] of Object.entries(v.scores.reasons)) {
      reasons.append(el("dt", null, name), el("dd", null, text));
    }
  } else {
    why.remove();
  }

  const actions = node.querySelector(".card__actions");
  if (v.can_publish) {
    const publish = el("button", "btn btn--publish", `Post to ${overview.platforms.map(platformName).join(" + ") || "platforms"}`);
    publish.type = "button";
    publish.addEventListener("click", () => publishVideo(v, publish));
    actions.append(publish);
  }
  if (v.has_video && !v.tiktok_done) {
    const tiktok = el("button", "btn btn--ghost", "TikTok");
    tiktok.type = "button";
    tiktok.addEventListener("click", () => tiktokKit(v, tiktok, node));
    actions.append(tiktok);
  }
  if (v.can_reject) {
    const reject = el("button", "btn btn--ghost", "Reject");
    reject.type = "button";
    reject.addEventListener("click", () => rejectVideo(v, reject));
    actions.append(reject);
  }
  return node;
}

function renderGrid() {
  const grid = document.getElementById("grid");
  const shown = videos.filter(FILTERS[filter]);
  grid.replaceChildren(...shown.map(renderCard));
  if (!shown.length) grid.append(el("p", "status", "Nothing here."));
  grid.setAttribute("aria-busy", "false");
}

// ------------------------------------------------------------ actions
async function publishVideo(v, button) {
  const failedGate = v.scores && !v.scores.passed ? "\n\nIt did NOT pass the quality check." : "";
  const question = `Post "${v.title}" to ${overview.platforms.map(platformName).join(", ")} now?\n\nIt goes up public.${failedGate}`;
  if (!window.confirm(question)) return;
  button.disabled = true;
  button.textContent = "Uploading…";
  setStatus(`Uploading video #${v.id}. This can take a few minutes.`);
  try {
    const result = await api(`/api/videos/${v.id}/publish`, "POST");
    const summary = Object.entries(result.results).map(([p, s]) => `${platformName(p)}: ${s}`).join(", ");
    setStatus(`Video #${v.id}: ${summary}`);
  } catch (error) {
    setStatus(`Video #${v.id} not posted: ${error.message}`, true);
  }
  await refresh();
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

async function tiktokKit(v, button, card) {
  button.disabled = true;
  let kit;
  try {
    kit = await api(`/api/videos/${v.id}/tiktok`, "POST");
  } catch (error) {
    setStatus(`TikTok kit for #${v.id} failed: ${error.message}`, true);
    button.disabled = false;
    return;
  }
  const copied = await copyText(kit.caption);
  card.querySelector(".kit")?.remove();
  const panel = el("section", "kit");
  panel.setAttribute("aria-label", "Upload to TikTok");
  panel.append(el("p", "kit__title", "Upload to TikTok"));
  const steps = el("ol", "kit__steps");
  const open = el("a", null, "Open TikTok Studio ↗");
  open.href = kit.upload_url;
  open.target = "_blank";
  open.rel = "noopener noreferrer";
  const first = el("li");
  first.append(open, document.createTextNode(" and drag in the selected final.mp4 from the folder that just opened."));
  steps.append(
    first,
    el("li", null, copied ? "Paste the caption (already copied)." : "Copy the caption below and paste it."),
    el("li", null, "In settings, turn on “AI-generated content”: the voice is synthetic."),
    el("li", null, "Post, then mark it done here."),
  );
  const caption = el("textarea", "kit__caption", kit.caption);
  caption.readOnly = true;
  caption.rows = 4;
  caption.setAttribute("aria-label", "TikTok caption");
  const row = el("div", "kit__actions");
  const again = el("button", "btn btn--ghost", "Copy caption");
  again.type = "button";
  again.addEventListener("click", async () => setStatus(await copyText(kit.caption) ? "Caption copied." : "Copy failed: select the text and press Ctrl+C.", false));
  const done = el("button", "btn", "Mark as posted on TikTok");
  done.type = "button";
  done.addEventListener("click", () => markTikTokDone(v, done));
  row.append(again, done);
  panel.append(steps, caption, row);
  card.querySelector(".card__body").append(panel);
  button.disabled = false;
  setStatus(copied ? `Caption for #${v.id} copied. The file's folder is open.` : `The file's folder is open. Copy the caption from the card.`);
}

async function markTikTokDone(v, button) {
  button.disabled = true;
  try {
    await api(`/api/videos/${v.id}/tiktok/done`, "POST");
    setStatus(`Video #${v.id} marked as posted on TikTok.`);
  } catch (error) {
    setStatus(`Could not mark #${v.id}: ${error.message}`, true);
  }
  await refresh();
}

async function rejectVideo(v, button) {
  if (!window.confirm(`Reject "${v.title}"? The bot will not post it.`)) return;
  button.disabled = true;
  try {
    await api(`/api/videos/${v.id}/reject`, "POST");
    setStatus(`Video #${v.id} rejected.`);
  } catch (error) {
    setStatus(`Could not reject #${v.id}: ${error.message}`, true);
  }
  await refresh();
}

async function resumePosting() {
  try {
    overview = await api("/api/resume", "POST");
    renderOverview();
    setStatus("Posting resumed.");
  } catch (error) {
    setStatus(`Could not resume: ${error.message}`, true);
  }
}

// ------------------------------------------------------------ boot
async function refresh() {
  try {
    [overview, videos] = await Promise.all([api("/api/overview"), api("/api/videos")]);
    renderOverview();
    renderGrid();
  } catch (error) {
    setStatus(`Could not load the dashboard: ${error.message}`, true);
  }
}

document.getElementById("filters").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-filter]");
  if (!button) return;
  filter = button.dataset.filter;
  for (const b of document.querySelectorAll("#filters button")) {
    b.setAttribute("aria-pressed", String(b === button));
  }
  renderGrid();
});
document.getElementById("resume").addEventListener("click", resumePosting);
refresh();
