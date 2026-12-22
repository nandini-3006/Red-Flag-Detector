// Overview page (Milestone 3).
// Responsibility: KPI cards (new, critical, in progress, resolved) and workload breakdowns (extra ones folded)
// from GET /support/overview, plus the critical queue from GET /support/cases. Rendered by app.js for #/overview.

import { api } from "../api.js";
import { badge, clear, errorState, fmtAgo, h, label, loadingState, teamName } from "../ui.js";

function kpi(cls, title, value, foot, href) {
  return h("a", { class: `card kpi ${cls}`, href },
    h("div", { class: "kpi-label" }, title), h("div", { class: "kpi-value" }, String(value)), h("div", { class: "kpi-foot" }, foot));
}

function bars(title, hint, data, yellow) {
  const entries = Object.entries(data || {}).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...entries.map(([, n]) => n));
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", {}, title), h("span", { class: "hint" }, hint)),
    entries.length
      ? h("div", { class: "bars" }, entries.map(([k, n]) => h("div", { class: "bar-row" },
          h("span", { title: k }, label(k)),
          h("div", { class: "bar-track" }, h("div", { class: `bar-fill${yellow ? " yellow" : ""}`, style: { width: `${(100 * n) / max}%` } })),
          h("span", { class: "bar-num" }, String(n)))))
      : h("p", { class: "muted" }, "No open cases."));
}

function byTeamName(data) { // older cases sit in area teams (banking MH / DL ...): add them up under one name
  const out = {};
  for (const [code, n] of Object.entries(data || {})) out[teamName(code)] = (out[teamName(code)] || 0) + n;
  return out;
}

export async function renderOverview(view, isCurrent) {
  clear(view,
    h("div", { class: "page-head" }, h("div", {}, h("div", { class: "eyebrow" }, "Support operations"), h("h1", {}, "Overview"))),
    loadingState());
  let ov, critical;
  try {
    [ov, critical] = await Promise.all([
      api("overview"),
      api("cases", { query: { priority: "critical", page_size: 6 } }),
    ]);
  } catch (err) {
    if (isCurrent()) clear(view, h("h1", {}, "Overview"), h("br"), errorState(err, () => renderOverview(view, isCurrent)));
    return;
  }
  if (!isCurrent()) return;
  const s = ov.by_status;
  const open = (s.NEW || 0) + (s.IN_PROGRESS || 0);
  const criticalOpen = critical.items.filter((c) => c.status !== "RESOLVED");

  clear(view,
    h("div", { class: "page-head" },
      h("div", {},
        h("div", { class: "eyebrow" }, "Support operations"),
        h("h1", {}, "Overview"),
        h("div", { class: "page-sub" }, `${open} open of ${ov.total_cases} cases`)),
      h("div", { class: "btn-row" },
        h("a", { class: "btn btn-primary", href: "#/cases" }, "All cases"))),
    h("div", { class: "grid grid-kpi" },
      kpi("new", "New", s.NEW || 0, "waiting for an agent", "#/cases?status=NEW"),
      kpi("critical", "Critical open", ov.by_priority_open.critical || 0, "needs help first", "#/cases?priority=critical"),
      kpi("progress", "In progress", s.IN_PROGRESS || 0, "being worked on", "#/cases?status=IN_PROGRESS"),
      kpi("resolved", "Resolved", s.RESOLVED || 0, `${ov.resolved_last_7_days} in the last 7 days`, "#/cases?status=RESOLVED")),
    h("br"),
    h("div", { class: "grid grid-2" },
      h("section", { class: "card accent", style: { borderTopColor: "#dc2626" } },
        h("div", { class: "card-head" }, h("h2", {}, "Critical queue"), h("a", { class: "small", href: "#/cases?priority=critical" }, "View all")),
        criticalOpen.length
          ? h("div", { class: "table-wrap" }, h("table", {},
              h("thead", {}, h("tr", {}, ["Case", "Fraud type", "Status", "Age"].map((t) => h("th", {}, t)))),
              h("tbody", {}, criticalOpen.map((c) => h("tr", { tabindex: 0, onclick: () => { location.hash = `#/cases/${c.id}`; }, onkeydown: (e) => { if (e.key === "Enter") location.hash = `#/cases/${c.id}`; } },
                h("td", {}, h("span", { class: "case-ref" }, c.case_ref), c.is_demo ? [" ", h("span", { class: "badge demo" }, "Demo")] : null),
                h("td", {}, label(c.scam_category)),
                h("td", {}, badge("status", c.status)),
                h("td", { class: "nowrap muted" }, fmtAgo(c.created_at)))))))
          : h("p", { class: "muted" }, "No critical cases open. 🎉")),
      bars("Open cases by team", "open now", byTeamName(ov.by_team_open), true)),
    h("br"),
    h("details", { class: "fold" }, h("summary", {}, "More breakdowns"),
      h("div", { class: "grid grid-2" },
        bars("Open cases by industry", "", ov.by_industry_open),
        bars("Open cases by priority", "", ov.by_priority_open))));
}
