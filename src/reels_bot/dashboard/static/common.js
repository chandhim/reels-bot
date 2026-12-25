// Shared helpers for every dashboard view. All server data is written with textContent, never as HTML.
"use strict";

const TOKEN = document.querySelector('meta[name="dashboard-token"]').content;
const TOAST_MS = 6000;
const PLATFORM_NAMES = { youtube: "YouTube", instagram: "Instagram", facebook: "Facebook", tiktok: "TikTok" };
const VIEWS = {}; // name -> { enter(), leave() }
let toastTimer = 0;
let currentView = null;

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

function setStatus(message, isError = false) {
  const toast = document.getElementById("status");
  toast.textContent = message;
  toast.classList.toggle("toast--error", isError);
  toast.hidden = false;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => { toast.hidden = true; }, isError ? TOAST_MS * 2 : TOAST_MS);
}

async function api(path, method = "GET", body = undefined) {
  const options = { method, headers: {} };
  if (method !== "GET") options.headers["X-Dashboard-Token"] = TOKEN;
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(errorText(data.detail) || `Request failed (${response.status})`);
  return data;
}

function errorText(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg || String(d)).join("; ");
  return String(detail);
}

function when(iso, style = "medium") {
  if (!iso) return "";
  const date = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
  return date.toLocaleString(undefined, { dateStyle: style, timeStyle: "short" });
}

function section(title, intro) {
  const node = el("section", "panel");
  node.append(el("h2", "panel__title", title));
  if (intro) node.append(el("p", "panel__intro", intro));
  return node;
}

// ------------------------------------------------------------ URL state, e.g. #view=videos&lane=posted&v=15
function hashParams() {
  return new URLSearchParams(location.hash.slice(1));
}

function setHash(values) {
  const params = new URLSearchParams({ view: currentView || "videos" });
  for (const [key, value] of Object.entries(values)) {
    if (value !== null && value !== undefined && value !== "") params.set(key, String(value));
  }
  history.replaceState(null, "", `#${params}`);
}

// ------------------------------------------------------------ views
function showView(name) {
  if (!VIEWS[name]) name = "videos";
  if (currentView && currentView !== name) VIEWS[currentView].leave?.();
  currentView = name;
  for (const node of document.querySelectorAll("[data-view]")) node.hidden = node.dataset.view !== name;
  for (const tab of document.querySelectorAll("#views button")) {
    tab.setAttribute("aria-pressed", String(tab.dataset.target === name));
  }
  VIEWS[name].enter();
}

document.getElementById("views").addEventListener("click", (event) => {
  const tab = event.target.closest("button[data-target]");
  if (tab) showView(tab.dataset.target);
});
