// Dashboard UI helpers (Milestone 3).
// Responsibility: safe DOM building (h(): text is always set with textContent, never innerHTML, because
// conversation text and scam links are attacker-controlled), badges, labels, date formatting, toasts and
// the shared loading / empty / error states. Used by: app.js and views/*.js.

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === undefined || c === null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function clear(el, ...children) {
  el.replaceChildren();
  append(el, children);
  return el;
}

const LABELS = {
  banking_finance: "Banking & finance", telecom_internet: "Telecom & internet", utilities: "Utilities",
  jobs_employment: "Jobs & employment", government_services: "Government services",
  ecommerce_delivery: "E-commerce & delivery", investment_crypto: "Investment & crypto",
  social_media_messaging: "Social media & messaging", general: "General",
  IN_PROGRESS: "In progress", NEW: "New", RESOLVED: "Resolved",
  human_handoff: "Human handoff", panic_mode: "Panic Mode",
  KNOWN_SCAM: "Known scam", SUSPICIOUS: "Suspicious", SAFE: "Safe",
  otp_credential_theft: "OTP / credential theft", upi_payment_fraud: "UPI payment fraud", kyc_update: "KYC update",
  sim_swap: "SIM swap", qr_code_scam: "QR code scam", digital_arrest: "Digital arrest", utility_bill: "Utility bill",
  job_task_scam: "Job / task scam", marketplace_scam: "Marketplace scam", malicious_app: "Malicious app (APK)",
};

export function label(value) {
  if (value === undefined || value === null || value === "") return "—";
  if (LABELS[value]) return LABELS[value];
  const s = String(value).replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Team code -> readable name without the area suffix: DEMO_BANKING_UPI_ALL -> "Banking UPI". */
export function teamName(code) {
  if (!code) return "—";
  return label(code.replace(/^DEMO_/, "").replace(/_(ALL|MH|KA|DL)$/, "").toLowerCase()).replace(/\bupi\b/i, "UPI").replace(/\becom\b/i, "E-commerce").replace(/\bgov\b/i, "Government");
}

export function badge(kind, value, text) {
  const cls = { priority: "p-", status: "s-", verdict: "v-" }[kind] || "";
  return h("span", { class: `badge ${cls}${String(value || "").toLowerCase()}` }, text || label(value));
}

export function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function fmtAgo(iso) {
  if (!iso) return "";
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 48) return `${hrs} h ago`;
  return `${Math.round(hrs / 24)} days ago`;
}

export function toast(message, { ok = true, title } = {}) {
  const box = document.getElementById("toasts");
  const t = h("div", { class: `toast ${ok ? "ok" : "err"}`, role: ok ? "status" : "alert" },
    h("div", { class: "toast-title" }, title || (ok ? "Saved" : "Action failed")), message);
  box.append(t);
  setTimeout(() => t.remove(), ok ? 3500 : 7000);
}

export function loadingState(kind = "cards") {
  if (kind === "table") return h("div", { "aria-busy": "true" }, Array.from({ length: 6 }, () => h("div", { class: "skeleton line" })));
  return h("div", { class: "grid grid-3", "aria-busy": "true" }, Array.from({ length: 3 }, () => h("div", { class: "skeleton block" })));
}

export function emptyState(title, text, action) {
  return h("div", { class: "state empty" }, h("div", { class: "state-title" }, title), h("div", { class: "state-text" }, text), action || null);
}

export function errorState(err, retry) {
  const status = err && err.status;
  let hint = "";
  if (status === 503) hint = " The support API or its key is not configured (SUPPORT_API_ENABLED / SUPPORT_API_KEY).";
  else if (status === 404) hint = " The support API may be switched off (SUPPORT_API_ENABLED=false) or the item does not exist.";
  else if (status === 502 || status === 0) hint = " The backend API is not reachable.";
  else if (status === 403) hint = " The selected agent is not allowed to do this.";
  return h("div", { class: "state error", role: "alert" },
    h("div", { class: "state-title" }, status ? `Error ${status}` : "Something went wrong"),
    h("div", { class: "state-text" }, `${((err && err.message) || "Unknown error").replace(/\.$/, "")}.${hint}`),
    retry ? h("button", { class: "btn btn-sm", type: "button", onclick: retry }, "Try again") : null);
}

/** Run an action button: disables it while the backend call runs, toasts the backend's answer. */
export async function runAction(button, fn, successText) {
  if (button) { button.disabled = true; button.classList.add("busy"); }
  try {
    const out = await fn();
    toast(successText);
    return out;
  } catch (err) {
    toast(`${err.message}${err.status ? ` (HTTP ${err.status})` : ""}`, { ok: false });
    return null;
  } finally {
    if (button) { button.disabled = false; button.classList.remove("busy"); }
  }
}

export function select(name, options, value, { placeholder, id } = {}) {
  const el = h("select", { name, id: id || name });
  if (placeholder !== undefined) el.append(h("option", { value: "" }, placeholder));
  for (const opt of options) {
    const [v, text] = Array.isArray(opt) ? opt : [opt, label(opt)];
    el.append(h("option", { value: v, selected: String(v) === String(value ?? "") }, text));
  }
  return el;
}
