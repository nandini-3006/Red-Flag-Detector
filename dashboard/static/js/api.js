// Dashboard API client (Milestone 3).
// Responsibility: every call from the browser to the dashboard server's /api proxy (which forwards to
// FastAPI /api/v1/support/* and adds the API key server-side). Sends the acting agent in X-Support-Agent,
// turns error responses into ApiError with the backend's message. Caches /meta and /teams.
// Used by: app.js and every view in views/.

const AGENT_STORAGE = "rfd.supportAgent";

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export function currentAgent() {
  return localStorage.getItem(AGENT_STORAGE) || "demo.supervisor";
}

export function setCurrentAgent(handle) {
  localStorage.setItem(AGENT_STORAGE, handle);
}

export async function api(path, { method = "GET", body, query } = {}) {
  const url = new URL(`/api/${path}`, window.location.origin);
  for (const [k, v] of Object.entries(query || {})) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
  }
  let res;
  try {
    res = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json", "X-Support-Agent": currentAgent() },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Cannot reach the dashboard server. Is it running?");
  }
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text.slice(0, 200) };
  }
  if (!res.ok) {
    let detail = data && data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => `${(d.loc || []).slice(-1)[0] || "field"}: ${d.msg}`).join("; ");
    throw new ApiError(res.status, detail || `HTTP ${res.status}`);
  }
  return data;
}

let metaPromise = null;
export function getMeta() {
  if (!metaPromise) metaPromise = api("meta").catch((e) => { metaPromise = null; throw e; });
  return metaPromise;
}

let teamsPromise = null;
export function getTeams({ fresh = false } = {}) {
  if (!teamsPromise || fresh) teamsPromise = api("teams").catch((e) => { teamsPromise = null; throw e; });
  return teamsPromise;
}

let agentsPromise = null;
export function getAgents({ fresh = false } = {}) {
  if (!agentsPromise || fresh) agentsPromise = api("agents").catch((e) => { agentsPromise = null; throw e; });
  return agentsPromise;
}
