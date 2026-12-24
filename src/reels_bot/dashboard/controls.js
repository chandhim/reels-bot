/* Controls that steer the process: per-video actions, script editing, the posting queue, ideas and settings.
   Loaded before the main script in ui.html; uses its globals (state, $, esc, api, toast, ...) when called.
   Every button carries data-ctl="<action>" and is handled by one listener, so redrawn views need no rebinding. */

const FORMAT_LABELS = {
  tool_spotlight: "Spotlight",
  hidden_feature: "Hidden feature",
  three_tools: "3 tools",
  tool_vs_tool: "Tool vs tool",
};
const CHOICE_LABELS = { ...FORMAT_LABELS, hackernews: "Hacker News", producthunt: "Product Hunt", github: "GitHub", none: "Nowhere", telegram: "Telegram", email: "Email" };

function voiceLabel(id) {
  const name = id.slice(3);
  return `${name.charAt(0).toUpperCase()}${name.slice(1)} (${id[1] === "m" ? "male" : "female"})`;
}

function choiceLabel(setting, value) {
  return setting.path === "voice.voices" ? voiceLabel(value) : CHOICE_LABELS[value] || value;
}

async function loadSettings() {
  state.settingsInfo = await api("/api/settings");
}

/* Send one action, say what happened, and redraw. Returns the reply, or null when it was refused. */
async function act(route, body) {
  try {
    const res = await api(route, { method: "POST", body: JSON.stringify(body) });
    toast(res.message, "success");
    state.jobDockDismissedId = null;
    state.drawerStamp = null;
    await loadCore();
    await pollJobs();
    return res;
  } catch (err) {
    toast(err.message, "error");
    return null;
  }
}

function toLocalInput(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

/* ---------------------------------------------------------- posting queue */

function queueHtml() {
  const list = state.videos
    .filter((v) => v.state === "queued")
    .sort((a, b) => String(a.slot_at || "~").localeCompare(String(b.slot_at || "~")));
  if (!list.length) return "";
  const { require_approval: ask, dry_run: dry, paused } = state.overview.system;
  const note = paused ? "Publishing is paused, so nothing will go out."
    : dry ? "Dry Run is on, so nothing will be uploaded."
    : ask ? "Only approved videos go out at their time."
    : "Each video goes out at its time.";
  return `
    <section class="card ctl-queue" aria-labelledby="queue-title">
      <div class="card-header">
        <div>
          <h2 class="card-title" id="queue-title">Posting queue (${list.length})</h2>
          <div class="card-sub">${note} Times are in your local time.</div>
        </div>
      </div>
      ${list.map((v) => `
        <div class="attention-row">
          <div class="attention-text">
            <button class="link-btn" data-open-video="${v.id}">#${v.id} ${esc(v.idea_name)}</button>
            <div class="faint">${v.slot_at ? fmtTime(v.slot_at) : "No time set"} · ${esc(FORMAT_LABELS[v.format] || v.format)}</div>
          </div>
          <div class="ctl-row">
            ${v.approved ? `<span class="status-chip chip-green">Approved</span>` : ask ? `<span class="status-chip chip-amber">Needs your OK</span>` : ""}
            ${ask ? `<button class="btn btn-sm" data-ctl="approve" data-id="${v.id}" data-on="${!v.approved}">${v.approved ? "Undo approval" : "Approve"}</button>` : ""}
            <button class="btn btn-sm" data-ctl="discard" data-id="${v.id}">Remove</button>
          </div>
        </div>`).join("")}
    </section>`;
}

/* ---------------------------------------------------------- video controls */

function queuedControls(d) {
  const { require_approval: ask, dry_run: dry, paused } = state.overview.system;
  const blocked = dry ? "Dry Run is on. Switch to Live in System & Safety to post." : paused ? "Publishing is paused." : "";
  return `
    <div class="ctl-line">
      <label for="ctl-slot">Posting time <span class="faint">(your local time)</span></label>
      <div class="ctl-row">
        <input class="input" type="datetime-local" id="ctl-slot" value="${toLocalInput(d.slot_at)}" />
        <button class="btn btn-sm" data-ctl="slot" data-id="${d.id}">Change time</button>
      </div>
    </div>
    <div class="ctl-row">
      ${ask ? `<button class="btn btn-sm ${d.control.approved ? "" : "btn-success"}" data-ctl="approve" data-id="${d.id}" data-on="${!d.control.approved}">${d.control.approved ? "Undo approval" : "Approve for posting"}</button>` : ""}
      <button class="btn btn-sm btn-primary" data-ctl="publish" data-id="${d.id}" ${blocked ? "disabled" : ""}>Post now</button>
      ${blocked ? `<span class="faint">${blocked}</span>` : ""}
    </div>`;
}

function rebuildControls(d) {
  const steps = d.control.steps;
  const voices = (state.settingsInfo && state.settingsInfo.voices) || [];
  const first = steps.find((s) => s.ready && s.key === "render") || steps[0];
  return `
    <details class="ctl-rebuild">
      <summary>Rebuild from a step</summary>
      <div class="ctl-grid">
        <div>
          <label for="ctl-step">Start again at</label>
          <select class="select" id="ctl-step">
            ${steps.map((s) => `<option value="${s.key}" ${s.ready ? "" : "disabled"} ${s === first ? "selected" : ""}>${esc(s.label)}${s.ready ? "" : " - files missing"}</option>`).join("")}
          </select>
        </div>
        <div id="ctl-voice-box">
          <label for="ctl-voice">Voice</label>
          <select class="select" id="ctl-voice">
            <option value="">${d.voice ? `Keep ${esc(voiceLabel(d.voice))}` : "Next in turn"}</option>
            ${voices.filter((v) => v !== d.voice).map((v) => `<option value="${esc(v)}">${esc(voiceLabel(v))}</option>`).join("")}
          </select>
        </div>
      </div>
      <div id="ctl-note-box">
        <label for="ctl-note">What should the new script do differently? <span class="faint">(optional)</span></label>
        <textarea class="input" id="ctl-note" rows="2" maxlength="1000"></textarea>
      </div>
      <div class="ctl-row">
        <button class="btn btn-sm btn-primary" data-ctl="rebuild" data-id="${d.id}">Rebuild</button>
        <span class="faint">Everything from that step on is made again. This takes several minutes.</span>
      </div>
    </details>`;
}

function controlsHtml(d) {
  const c = d.control;
  if (!c || !c.editable) return "";
  return `
    <section class="ctl-panel" aria-label="Controls">
      ${c.discarded ? `<p class="muted">${esc(d.reject_reason)}. The bot leaves this video alone.</p>` : ""}
      ${c.queued ? queuedControls(d) : ""}
      ${c.can_queue ? `
        <div class="ctl-row">
          <button class="btn btn-sm btn-success" data-ctl="queue" data-id="${d.id}">${c.discarded ? "Put it in the queue" : "Use it anyway"}</button>
          <span class="faint">Queues this video as it is, whatever its score.</span>
        </div>` : ""}
      ${rebuildControls(d)}
      ${c.discarded ? "" : `
        <div class="ctl-row">
          <button class="btn btn-sm btn-danger" data-ctl="discard" data-id="${d.id}">Remove video</button>
          <span class="faint">Takes it out of the process. Files are kept for 7 days.</span>
        </div>`}
    </section>`;
}

/* A new voice only makes sense up to the voice step, and a note only for a new script. */
function syncRebuildFields() {
  const step = $("ctl-step");
  if (!step) return;
  $("ctl-voice-box").hidden = !["script", "record", "voice"].includes(step.value);
  $("ctl-note-box").hidden = step.value !== "script";
}

/* ------------------------------------------------------------ script editor */

const SCRIPT_FIELDS = [
  ["title", "Title", "Up to 70 characters", 1],
  ["hook", "Hook", "First spoken line, up to 12 words", 2],
];
const SCRIPT_END_FIELDS = [
  ["cta", "Closing line", "Last spoken line", 2],
  ["thumbnail_text", "Thumbnail words", "Up to 6 words on the cover image", 1],
  ["caption", "Caption", "Post text, up to 300 characters", 3],
  ["hashtags", "Hashtags", "3 to 5, separated by commas", 1],
  ["broll_queries", "Stock clip searches", "Exactly 2, separated by commas", 1],
];
const POINT_FIELDS = [
  ["on_screen_text", "On-screen text", "Up to 6 words", 1],
  ["narration", "Spoken words", "", 3],
  ["scroll_target", "Show this part of the page", "Text copied exactly from the website", 1],
];

const PRODUCT_FIELDS = [
  ["name", "Product name", "", 1],
  ["summary", "What it is", "Up to 14 words, said after the name", 1],
];

function asText(value) {
  return Array.isArray(value) ? value.join(", ") : value || "";
}

function scriptField(id, value, [, label, hint, rows]) {
  const area = rows > 1
    ? `<textarea class="input" id="${id}" rows="${rows}">${esc(value)}</textarea>`
    : `<input class="input" id="${id}" value="${esc(value)}" />`;
  return `<div class="ctl-line"><label for="${id}">${label}${hint ? ` <span class="faint">${hint}</span>` : ""}</label>${area}</div>`;
}

function scriptFormHtml(d) {
  const draft = state.scriptDraft.values;
  const field = (def) => scriptField(`sf-${def[0]}`, asText(draft[def[0]]), def);
  return `
    <form id="script-form" onsubmit="return false">
      ${SCRIPT_FIELDS.map(field).join("")}
      ${draft.points.map((p, i) => `
        <fieldset class="ctl-point"><legend>Point ${i + 1}</legend>
          ${POINT_FIELDS.map((def) => scriptField(`sf-${i}-${def[0]}`, p[def[0]] || "", def)).join("")}
        </fieldset>`).join("")}
      ${(draft.products || []).map((p, i) => `
        <fieldset class="ctl-point"><legend>Introduced at the end</legend>
          ${PRODUCT_FIELDS.map((def) => scriptField(`sf-product-${i}-${def[0]}`, p[def[0]] || "", def)).join("")}
        </fieldset>`).join("")}
      ${SCRIPT_END_FIELDS.map(field).join("")}
      <p class="faint">Only the steps your changes affect are made again. The caption and title can change without a rebuild. Your words are not fact-checked.</p>
      <div class="ctl-row">
        <button type="button" class="btn btn-primary btn-sm" data-ctl="script-save" data-id="${d.id}" data-rebuild="true">Save and rebuild</button>
        <button type="button" class="btn btn-sm" data-ctl="script-save" data-id="${d.id}" data-rebuild="false">Save only</button>
        <button type="button" class="btn btn-sm" data-ctl="script-cancel">Cancel</button>
      </div>
    </form>`;
}

function readScriptForm() {
  const list = (id) => $(id).value.split(",").map((s) => s.trim()).filter(Boolean);
  const flat = [...SCRIPT_FIELDS, ...SCRIPT_END_FIELDS].map(([key]) => [
    key,
    ["hashtags", "broll_queries"].includes(key) ? list(`sf-${key}`) : $(`sf-${key}`).value.trim(),
  ]);
  const points = state.scriptDraft.values.points.map((p, i) => ({
    ...p,
    ...Object.fromEntries(POINT_FIELDS.map(([key]) => [key, $(`sf-${i}-${key}`).value.trim()])),
  }));
  const products = (state.scriptDraft.values.products || []).map((_, i) =>
    Object.fromEntries(PRODUCT_FIELDS.map(([key]) => [key, $(`sf-product-${i}-${key}`).value.trim()])));
  return { ...Object.fromEntries(flat), points, products };
}

function editingScript(videoId) {
  return Boolean(state.scriptDraft && state.scriptDraft.videoId === videoId);
}

/* True when it is fine to throw away an unsaved script edit. */
function dropScriptDraft() {
  if (state.scriptDraft && state.scriptDraft.dirty && !window.confirm("Discard your unsaved script changes?")) return false;
  state.scriptDraft = null;
  return true;
}

async function redrawDrawer() {
  if (state.drawerVideoId === null) return;
  renderDrawer(await api(`/api/videos/${state.drawerVideoId}`));
}

/* -------------------------------------------------------------------- ideas */

function addIdeaHtml() {
  return `
    <form class="card ctl-add" id="idea-form">
      <div class="ctl-line"><label for="idea-url">Add your own tool</label>
        <input class="input" id="idea-url" placeholder="https://example.com" autocomplete="off" required /></div>
      <div class="ctl-line"><label for="idea-name">Name <span class="faint">(optional)</span></label>
        <input class="input" id="idea-name" maxlength="200" autocomplete="off" /></div>
      <button class="btn btn-primary">Add idea</button>
    </form>`;
}

function ideaActionsHtml(i) {
  return `
    <div class="ctl-row">
      <button class="btn btn-sm btn-primary" data-ctl="make-open" data-id="${i.id}">Make video</button>
      ${i.status === "new" ? `<button class="btn btn-sm" data-ctl="idea-status" data-id="${i.id}" data-status="skipped">Skip</button>` : ""}
      ${i.status === "skipped" ? `<button class="btn btn-sm" data-ctl="idea-status" data-id="${i.id}" data-status="new">Restore</button>` : ""}
    </div>`;
}

function openMakeModal(ideaId) {
  const idea = state.ideas.find((i) => i.id === ideaId);
  const { formats, voices } = state.settingsInfo;
  const fits = formats.some((f) => f.key === idea.suggested_format) ? idea.suggested_format : "tool_spotlight";
  const others = state.ideas.filter((i) => i.id !== ideaId);
  const pick = (n) => `
    <div class="ctl-line" data-extra-idea="${n}">
      <label for="make-idea-${n}">Tool ${n}</label>
      <select class="select" id="make-idea-${n}">
        <option value="">Choose a tool</option>
        ${others.map((i) => `<option value="${i.id}">${esc(i.name)} (${esc(i.domain)})</option>`).join("")}
      </select>
    </div>`;
  $("make-body").innerHTML = `
    <div class="card-title">Make a video about ${esc(idea.name)}</div>
    ${idea.status === "selected" ? `<p class="muted">This tool already has a video. This makes another one.</p>` : ""}
    <div class="ctl-line"><label for="make-format">Format</label>
      <select class="select" id="make-format">
        ${formats.map((f) => `<option value="${esc(f.key)}" ${f.key === fits ? "selected" : ""}>${esc(FORMAT_LABELS[f.key] || f.key)} - ${esc(f.description)}</option>`).join("")}
      </select></div>
    ${pick(2)}${pick(3)}
    <div class="ctl-line"><label for="make-voice">Voice</label>
      <select class="select" id="make-voice"><option value="">Next in turn</option>
        ${voices.map((v) => `<option value="${esc(v)}">${esc(voiceLabel(v))}</option>`).join("")}
      </select></div>
    <div class="ctl-row ctl-end">
      <button class="btn" data-ctl="make-close">Cancel</button>
      <button class="btn btn-primary" data-ctl="make" data-id="${ideaId}">Make video</button>
    </div>`;
  syncMakeFields();
  $("make-modal").classList.add("open");
}

function toolsNeeded() {
  return state.settingsInfo.formats.find((f) => f.key === $("make-format").value).tools;
}

function syncMakeFields() {
  document.querySelectorAll("[data-extra-idea]").forEach((el) => {
    el.hidden = Number(el.dataset.extraIdea) > toolsNeeded();
  });
}

async function makeVideo(ideaId) {
  const extra = [2, 3].filter((n) => n <= toolsNeeded()).map((n) => Number($(`make-idea-${n}`).value));
  if (extra.some((id) => !id)) {
    toast("Choose a tool in every box", "error");
    return;
  }
  const body = { idea_ids: [ideaId, ...extra], format: $("make-format").value, voice: $("make-voice").value };
  if (await act("/api/ideas/make", body)) $("make-modal").classList.remove("open");
}

/* ----------------------------------------------------------------- settings */

function settingInput(s) {
  const id = `set-${s.path}`;
  const value = s.path in state.settingsDraft ? state.settingsDraft[s.path] : s.value;
  const attrs = `id="${id}" data-setting="${s.path}"`;
  const help = s.help ? `<div class="faint">${esc(s.help)}</div>` : "";
  if (s.kind === "bool") {
    return `<label class="ctl-check"><input type="checkbox" ${attrs} ${value ? "checked" : ""} /><span>${esc(s.label)}${help}</span></label>`;
  }
  if (s.kind === "choice") {
    return `<div class="ctl-line"><label for="${id}">${esc(s.label)}</label>
      <select class="select" ${attrs}>${s.options.map((o) => `<option value="${esc(o)}" ${o === value ? "selected" : ""}>${esc(choiceLabel(s, o))}</option>`).join("")}</select>${help}</div>`;
  }
  if (s.kind === "choices") {
    return `<fieldset class="ctl-choices"><legend>${esc(s.label)}</legend>${help}
      <div class="ctl-row">${s.options.map((o, i) => `
        <label class="ctl-check"><input type="checkbox" id="${id}-${i}" data-setting="${s.path}" value="${esc(o)}" ${value.includes(o) ? "checked" : ""} /><span>${esc(choiceLabel(s, o))}</span></label>`).join("")}
      </div></fieldset>`;
  }
  const number = s.kind === "int" || s.kind === "float";
  return `<div class="ctl-line"><label for="${id}">${esc(s.label)}</label>
    <input class="input" ${attrs} value="${esc(asText(value))}" ${number ? `type="number" min="${s.low}" max="${s.high}" step="${s.kind === "int" ? 1 : 0.1}"` : ""} />${help}</div>`;
}

function renderSettings() {
  const all = state.settingsInfo.settings;
  const groups = [...new Set(all.map((s) => s.group))];
  const changed = Object.keys(state.settingsDraft).length;
  return `
    <form id="settings-form" onsubmit="return false">
      <div class="ctl-settings">
        ${groups.map((g) => `
          <section class="card" aria-label="${esc(g)}">
            <h2 class="card-title">${esc(g)}</h2>
            ${all.filter((s) => s.group === g).map(settingInput).join("")}
          </section>`).join("")}
      </div>
      <div class="ctl-savebar">
        <span class="faint" id="settings-note">${settingsNote(changed)}</span>
        <button type="button" class="btn" data-ctl="settings-reset" ${changed ? "" : "disabled"}>Undo changes</button>
        <button type="button" class="btn btn-primary" data-ctl="settings-save" ${changed ? "" : "disabled"}>Save settings</button>
      </div>
    </form>`;
}

function settingsNote(changed) {
  return changed ? `${changed} unsaved change${changed === 1 ? "" : "s"}` : "Changes apply from the next run.";
}

function noteSettingChange(el) {
  const s = state.settingsInfo.settings.find((x) => x.path === el.dataset.setting);
  let value = el.value;
  if (s.kind === "bool") value = el.checked;
  if (s.kind === "choices") {
    value = [...document.querySelectorAll(`[data-setting="${s.path}"]:checked`)].map((c) => c.value);
  }
  const { [s.path]: _old, ...rest } = state.settingsDraft;
  state.settingsDraft = asText(value) === asText(s.value) && String(value) === String(s.value) ? rest : { ...rest, [s.path]: value };
  const changed = Object.keys(state.settingsDraft).length;
  $("settings-note").textContent = settingsNote(changed);
  document.querySelectorAll(`[data-ctl^="settings-"]`).forEach((b) => { b.disabled = !changed; });
}

function settingValue(path, raw) {
  const { kind } = state.settingsInfo.settings.find((s) => s.path === path);
  if (kind === "int" || kind === "float") return raw === "" ? null : Number(raw);
  if (kind === "words" || kind === "times") return raw.split(",").map((s) => s.trim()).filter(Boolean);
  return raw;
}

async function saveSettings() {
  const changes = Object.fromEntries(Object.entries(state.settingsDraft).map(([p, v]) => [p, settingValue(p, v)]));
  try {
    const res = await api("/api/settings", { method: "POST", body: JSON.stringify({ changes }) });
    state.settingsDraft = {};
    await loadSettings();
    toast(res.message, "success");
    await loadCore();
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ------------------------------------------------------------------- events */

const CTL_ACTIONS = {
  approve: (el, id) => act("/api/video/approve", { video_id: id, approved: el.dataset.on === "true" }),
  queue: (el, id) => act("/api/video/queue", { video_id: id }),
  slot: (el, id) => {
    const value = $("ctl-slot").value;
    if (!value) return toast("Choose a date and time", "error");
    return act("/api/video/slot", { video_id: id, slot_at: new Date(value).toISOString() });
  },
  publish: (el, id) => {
    const names = state.overview.platforms.filter((p) => p.enabled).map((p) => p.name).join(", ");
    if (window.confirm(`Post video #${id} to ${names} now? This makes it public.`)) act("/api/video/publish", { video_id: id });
  },
  discard: (el, id) => {
    if (window.confirm(`Remove video #${id} from the process? It will not be posted or retried.`)) act("/api/video/discard", { video_id: id });
  },
  rebuild: (el, id) => {
    const step = $("ctl-step").value;
    const voice = $("ctl-voice-box").hidden ? "" : $("ctl-voice").value;
    const note = $("ctl-note-box").hidden ? "" : $("ctl-note").value;
    if (window.confirm(`Rebuild video #${id}? The current version is replaced.`)) act("/api/video/rebuild", { video_id: id, step, voice, note });
  },
  "script-edit": async (el, id) => {
    const d = await api(`/api/videos/${id}`);
    state.scriptDraft = { videoId: id, values: d.script, dirty: false };
    renderDrawer(d);
  },
  "script-cancel": async () => { if (dropScriptDraft()) await redrawDrawer(); },
  "script-save": async (el, id) => {
    const rebuild = el.dataset.rebuild === "true";
    const draft = state.scriptDraft;
    const script = readScriptForm();
    state.scriptDraft = null;
    if (await act("/api/video/script", { video_id: id, script, rebuild })) return;
    state.scriptDraft = { ...draft, values: script, dirty: true };
  },
  "review-script": (el, id) => openVideoDrawer(id, "script"),
  "idea-status": (el, id) => act("/api/ideas/status", { idea_id: id, status: el.dataset.status }),
  "make-open": (el, id) => openMakeModal(id),
  "make-close": () => $("make-modal").classList.remove("open"),
  make: (el, id) => makeVideo(id),
  "stop-after": async (el) => {
    try {
      const res = await api("/api/run/stop-after", { method: "POST", body: JSON.stringify({ on: el.dataset.on === "true" }) });
      toast(res.message);
      await pollJobs();
    } catch (err) { toast(err.message, "error"); }
  },
  "settings-save": saveSettings,
  "settings-reset": () => { state.settingsDraft = {}; render(); },
};

function bindControls() {
  document.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-ctl]");
    if (!el || el.disabled) return;
    el.disabled = true; // no double clicks while the request is on its way
    try {
      await CTL_ACTIONS[el.dataset.ctl](el, Number(el.dataset.id));
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (el.isConnected && !el.dataset.ctl.startsWith("settings-")) el.disabled = false;
      else if (el.isConnected) el.disabled = !Object.keys(state.settingsDraft).length;
    }
  });
  document.addEventListener("submit", async (e) => {
    if (e.target.id !== "idea-form") return;
    e.preventDefault();
    document.activeElement.blur(); // let the list redraw
    const added = await act("/api/ideas/add", { url: $("idea-url").value, name: $("idea-name").value });
    if (added) $("idea-form").reset();
  });
  document.addEventListener("input", (e) => {
    if (e.target.dataset.setting) noteSettingChange(e.target);
    if (e.target.id === "ctl-step") syncRebuildFields();
    if (e.target.id === "make-format") syncMakeFields();
    if (e.target.closest("#script-form")) state.scriptDraft = { ...state.scriptDraft, values: readScriptForm(), dirty: true };
  });
}
