// Dashboard entry point (Milestone 3).
// Responsibility: hash router (#/overview, #/cases?filters, #/cases/<id>), the "acting as" agent selector
// (demo-level identity sent as X-Support-Agent; the backend checks every permission), sidebar state and
// the open-case counter. Loaded by static/index.html; renders views/overview.js, views/cases.js, views/case.js.

import { api, currentAgent, getAgents, setCurrentAgent } from "./api.js";
import { clear, h, label, teamName } from "./ui.js";
import { renderOverview } from "./views/overview.js";
import { renderCases } from "./views/cases.js";
import { renderCase } from "./views/case.js";

const view = document.getElementById("view");
let renderToken = 0;

export function parseHash() {
  const raw = window.location.hash.replace(/^#/, "") || "/overview";
  const [path, qs] = raw.split("?");
  return { path, params: new URLSearchParams(qs || "") };
}

function highlightNav(path, params) {
  let active = "overview";
  if (path.startsWith("/cases")) {
    active = "cases";
    if (params.get("assigned") === "unassigned") active = "queue";
    else if (params.get("assigned") === "me") active = "mine";
    else if (params.get("priority") === "critical" && [...params.keys()].length === 1) active = "critical";
  }
  for (const a of document.querySelectorAll("#nav a")) a.classList.toggle("active", a.dataset.route === active);
}

async function route() {
  const token = ++renderToken;
  const { path, params } = parseHash();
  highlightNav(path, params);
  const isCurrent = () => token === renderToken;
  const caseMatch = path.match(/^\/cases\/(\d+)$/);
  if (caseMatch) await renderCase(view, Number(caseMatch[1]), isCurrent);
  else if (path === "/cases") await renderCases(view, params, isCurrent);
  else await renderOverview(view, isCurrent);
  refreshOpenCount();
}

export function navigate(hash) {
  if (window.location.hash === hash) route();
  else window.location.hash = hash;
}

async function refreshOpenCount() {
  const badge = document.getElementById("nav-open");
  try {
    const ov = await api("overview");
    const open = (ov.by_status.NEW || 0) + (ov.by_status.IN_PROGRESS || 0);
    badge.textContent = String(open);
    badge.hidden = open === 0;
  } catch {
    badge.hidden = true;
  }
}

async function setupAgentSelect() {
  const sel = document.getElementById("agent-select");
  const roleBox = document.getElementById("agent-role");
  try {
    const agents = await getAgents();
    const me = currentAgent();
    if (!agents.some((a) => a.handle === me) && agents.length) setCurrentAgent(agents[0].handle);
    clear(sel, agents.map((a) => h("option", { value: a.handle, selected: a.handle === currentAgent() },
      `${a.display_name} (${a.handle})`)));
    const showRole = () => {
      const a = agents.find((x) => x.handle === sel.value);
      roleBox.textContent = a ? `${label(a.role)} · ${teamName(a.team_code)}` : "";
    };
    showRole();
    sel.addEventListener("change", () => {
      setCurrentAgent(sel.value);
      showRole();
      route();
    });
  } catch (err) {
    clear(sel, h("option", {}, "Unavailable"));
    roleBox.textContent = err.message;
  }
}

window.addEventListener("hashchange", route);
setupAgentSelect().finally(route);
