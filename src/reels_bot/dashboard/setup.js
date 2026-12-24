/* Accounts and keys, the Windows schedule, and uploading to TikTok by hand.
   Adds its actions to CTL_ACTIONS from controls.js, so load it after that file. */

const SCHEDULE_POLL_MS = 5000;
const SCHEDULE_POLLS = 36; // three minutes to answer the Windows prompts
const SIGNIN_POLL_MS = 2000;
const TASK_LABELS = {
  produce: "Make videos",
  "publish-due": "Post videos at their time",
  "collect-stats": "Collect views and likes",
  cleanup: "Delete old files",
};

async function loadSetup() {
  state.setup = await api("/api/setup");
}

/* Send a setup change, then show the result. Returns true when it worked. */
async function setupAct(route, body) {
  try {
    const res = await api(route, { method: "POST", body: JSON.stringify(body) });
    toast(res.message, "success");
    await loadSetup();
    state.healthChecks = null;
    if (state.tab === "setup") render();
    return true;
  } catch (err) {
    toast(err.message, "error");
    return false;
  }
}

/* --------------------------------------------------------- accounts and keys */

function accountHtml(a) {
  const now = state.setup.signin;
  const mine = now.platform === a.platform;
  const busy = mine && ["working", "waiting"].includes(now.status);
  const link = now.link.startsWith("https://") ? now.link : "";
  return `
    <div class="setup-account">
      <div class="setup-line">
        <strong>${esc(a.label)}</strong>
        <span class="status-chip ${a.signed_in ? "chip-green" : "chip-muted"}">${a.signed_in ? "Signed in" : "Not signed in"}</span>
        ${busy ? "" : `<button class="btn btn-sm ${a.signed_in || a.missing ? "" : "btn-primary"}" data-ctl="signin" data-platform="${a.platform}" ${a.missing ? "disabled" : ""}>${a.signed_in ? "Sign in again" : "Sign in"}</button>`}
        ${busy ? `<button class="btn btn-sm" data-ctl="signin-cancel">Cancel</button>` : ""}
      </div>
      ${a.missing ? `<div class="faint">${esc(a.missing)}</div>` : ""}
      ${mine && now.message ? `<div class="${now.status === "error" ? "setup-error" : "muted"}" role="status">${esc(now.message)}</div>` : ""}
      ${mine && now.status === "waiting" ? `
        ${link ? `<a href="${esc(link)}" target="_blank" rel="noreferrer">Open the ${esc(a.label)} sign-in page ↗</a>` : ""}
        <div class="ctl-line"><label for="signin-address">Address your browser ended up on</label>
          <input class="input" id="signin-address" placeholder="https://" autocomplete="off" value="${esc(state.signinAddress)}" /></div>
        <button class="btn btn-sm btn-primary" data-ctl="signin-answer">Finish sign-in</button>` : ""}
    </div>`;
}

function keyHtml(k) {
  const id = `key-${k.name}`;
  const draft = state.keyDraft[k.name] || "";
  return `
    <div class="ctl-line">
      <label for="${id}">${esc(k.label)} ${k.set ? `<span class="status-chip chip-green">Saved</span>` : ""}</label>
      <div class="setup-key">
        <input class="input" id="${id}" data-key="${esc(k.name)}" type="${k.secret ? "password" : "text"}" autocomplete="new-password"
          placeholder="${k.set ? `${esc(k.preview)} - type to replace` : "Not set"}" value="${esc(draft)}" />
        ${k.set ? `<button class="btn btn-sm" data-ctl="key-remove" data-name="${esc(k.name)}" data-label="${esc(k.label)}" aria-label="Remove ${esc(k.label)}">Remove</button>` : ""}
      </div>
      ${k.help ? `<div class="faint">${esc(k.help)}</div>` : ""}
    </div>`;
}

function renderSetup() {
  const { keys, accounts, youtube_client: client } = state.setup;
  const groups = [...new Set(keys.map((k) => k.group))];
  const changed = Object.keys(state.keyDraft).length;
  return `
    <form id="setup-form" onsubmit="return false" autocomplete="off">
      <div class="ctl-settings">
        <section class="card" aria-labelledby="accounts-title">
          <h2 class="card-title" id="accounts-title">Accounts</h2>
          <div class="ctl-line">
            <label for="youtube-client">YouTube client file ${client ? `<span class="status-chip chip-green">Saved</span>` : ""}</label>
            <input class="input" type="file" id="youtube-client" accept=".json,application/json" />
            <div class="faint">The "Desktop app" OAuth client JSON from Google Cloud. SETUP.md shows how to get it.</div>
          </div>
          ${accounts.map(accountHtml).join("")}
        </section>
        ${groups.map((g) => `
          <section class="card" aria-label="${esc(g)}">
            <h2 class="card-title">${esc(g)}</h2>
            ${keys.filter((k) => k.group === g).map(keyHtml).join("")}
          </section>`).join("")}
      </div>
      <div class="ctl-savebar">
        <span class="faint" id="keys-note">${keysNote(changed)}</span>
        <button type="button" class="btn btn-primary" data-ctl="keys-save" ${changed ? "" : "disabled"}>Save keys</button>
      </div>
    </form>`;
}

function keysNote(changed) {
  return changed ? `${changed} unsaved key${changed === 1 ? "" : "s"}` : "Keys stay on this computer, in the .env file.";
}

function noteKeyChange(el) {
  const { [el.dataset.key]: _old, ...rest } = state.keyDraft;
  state.keyDraft = el.value.trim() ? { ...rest, [el.dataset.key]: el.value.trim() } : rest;
  const changed = Object.keys(state.keyDraft).length;
  $("keys-note").textContent = keysNote(changed);
  document.querySelector(`[data-ctl="keys-save"]`).disabled = !changed;
}

async function sendClientFile(file) {
  if (file) await setupAct("/api/setup/youtube-client", { content: await file.text() });
}

/* Follow a sign-in until it ends, without redrawing over a half-typed address. */
async function followSignin() {
  const before = JSON.stringify(state.setup.signin);
  await loadSetup();
  const { status, message, platform } = state.setup.signin;
  if (JSON.stringify(state.setup.signin) !== before && state.tab === "setup") render();
  if (["working", "waiting"].includes(status)) setTimeout(() => followSignin().catch(() => {}), SIGNIN_POLL_MS);
  else if (platform && message) toast(message, status === "done" ? "success" : "error");
}

/* ----------------------------------------------------------------- schedule */

function scheduleHtml(sched) {
  if (!sched) return `<div class="faint">Checking scheduled tasks...</div>`;
  const on = sched.installed_count > 0;
  const whole = sched.installed_count === sched.total;
  return `
    ${sched.tasks.map((t) => `
      <div class="setup-task">
        <span>${esc(TASK_LABELS[t.name] || t.name)}</span>
        <span class="faint">${t.next_run ? `Next: ${esc(t.next_run)}` : ""}</span>
        <span class="status-chip ${t.installed ? "chip-green" : "chip-muted"}">${esc(t.status)}</span>
      </div>`).join("")}
    ${sched.problem ? `<p class="setup-error">The last change did not work: ${esc(sched.problem)}</p>` : ""}
    ${sched.supported ? `
      <div class="ctl-row">
        ${whole ? "" : `<button class="btn btn-sm btn-primary" data-ctl="schedule" data-on="true">Turn on</button>`}
        ${on ? `<button class="btn btn-sm" data-ctl="schedule" data-on="false">Turn off</button>` : ""}
        <span class="faint">Windows asks for permission${on && whole ? "." : " and your Windows password."}</span>
      </div>` : `<p class="faint">${esc(sched.install_command)}</p>`}`;
}

async function followSchedule(wantOn, left = SCHEDULE_POLLS) {
  const sched = await api("/api/scheduler");
  const changed = JSON.stringify(sched) !== JSON.stringify(state.scheduler);
  state.scheduler = sched;
  if (changed && state.tab === "system") render();
  const finished = wantOn ? sched.installed_count === sched.total : sched.installed_count === 0;
  if (finished) toast(wantOn ? "The schedule is on." : "The schedule is off.", "success");
  else if (sched.problem) toast(`The schedule did not change: ${sched.problem}`, "error");
  else if (left > 0) setTimeout(() => followSchedule(wantOn, left - 1).catch(() => {}), SCHEDULE_POLL_MS);
}

/* ------------------------------------------------------------------- TikTok */

function tiktokHtml(d) {
  const done = d.posts.find((p) => p.platform === "tiktok" && p.status === "posted");
  if (done) return `<p class="muted">Posted on TikTok by you · ${fmtTime(done.posted_at)}</p>`;
  if (!d.assets.some((a) => a.kind === "render" && a.exists)) return "";
  const kit = state.tiktokKit && state.tiktokKit.videoId === d.id ? state.tiktokKit : null;
  if (!kit) {
    return `
      <section class="ctl-panel" aria-label="TikTok"><div class="ctl-row">
        <button class="btn btn-sm" data-ctl="tiktok" data-id="${d.id}">Upload to TikTok yourself</button>
        <span class="faint">Copies a caption and opens the video's folder.</span>
      </div></section>`;
  }
  return `
    <section class="ctl-panel" aria-label="TikTok">
      <strong>Upload to TikTok</strong>
      <ol class="setup-steps">
        <li><a href="${esc(kit.upload_url)}" target="_blank" rel="noreferrer">Open TikTok Studio ↗</a> and drag in the video file from the folder that opened.</li>
        <li>Paste the caption${kit.copied ? ". It is already copied." : " below."}</li>
        <li>Turn on TikTok's AI-generated content label, then post.</li>
      </ol>
      <div class="ctl-line"><label for="tiktok-caption">Caption</label>
        <textarea class="input" id="tiktok-caption" rows="5" readonly>${esc(kit.caption)}</textarea></div>
      <div class="ctl-row">
        <button class="btn btn-sm" data-ctl="tiktok-copy">Copy caption</button>
        <button class="btn btn-sm btn-primary" data-ctl="tiktok-done" data-id="${d.id}">I posted it</button>
      </div>
    </section>`;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    return false;
  }
}

/* ------------------------------------------------------------------ actions */

Object.assign(CTL_ACTIONS, {
  "keys-save": async () => {
    const values = state.keyDraft;
    state.keyDraft = {};
    if (!(await setupAct("/api/setup/keys", { values }))) {
      state.keyDraft = values;
      render();
    }
  },
  "key-remove": async (el) => {
    if (window.confirm(`Remove the saved ${el.dataset.label}? You would have to enter it again.`)) {
      await setupAct("/api/setup/keys", { values: { [el.dataset.name]: "" } });
    }
  },
  signin: async (el) => {
    if (await setupAct("/api/setup/signin", { platform: el.dataset.platform })) followSignin().catch(() => {});
  },
  "signin-answer": async () => {
    if (await setupAct("/api/setup/signin-answer", { address: $("signin-address").value })) state.signinAddress = "";
  },
  "signin-cancel": () => setupAct("/api/setup/signin-cancel", {}),
  schedule: async (el) => {
    const on = el.dataset.on === "true";
    if (!on && !window.confirm("Turn the schedule off? Videos are then only made and posted when you start a run.")) return;
    if (await setupAct("/api/setup/schedule", { on })) followSchedule(on).catch(() => {});
  },
  tiktok: async (el, id) => {
    const kit = await api("/api/tiktok/kit", { method: "POST", body: JSON.stringify({ video_id: id }) });
    state.tiktokKit = { ...kit, videoId: id, copied: await copyText(kit.caption) };
    await redrawDrawer();
  },
  "tiktok-copy": async () => {
    const copied = await copyText($("tiktok-caption").value);
    toast(copied ? "Caption copied" : "Copy failed. Select the caption and copy it.", copied ? "success" : "error");
  },
  "tiktok-done": async (el, id) => {
    if (window.confirm(`Mark video #${id} as posted on TikTok?`)) await act("/api/tiktok/done", { video_id: id });
  },
});

function bindSetup() {
  document.addEventListener("input", (e) => {
    if (e.target.dataset.key) noteKeyChange(e.target);
    if (e.target.id === "signin-address") state.signinAddress = e.target.value;
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "youtube-client") sendClientFile(e.target.files[0]);
  });
}
