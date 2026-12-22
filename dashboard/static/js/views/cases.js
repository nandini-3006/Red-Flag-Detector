// Cases list page (Milestone 3).
// Responsibility: filters (status, priority, category; industry, team, assignee under More filters) kept in the URL hash,
// the paginated cases table from GET /support/cases, and loading / empty / error states.
// Rendered by app.js for #/cases?...; filter options come from GET /support/meta and /support/teams.

import { api, getMeta, getTeams } from "../api.js";
import { badge, clear, emptyState, errorState, fmtAgo, fmtDate, h, label, loadingState, select, teamName } from "../ui.js";

const FILTERS = ["status", "priority", "industry", "category", "team", "assigned"];
const PAGE_SIZE = 15;

function go(params) {
  const clean = new URLSearchParams();
  for (const [k, v] of params) if (v) clean.set(k, v);
  location.hash = `#/cases${clean.toString() ? `?${clean}` : ""}`;
}

function filterBar(meta, teams, params) {
  const form = h("form", { class: "filters", "aria-label": "Case filters" },
    h("label", { class: "field" }, h("span", {}, "Status"), select("status", meta.statuses, params.get("status"), { placeholder: "Any" })),
    h("label", { class: "field" }, h("span", {}, "Priority"), select("priority", meta.priorities, params.get("priority"), { placeholder: "Any" })),
    h("label", { class: "field" }, h("span", {}, "Category"), select("category", meta.categories, params.get("category"), { placeholder: "Any" })),
    h("div", { class: "btn-row" },
      h("button", { class: "btn btn-sm", type: "button", onclick: () => go([]) }, "Reset")),
    h("details", { class: "fold more-filters", open: ["industry", "team", "assigned"].some((k) => params.get(k)) },
      h("summary", {}, "More filters"),
      h("div", { class: "filters" },
        h("label", { class: "field" }, h("span", {}, "Industry"), select("industry", meta.industries, params.get("industry"), { placeholder: "Any" })),
        h("label", { class: "field" }, h("span", {}, "Team"), select("team", teams.map((t) => [t.code, teamName(t.code)]), params.get("team"), { placeholder: "Any" })),
        h("label", { class: "field" }, h("span", {}, "Assignee"), select("assigned", [["unassigned", "Unassigned"], ["me", "Me"]], params.get("assigned"), { placeholder: "Anyone" })))));
  form.addEventListener("change", () => {
    const data = new FormData(form);
    go(FILTERS.map((k) => [k, data.get(k)]));
  });
  form.addEventListener("submit", (e) => e.preventDefault());
  return form;
}

function row(c) {
  const open = () => { location.hash = `#/cases/${c.id}`; };
  return h("tr", { tabindex: 0, onclick: open, onkeydown: (e) => { if (e.key === "Enter") open(); } },
    h("td", {}, h("span", { class: "case-ref" }, c.case_ref),
      c.is_demo ? h("span", { class: "cell-sub" }, "Demo") : null),
    h("td", {}, label(c.scam_category), h("span", { class: "cell-sub" }, label(c.industry))),
    h("td", {}, badge("priority", c.priority)),
    h("td", {}, c.assigned_agent || h("span", { class: "muted" }, "Unassigned")),
    h("td", {}, badge("status", c.status)),
    h("td", { class: "nowrap", title: fmtDate(c.created_at) }, fmtAgo(c.created_at)));
}

export async function renderCases(view, params, isCurrent) {
  const page = Math.max(1, Number(params.get("page")) || 1);
  const head = h("div", { class: "page-head" },
    h("div", {}, h("div", { class: "eyebrow" }, "Case management"), h("h1", {}, "Support cases"),
      h("div", { class: "page-sub" }, "Sorted by priority, then oldest first.")));
  const filterSlot = h("div", {}, loadingState("table"));
  const tableCard = h("section", { class: "card" }, loadingState("table"));
  clear(view, head, h("section", { class: "card flat", style: { marginBottom: "22px" } }, filterSlot), tableCard);

  try {
    const [meta, teams] = await Promise.all([getMeta(), getTeams()]);
    if (!isCurrent()) return;
    clear(filterSlot, filterBar(meta, teams, params));
  } catch (err) {
    if (isCurrent()) clear(filterSlot, errorState(err, () => renderCases(view, params, isCurrent)));
  }

  let data;
  try {
    const query = { page, page_size: PAGE_SIZE };
    for (const k of FILTERS) if (params.get(k)) query[k] = params.get(k);
    data = await api("cases", { query });
  } catch (err) {
    if (isCurrent()) clear(tableCard, errorState(err, () => renderCases(view, params, isCurrent)));
    return;
  }
  if (!isCurrent()) return;
  const filtered = FILTERS.some((k) => params.get(k));
  if (!data.items.length) {
    clear(tableCard, emptyState(
      filtered ? "No cases match these filters" : "No support cases yet",
      filtered ? "Try removing a filter." : "Cases appear when a user enters Panic Mode or asks for a human. For a demo, run: python -m app.demo.seed_support",
      filtered ? h("button", { class: "btn btn-sm", type: "button", onclick: () => go([]) }, "Clear filters") : null));
    return;
  }
  const setPage = (p) => { const next = new URLSearchParams(params); next.set("page", String(p)); go([...next]); };
  clear(tableCard,
    h("div", { class: "card-head" }, h("h2", {}, `${data.total} case${data.total === 1 ? "" : "s"}`),
      h("span", { class: "hint" }, filtered ? "filtered" : "all statuses")),
    h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Case", "Fraud type", "Priority", "Assigned to", "Status", "Opened"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, data.items.map(row)))),
    h("div", { class: "pager" },
      h("span", { class: "pager-info" }, `Page ${data.page} of ${Math.max(1, data.pages)} · ${data.page_size} per page`),
      h("div", { class: "btn-row" },
        h("button", { class: "btn btn-sm", type: "button", disabled: data.page <= 1, onclick: () => setPage(data.page - 1) }, "← Previous"),
        h("button", { class: "btn btn-sm", type: "button", disabled: data.page >= data.pages, onclick: () => setPage(data.page + 1) }, "Next →"))));
}
