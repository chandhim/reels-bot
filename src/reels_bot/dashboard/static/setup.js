// Setup view: health check, keys, sign-in, posting settings and the Windows schedule.
"use strict";

const SIGNIN_POLL_MS = 1500;
const SCHEDULE_POLL_MS = 5000;
const SCHEDULE_POLL_TRIES = 36; // about 3 minutes after turning the schedule on or off
const TASK_NEVER_RAN = 267011;
const SIGNIN_PLATFORMS = [
  { id: "youtube", label: "YouTube", needs: "the OAuth client file above" },
  { id: "instagram", label: "Instagram", needs: "the Instagram (or Meta) app ID and secret under Keys" },
  { id: "facebook", label: "Facebook", needs: "the Meta app ID and secret, and the Page ID under Posting settings" },
];

const setupState = { built: false, signinTimer: 0, scheduleTimer: 0, config: null };

async function needsSetup() {
  try {
    const env = await api("/api/setup/env");
    return env.keys.some((k) => k.group === "Needed" && !k.set) || !env.youtube_client.set;
  } catch {
    return false;
  }
}

function buildSetupView() {
  const root = document.getElementById("setup");
  const jump = el("nav", "jump");
  jump.setAttribute("aria-label", "Setup sections");
  const parts = [
    ["health", "Health check"], ["keys", "Keys"], ["signin", "Sign-in"], ["settings", "Posting settings"], ["schedule", "Schedule"],
  ];
  for (const [id, label] of parts) {
    jump.append(button(label, "btn--quiet", () => document.getElementById(`setup-${id}`).scrollIntoView({ behavior: "smooth" })));
  }
  const sections = parts.map(([id]) => {
    const node = el("div");
    node.id = `setup-${id}`;
    return node;
  });
  root.replaceChildren(jump, ...sections);
  setupState.built = true;
}

// ------------------------------------------------------------ health
async function loadHealth(online = false) {
  const box = document.getElementById("setup-health");
  const panel = section("Health check", "Checks the tools, packages, keys and sign-ins reels-bot needs.");
  panel.append(el("p", "muted", online ? "Checking, including Gemini model names online…" : "Checking…"));
  box.replaceChildren(panel);
  let data;
  try {
    data = await api(`/api/setup/health?online=${online}`);
  } catch (error) {
    panel.append(el("p", "error-text", `The check failed: ${error.message}`));
    return;
  }
  panel.lastChild.remove(); // the "Checking…" line
  const problems = data.checks.filter((c) => !c.ok && c.required);
  const warnings = data.checks.filter((c) => !c.ok && !c.required);
  const passed = data.checks.filter((c) => c.ok);
  panel.append(el("p", problems.length ? "verdict verdict--fail" : "verdict verdict--pass",
    problems.length ? `${problems.length} thing${problems.length > 1 ? "s" : ""} to fix before reels-bot can run` : "Everything reels-bot needs is ready"));
  const list = el("ul", "checks");
  for (const check of [...problems, ...warnings]) list.append(checkRow(check));
  if (list.childElementCount) panel.append(list);
  const ok = el("details");
  const okList = el("ul", "checks");
  for (const check of passed) okList.append(checkRow(check));
  ok.append(el("summary", null, `${passed.length} checks passed`), okList);
  panel.append(ok);
  const actions = el("div", "actions");
  actions.append(button("Check again", "", () => loadHealth(false)), button("Also check Gemini model names", "btn--quiet", () => loadHealth(true)));
  panel.append(actions);
}

function checkRow(check) {
  const kind = check.ok ? "ok" : check.required ? "bad" : "warn";
  const item = el("li", `check check--${kind}`);
  const head = el("p", "check__name");
  head.append(el("span", "check__mark", check.ok ? "✓" : check.required ? "✕" : "!"), document.createTextNode(check.name));
  item.append(head);
  if (check.detail) item.append(el("p", "muted", check.detail));
  if (!check.ok && check.fix) item.append(el("p", "check__fix", check.fix));
  return item;
}

// ------------------------------------------------------------ keys
async function loadKeys() {
  const box = document.getElementById("setup-keys");
  let env;
  try {
    env = await api("/api/setup/env");
  } catch (error) {
    box.replaceChildren(el("p", "error-text", `Could not read the keys: ${error.message}`));
    return;
  }
  const panel = section("Keys", "Saved in the .env file on this PC. Keys are never shown in full; paste a new value to replace one.");
  const groups = [...new Set(env.keys.map((k) => k.group))];
  for (const group of groups) {
    const keys = env.keys.filter((k) => k.group === group);
    const form = keyGroup(group, keys);
    if (group === "Needed") {
      panel.append(form);
      continue;
    }
    const fold = el("details", "fold");
    fold.open = keys.some((k) => k.set && k.secret);
    fold.append(el("summary", null, `${group} (${keys.filter((k) => k.set).length} of ${keys.length} set)`), form);
    panel.append(fold);
  }
  box.replaceChildren(panel);
  renderSignin(env);
}

function keyGroup(group, keys) {
  const form = el("form", "keys");
  form.append(el("h3", null, group));
  const inputs = [];
  for (const key of keys) {
    const row = el("div", "field");
    const id = `key-${key.name}`;
    const label = el("label", null, key.label);
    label.htmlFor = id;
    const input = el("input");
    input.id = id;
    input.type = key.secret ? "password" : "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = key.set ? "Paste a new value to replace it" : "Paste it here";
    input.dataset.name = key.name;
    inputs.push(input);
    const status = el("p", key.set ? "field__status field__status--set" : "field__status", key.set ? `Set, ${key.preview}` : "Not set");
    if (!key.secret && key.set) status.textContent = `Set: ${key.preview}`;
    row.append(label, input, status);
    if (key.help) row.append(el("p", "field__help", key.help));
    if (key.set) row.append(removeKeyButton(key));
    form.append(row);
  }
  const save = el("button", "btn", "Save these keys");
  save.type = "submit";
  form.append(save);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const values = Object.fromEntries(inputs.filter((i) => i.value.trim()).map((i) => [i.dataset.name, i.value.trim()]));
    if (!Object.keys(values).length) return setStatus("Paste at least one key first.", true);
    saveKeys(values, save);
  });
  return form;
}

function removeKeyButton(key) {
  const remove = button("Remove", "btn--quiet btn--small", () => {
    if (remove.dataset.armed !== "yes") {
      remove.dataset.armed = "yes";
      remove.textContent = `Remove ${key.label}?`;
      return;
    }
    saveKeys({ [key.name]: "" }, remove);
  });
  return remove;
}

async function saveKeys(values, trigger) {
  trigger.disabled = true;
  try {
    await api("/api/setup/env", "POST", { values });
    setStatus("Keys saved.");
  } catch (error) {
    setStatus(`Keys not saved: ${error.message}`, true);
  }
  await loadKeys();
}

// ------------------------------------------------------------ sign-in
function renderSignin(env) {
  const box = document.getElementById("setup-signin");
  const panel = section("Sign-in", "Each platform needs a one-time sign-in so reels-bot can post for you.");
  panel.append(youtubeClient(env.youtube_client));
  const list = el("div", "signins");
  for (const platform of SIGNIN_PLATFORMS) {
    const row = el("div", "signin");
    const signedIn = env.signed_in[platform.id];
    row.append(el("h3", null, platform.label));
    row.append(signedIn ? el("p", "field__status field__status--set", "Signed in") : el("p", "muted", `Needs ${platform.needs}.`));
    row.append(button(signedIn ? "Sign in again" : `Sign in to ${platform.label}`, signedIn ? "btn--quiet" : "", (e) => startSignin(platform, e.currentTarget)));
    list.append(row);
  }
  const live = el("div", "signin-live");
  live.id = "signin-live";
  live.setAttribute("aria-live", "polite");
  panel.append(list, live);
  box.replaceChildren(panel);
  pollSignin();
}

function youtubeClient(client) {
  const row = el("div", "field");
  row.append(el("h3", null, "YouTube OAuth client file"));
  row.append(el("p", client.set ? "field__status field__status--set" : "field__status",
    client.set ? "Added." : "Not added. In Google Cloud: Credentials > Create OAuth client ID > Desktop app > Download JSON."));
  const label = el("label", "btn btn--file", client.set ? "Replace the client file" : "Choose the client file");
  const input = el("input");
  input.type = "file";
  input.accept = "application/json,.json";
  label.append(input);
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      await api("/api/setup/youtube-client", "POST", { content: await file.text() });
      setStatus("YouTube client file added.");
    } catch (error) {
      setStatus(`Not added: ${error.message}`, true);
    }
    await loadKeys();
  });
  row.append(label);
  return row;
}

async function startSignin(platform, trigger) {
  trigger.disabled = true;
  try {
    await api(`/api/signin/${platform.id}`, "POST");
  } catch (error) {
    setStatus(`${platform.label} sign-in did not start: ${error.message}`, true);
  }
  trigger.disabled = false;
  pollSignin();
}

async function pollSignin() {
  window.clearTimeout(setupState.signinTimer);
  let state;
  try {
    state = await api("/api/signin");
  } catch {
    return;
  }
  renderSigninState(state);
  if (state.status === "done" && setupState.lastSignin !== "done") loadKeys(); // show the new "Signed in"
  setupState.lastSignin = state.status;
  if ((state.status === "working" || state.status === "waiting") && currentView === "setup") {
    setupState.signinTimer = window.setTimeout(pollSignin, SIGNIN_POLL_MS);
  }
}

function renderSigninState(state) {
  const live = document.getElementById("signin-live");
  if (!live || (live.dataset.status === state.status && state.status === "waiting")) return; // keep what the owner typed
  live.dataset.status = state.status;
  live.replaceChildren();
  if (state.status === "idle") return;
  const name = platformName(state.platform);
  const box = el("div", state.status === "error" ? "confirm confirm--danger" : "confirm");
  if (state.status === "waiting") {
    box.append(el("p", null, `Signing in to ${name}:`));
    const steps = el("ol");
    const first = el("li");
    first.append(externalLink(`Open the ${name} sign-in page`, state.link), document.createTextNode(" and approve access."));
    steps.append(first, el("li", null, "Your browser lands on a page that does not load. That is expected."),
      el("li", null, "Copy the whole address from the browser bar and paste it here."));
    const input = el("input");
    input.type = "url";
    input.placeholder = "https://localhost/?code=…";
    input.setAttribute("aria-label", "The address your browser landed on");
    const actions = el("div", "actions");
    actions.append(button("Finish sign-in", "btn--post", () => answerSignin(input.value)), button("Cancel", "btn--quiet", cancelSignin));
    box.append(steps, input, actions);
  } else {
    const text = state.status === "done" ? `${name}: ${state.message}` : state.status === "error" ? `${name} sign-in failed: ${state.message}` : `${name}: ${state.message}`;
    box.append(el("p", state.status === "error" ? "confirm__warn" : null, text));
    if (state.status === "working" && state.platform === "youtube") box.append(el("p", "muted", "Finish the sign-in in the browser tab that just opened."));
  }
  live.append(box);
}

async function answerSignin(address) {
  try {
    await api("/api/signin-answer", "POST", { address });
  } catch (error) {
    return setStatus(error.message, true);
  }
  document.getElementById("signin-live").dataset.status = "";
  pollSignin();
}

async function cancelSignin() {
  await api("/api/signin-cancel", "POST").catch(() => null);
  document.getElementById("signin-live").dataset.status = "";
  pollSignin();
}

// ------------------------------------------------------------ posting settings
const SETTING_FIELDS = [
  { name: "live", label: "Post for real", type: "check", help: "Off means dry run: videos are made and checked, but nothing is posted on the schedule.", from: (c) => !c.dry_run, to: (v) => ({ dry_run: !v }) },
  { name: "youtube_enabled", label: "Post to YouTube", type: "check" },
  { name: "instagram_enabled", label: "Post to Instagram", type: "check" },
  { name: "facebook_enabled", label: "Post to Facebook", type: "check" },
  { name: "facebook_page_id", label: "Facebook Page ID", type: "text" },
  { name: "posts_per_day", label: "Posts per day", type: "select", options: ["1", "2"], to: (v) => ({ posts_per_day: Number(v) }) },
  { name: "slots", label: "Posting times (audience time zone)", type: "text", help: "Comma-separated, like 08:30, 19:30", from: (c) => c.slots.join(", "), to: (v) => ({ slots: v.split(",").map((s) => s.trim()).filter(Boolean) }) },
  { name: "audience_timezone", label: "Audience time zone", type: "text", help: "Like America/New_York or Europe/London" },
  { name: "produce_at", label: "Make videos at (this PC's time)", type: "time", help: "Turn the schedule on again after changing this." },
  { name: "gate_min_avg", label: "Pass mark: average score", type: "number", to: (v) => ({ gate_min_avg: Number(v) }) },
  { name: "gate_min_single", label: "Pass mark: lowest single score", type: "number", to: (v) => ({ gate_min_single: Number(v) }) },
  { name: "channel_hashtags", label: "Channel hashtags", type: "text", help: "Added to every video, comma-separated", from: (c) => c.channel_hashtags.join(", "), to: (v) => ({ channel_hashtags: v.split(",").map((s) => s.trim()).filter(Boolean) }) },
  { name: "link_in_bio_url", label: "Link in bio", type: "text" },
  { name: "alerts_channel", label: "Alerts", type: "select", options: ["none", "telegram", "email"] },
];

async function loadSettings() {
  const box = document.getElementById("setup-settings");
  try {
    setupState.config = await api("/api/setup/config");
  } catch (error) {
    box.replaceChildren(el("p", "error-text", `Could not read config.yaml: ${error.message}`));
    return;
  }
  const panel = section("Posting settings", "Saved in config.yaml. Comments in the file are kept.");
  const form = el("form", "settings");
  const inputs = SETTING_FIELDS.map((field) => settingField(field, setupState.config));
  for (const { row } of inputs) form.append(row);
  const save = el("button", "btn btn--post", "Save settings");
  save.type = "submit";
  form.append(save);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    saveSettings(inputs, save);
  });
  panel.append(form);
  box.replaceChildren(panel);
}

function settingField(field, config) {
  const value = field.from ? field.from(config) : config[field.name];
  const row = el("div", field.type === "check" ? "field field--check" : "field");
  const id = `set-${field.name}`;
  let input;
  if (field.type === "select") {
    input = el("select");
    for (const option of field.options) input.append(new Option(capitalize(option), option));
    input.value = String(value);
  } else {
    input = el("input");
    input.type = field.type === "check" ? "checkbox" : field.type;
    if (field.type === "check") input.checked = Boolean(value);
    else input.value = value ?? "";
    if (field.type === "number") Object.assign(input, { min: "0", max: "10", step: "0.5" });
  }
  input.id = id;
  const label = el("label", null, field.label);
  label.htmlFor = id;
  if (field.type === "check") row.append(input, label);
  else row.append(label, input);
  if (field.help) row.append(el("p", "field__help", field.help));
  const read = () => (field.type === "check" ? input.checked : input.value);
  return { field, row, read, initial: read() };
}

async function saveSettings(inputs, save) {
  const changes = {};
  for (const { field, read, initial } of inputs) {
    const value = read();
    if (value === initial) continue;
    Object.assign(changes, field.to ? field.to(value) : { [field.name]: value });
  }
  if (!Object.keys(changes).length) return setStatus("Nothing changed.");
  save.disabled = true;
  try {
    await api("/api/setup/config", "POST", { changes });
    setStatus("Settings saved.");
    await Promise.all([loadSettings(), refresh(true)]);
  } catch (error) {
    setStatus(`Settings not saved: ${error.message}`, true);
    save.disabled = false;
  }
}

// ------------------------------------------------------------ schedule
async function loadSchedule(tries = 0) {
  window.clearTimeout(setupState.scheduleTimer);
  const box = document.getElementById("setup-schedule");
  let data;
  try {
    data = await api("/api/schedule");
  } catch (error) {
    box.replaceChildren(el("p", "error-text", `Could not read the schedule: ${error.message}`));
    return;
  }
  const panel = section("Schedule", "Windows runs these jobs for you, even while you are signed out, and wakes the PC for them.");
  if (!data.supported) {
    panel.append(el("p", "muted", "The schedule uses Windows Task Scheduler, so it is only available on Windows."));
    return box.replaceChildren(panel);
  }
  panel.append(data.tasks.length ? scheduleTable(data.tasks) : el("p", "verdict verdict--fail", "The schedule is off. Nothing runs unless you start it from Run."));
  const actions = el("div", "actions");
  actions.append(button(data.tasks.length ? "Update the schedule" : "Turn on the schedule", data.tasks.length ? "" : "btn--post", (e) => switchSchedule("on", e.currentTarget)));
  if (data.tasks.length) actions.append(button("Turn off the schedule", "btn--quiet", (e) => switchSchedule("off", e.currentTarget)));
  panel.append(actions, el("p", "field__help", "Windows asks for permission, then for your Windows password once, so the jobs can run while you are signed out. Also allow wake timers in Power Options."));
  if (data.log) {
    const log = el("details", "run__log");
    log.append(el("summary", null, "Last setup output"), el("pre", null, data.log));
    panel.append(log);
  }
  box.replaceChildren(panel);
  if (tries > 0 && currentView === "setup") setupState.scheduleTimer = window.setTimeout(() => loadSchedule(tries - 1), SCHEDULE_POLL_MS);
}

function scheduleTable(tasks) {
  const table = el("table", "tasks");
  const head = el("tr");
  for (const title of ["Job", "State", "Last run", "Result", "Next run"]) head.append(el("th", null, title));
  table.append(head);
  for (const task of tasks) {
    const row = el("tr");
    const result = task.last_result === 0 ? "OK" : task.last_result === TASK_NEVER_RAN || !task.last_run ? "Not run yet" : `Code ${task.last_result}`;
    row.append(el("td", null, task.name), el("td", null, task.state), el("td", null, when(task.last_run) || "Never"), el("td", null, result), el("td", null, when(task.next_run) || "None"));
    table.append(row);
  }
  return table;
}

async function switchSchedule(action, trigger) {
  trigger.disabled = true;
  try {
    await api(`/api/schedule/${action}`, "POST");
    setStatus("Windows will ask for permission. Answer the prompts in the windows that open.");
  } catch (error) {
    setStatus(error.message, true);
  }
  loadSchedule(SCHEDULE_POLL_TRIES);
}

// ------------------------------------------------------------ view
VIEWS.setup = {
  enter: () => {
    if (!setupState.built) buildSetupView();
    setHash({});
    loadHealth();
    loadKeys();
    loadSettings();
    loadSchedule();
  },
  leave: () => {
    window.clearTimeout(setupState.signinTimer);
    window.clearTimeout(setupState.scheduleTimer);
  },
};

// ------------------------------------------------------------ boot (all view scripts are loaded by now)
document.addEventListener("DOMContentLoaded", async () => {
  let initial = hashParams().get("view");
  const firstRun = !initial && (await needsSetup());
  if (!initial) initial = firstRun ? "setup" : "videos";
  if (initial !== "videos") refresh();
  showView(initial);
  if (firstRun) setStatus("Finish the setup below to start making videos.");
});
