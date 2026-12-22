// Case detail page (Milestone 3).
// Layout: header, then tabs (Summary | Chat | Scam check | Updates to user | Notes & history) so one thing shows at a
// time, with the action panel on the right (next step first, less-used actions under More actions).
// Responsibility: everything a human agent needs for one case: header (ref, status, priority, escalation reason),
// incident summary (+ "What Agent 3 knows": the conversation's rolling summary, LangGraph milestone), suspicious messages + extracted links/numbers, Agent 2 verdict / risk / supporting intelligence
// records, Agent 1 triage, Panic Mode incident fields, complaint draft, full conversation, internal notes and the
// audit timeline, plus the action panel (claim, assign, priority, status, notes, incident edits).
// Case follow-ups: "Message to user" (POST /support/cases/<id>/reply -> the user's "update on your case"
// notification) and the follow-up / notification status (what the user was sent, simulated vs real).
// Every action calls the real backend (POST/PATCH /support/cases/<id>/...) and re-reads the case afterwards;
// nothing is changed in the UI unless the backend accepted it. Rendered by app.js for #/cases/<id>.

import { api, currentAgent, getAgents, getMeta, getTeams } from "../api.js";
import { badge, clear, emptyState, errorState, fmtAgo, fmtDate, h, label, loadingState, runAction, select, teamName, toast } from "../ui.js";

const RISK_COLOR = (score) => (score >= 70 ? "#dc2626" : score >= 40 ? "#fbbf24" : "#16a34a");

function section(title, hint, ...body) {
  return h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, title), hint ? h("span", { class: "hint" }, hint) : null), ...body);
}

function foldAfter(n, nodes, what) {
  if (nodes.length <= n) return nodes;
  return [...nodes.slice(0, n), h("details", {}, h("summary", { class: "small", style: { cursor: "pointer", fontWeight: 800, marginBottom: "8px" } }, `Show ${nodes.length - n} ${what}`), nodes.slice(n))];
}

function fold(title, ...body) {
  return h("details", { class: "fold" }, h("summary", {}, title), h("div", {}, body));
}

function kv(pairs) {
  return h("dl", { class: "kv" }, pairs.filter(Boolean).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v ?? "—")]));
}

// ------------------------------------------------------------------ read-only sections

function atAGlance(c) {
  const d = c.complaint_draft || {};
  const got = (f) => { const v = ((c.panic || {}).collected || {})[f]; return v && v.value ? v.value : null; };
  const score = c.risk_score;
  return section("At a glance", null,
    h("div", { class: "grid grid-2" },
      kv([
        ["Fraud type", label(c.scam_category)],
        ["Money lost", d.amount || got("amount_lost") || "Not given"],
        ["Assigned to", c.assigned_agent || "Nobody yet"],
      ]),
      h("div", {},
        h("div", { class: "btn-row", style: { marginBottom: "8px" } }, c.verdict ? badge("verdict", c.verdict) : h("span", { class: "badge muted" }, "No scam check"),
          score == null ? null : h("strong", {}, `Risk ${score} / 100`)),
        score == null ? null : h("div", { class: "risk-track" }, h("div", { class: "risk-fill", style: { width: `${score}%`, background: RISK_COLOR(score) } })))));
}

function caseInfo(c) {
  const conv = c.conversation_info || {};
  return section("Case information", null,
    kv([
      ["Industry", label(c.industry)],
      ["Team", teamName(c.team_code)],
      ["Opened by", label(c.source)],
      ["Reason", c.escalation_reason || "—"],
      ["User", c.contact && c.contact.user_ref ? h("code", { title: "salted hash; no phone number is stored" }, `${c.contact.user_ref.slice(0, 12)}…`) : "—"],
      ["Channel", label((c.contact && c.contact.channel) || conv.channel)],
      ["Language", (c.contact && c.contact.language) || conv.language || "—"],
      ["Chat status", conv.workflow_status ? `${label(conv.workflow_status)}${conv.pending_question ? ` · waiting for ${label(conv.pending_question)}` : ""}` : "—"],
      ["Last activity", conv.last_activity_at ? fmtAgo(conv.last_activity_at) : "—"],
    ]),
    conv.summary ? h("p", { class: "small" }, h("strong", {}, "What Agent 3 knows: "), conv.summary) : null);
}

function suspicious(c) {
  const msgs = c.original_messages || [];
  const inds = c.indicators || [];
  return section("Suspicious messages & links", "links are not clickable on purpose",
    msgs.length
      ? msgs.map((m) => h("div", { class: `msg-quote ${m.kind || ""}` },
          h("div", { class: "msg-meta" }, h("span", { class: "badge muted" }, label(m.kind)), m.verdict ? badge("verdict", m.verdict) : null, fmtDate(m.at)),
          m.text))
      : h("p", { class: "muted" }, "No messages recorded."),
    h("h3", { style: { margin: "14px 0 6px" } }, `Links and numbers found (${inds.length})`),
    inds.length
      ? inds.map((i) => h("div", { class: "indicator" },
          h("span", { class: "badge muted" }, i.kind),
          h("div", {}, h("code", {}, i.value),
            i.official_domain ? h("div", { class: "small muted" }, "Known official domain") : null,
            (i.risk_notes || []).length ? h("div", { class: "risk-notes" }, i.risk_notes.join(" · ")) : null)))
      : h("p", { class: "muted small" }, "No links, numbers or UPI IDs found in the stored messages."),
    (c.evidence && (c.evidence.user_supplied_identifiers || []).length)
      ? h("div", {}, h("h3", { style: { margin: "14px 0 6px" } }, "Identifiers given by the user (unverified)"),
          c.evidence.user_supplied_identifiers.map((x) => h("span", { class: "chip" }, x)))
      : null);
}

function investigation(c) {
  const inv = c.investigation;
  if (!inv) {
    return section("Scam check (Agent 2)", null,
      emptyState("Not investigated", "Agent 2 did not run for this conversation (the user reported an incident or asked for help without forwarding a message)."));
  }
  const score = inv.risk_score ?? 0;
  return section("Scam check (Agent 2)", `confidence ${inv.confidence ?? "—"}`,
    h("div", { class: "risk" },
      h("div", {}, h("div", { class: "risk-score", style: { color: RISK_COLOR(score) } }, String(score)), h("div", { class: "small muted" }, "risk / 100")),
      h("div", { style: { flex: 1 } },
        h("div", { class: "btn-row", style: { marginBottom: "8px" } }, badge("verdict", inv.verdict), h("span", { class: "badge muted" }, label(inv.scam_category))),
        h("div", { class: "risk-track" }, h("div", { class: "risk-fill", style: { width: `${score}%`, background: RISK_COLOR(score) } })))),
    inv.explanation ? h("p", {}, inv.explanation) : null,
    (inv.warning_signs || []).length ? [h("h3", {}, "Warning signs"), h("ul", { class: "list" }, inv.warning_signs.map((w) => h("li", {}, w)))] : null,
    h("h3", { style: { marginTop: "14px", marginBottom: "8px" } }, `Matching scam reports (${(inv.matched_reports || []).length})`),
    (inv.matched_reports || []).length
      ? foldAfter(3, inv.matched_reports.map((r) => h("div", { class: "report" },
          h("div", { class: "report-title" }, r.title || `Record ${r.record_id}`),
          h("div", { class: "report-meta" },
            h("span", { class: `badge ${r.verification_status === "official" ? "s-resolved" : "muted"}` }, label(r.verification_status)),
            r.source_name || "", r.published_at ? `· ${fmtDate(r.published_at)}` : "",
            r.similarity != null ? `· similarity ${Number(r.similarity).toFixed(2)}` : ""),
          r.url && /^https:\/\//.test(r.url) ? h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer", class: "small" }, "Open source advisory ↗") : null)), "more records")
      : h("p", { class: "muted small" }, "No stored intelligence record matched. A user report alone never confirms a scam."),
    (inv.matched_campaigns || []).length ? [h("h3", {}, "Campaigns"), inv.matched_campaigns.map((m) => h("span", { class: "chip" }, `${m.label} · ${m.status}`))] : null,
    (inv.recommended_actions || []).length ? [h("h3", { style: { marginTop: "10px" } }, "Recommended actions"), h("ul", { class: "list" }, inv.recommended_actions.map((a) => h("li", {}, a)))] : null);
}

function triage(c) {
  const t = c.triage;
  if (!t) return section("First check (Agent 1)", null, h("p", { class: "muted" }, "No triage stored."));
  return section("First check (Agent 1)", `${label(t.classifier)}${t.fallback_reason ? ` (${t.fallback_reason})` : ""}`,
    kv([
      ["Intent", label(t.intent)],
      ["Urgency", t.urgency ? badge("priority", t.urgency === "critical" ? "critical" : t.urgency === "high" ? "high" : "low", label(t.urgency)) : "—"],
      ["Language", t.language],
      ["Confidence", t.confidence != null ? String(t.confidence) : "—"],
      ["Route", label(t.route)],
      ["Reason", t.reason],
    ]),
    (t.signals || []).length ? h("div", { style: { marginTop: "10px" } }, t.signals.map((s) => h("span", { class: "chip" }, label(s)))) : null);
}

function panicSection(c, meta) {
  const p = c.panic;
  if (!p) return null;
  const collected = p.collected || {};
  return section("Details from the user", label(p.workflow_status),
    kv(meta.incident_fields.map((f) => {
      const v = collected[f];
      return [label(f), v && v.value ? v.value : h("span", { class: "muted" }, v ? label(v.status) : "Not given yet")];
    })));
}

function complaint(c) {
  const d = c.complaint_draft;
  if (!d) {
    return null; // the Summary tab shows "Details from the user" until a draft exists
  }
  return section("Complaint details", `${label(d.status)}${d.edited_by_support ? ` · edited by ${d.edited_by_support}` : ""}`,
    kv([
      ["Description", d.incident_description], ["Amount", d.amount], ["Payment method", d.payment_method],
      ["Bank / provider", d.bank_or_provider], ["Transaction ref.", d.transaction_reference], ["Date / time", d.incident_datetime],
      ["Identifiers", (d.suspicious_identifiers || []).join(", ") || "—"], ["Credentials shared", d.credentials_shared], ["Actions taken", d.actions_taken],
    ]),
    (d.evidence || []).length ? fold(`Evidence (${d.evidence.length})`, h("ul", { class: "list" }, d.evidence.map((e) => h("li", {}, e)))) : null,
    (d.missing_fields || []).length ? h("p", { class: "small" }, h("strong", {}, "Missing: "), d.missing_fields.map(label).join(", ")) : null,
    null);
}

function conversation(c, conv) {
  return section("Chat with the user", `${conv.total} messages`,
    conv.messages.length
      ? h("div", { class: "chat" }, conv.messages.map((m) => h("div", { class: `bubble ${m.role}` },
          h("div", { class: "bubble-meta" }, m.role === "user" ? "User" : "Red Flag Detector", fmtDate(m.created_at)),
          m.text)))
      : h("p", { class: "muted" }, "No conversation stored for this case."),
    conv.total > conv.messages.length ? h("p", { class: "small muted" }, `Showing the first ${conv.messages.length} of ${conv.total} messages.`) : null);
}

function timeline(c) {
  return section("Activity", "audit trail",
    h("ul", { class: "timeline" }, [...c.events].reverse().map((e) => h("li", {},
      h("div", {}, h("strong", {}, label(e.event_type)), ` by ${e.actor}`),
      h("div", { class: "when" }, `${fmtDate(e.created_at)} · ${fmtAgo(e.created_at)}`)))));
}

// ------------------------------------------------------------------ actions

function actionsPanel(c, ctx, reload) {
  const { me, agents, teams, meta } = ctx;
  const mine = c.assigned_agent === me.handle;
  const isSup = me.role === "supervisor";
  const resolved = c.status === "RESOLVED";
  const blocks = []; // always visible: the next step
  const more = []; // less used, folded

  const post = (path, body, ok, btn) => runAction(btn, () => api(`cases/${c.id}/${path}`, { method: "POST", body }), ok).then((r) => { if (r) reload(); });

  // claim / release
  if (!c.assigned_agent && !resolved) {
    const b = h("button", { class: "btn btn-primary", type: "button" }, "Claim case");
    b.addEventListener("click", () => post("claim", undefined, `${c.case_ref} claimed by ${me.handle}`, b));
    blocks.push(h("div", { class: "action-block" }, b,
      h("div", { class: "perm-note" }, "Claim the case first, then you can update it.")));
  } else if (mine && !resolved) {
    const b = h("button", { class: "btn btn-sm", type: "button" }, "Release case");
    b.addEventListener("click", () => post("assign", {}, `${c.case_ref} released`, b));
    more.push(h("div", { class: "action-block" }, h("div", { class: "action-title" }, "You own this case"), b));
  }

  // assign
  if (!resolved) {
    const agentSel = select("agent_handle", agents.map((a) => [a.handle, a.display_name]), c.assigned_agent, { placeholder: "— unassigned —", id: "assign-agent" });
    const teamSel = select("team_code", teams.map((t) => [t.code, teamName(t.code)]), c.team_code, { id: "assign-team", placeholder: "Keep current team" });
    const reason = h("input", { type: "text", name: "reason", maxlength: 300, placeholder: "Reason (optional)" });
    const b = h("button", { class: "btn btn-sm", type: "button" }, c.assigned_agent ? "Reassign" : "Assign");
    b.addEventListener("click", () => {
      const body = { reason: reason.value.trim() };
      if (teamSel.value && teamSel.value !== c.team_code) body.team_code = teamSel.value;
      if (agentSel.value) body.agent_handle = agentSel.value;
      post("assign", body, `${c.case_ref} assignment updated`, b);
    });
    more.push(h("div", { class: "action-block" }, h("div", { class: "action-title" }, "Assign / reassign"),
      h("label", { class: "field" }, h("span", {}, "Team"), teamSel),
      h("label", { class: "field" }, h("span", {}, "Agent"), agentSel), reason, b,
      h("div", { class: "perm-note" }, isSup ? "Supervisor: you can assign anyone in the case's team." : "Only supervisors can assign; agents may release their own case.")));
  }

  // priority
  {
    const pSel = select("priority", meta.priorities, c.priority, { id: "set-priority" });
    const reason = h("input", { type: "text", name: "reason", minlength: 3, maxlength: 300, placeholder: "Reason (required)" });
    const b = h("button", { class: "btn btn-sm btn-yellow", type: "button" }, "Set priority");
    b.addEventListener("click", () => post("priority", { priority: pSel.value, reason: reason.value.trim() }, `Priority set to ${pSel.value}`, b));
    more.push(h("div", { class: "action-block" }, h("div", { class: "action-title" }, "Priority"), pSel, reason, b,
      h("div", { class: "perm-note" }, "Assigned agent or supervisor. A manual priority stops automatic raises.")));
  }

  // status
  {
    const next = meta.transitions[c.status] || [];
    const sSel = select("status", next, next.includes("RESOLVED") ? "RESOLVED" : next[0], { id: "set-status" });
    const note = h("textarea", { name: "note", maxlength: 2000, placeholder: "Note (required to resolve, min. 5 characters)" });
    const b = h("button", { class: "btn btn-sm btn-primary", type: "button", disabled: !next.length }, "Update status");
    b.addEventListener("click", () => post("status", { status: sSel.value, note: note.value.trim() }, `Status changed to ${label(sSel.value)}`, b));
    blocks.push(h("div", { class: "action-block" }, h("div", { class: "action-title" }, `Status · now ${label(c.status)}`), sSel, note, b));
  }

  return h("aside", { class: "card sticky", "aria-label": "Case actions" },
    h("div", { class: "card-head" }, h("h2", {}, "Actions"), h("span", { class: "hint" }, `as ${me.handle}`)), blocks, fold("More actions", more));
}

function notesSection(c, reload) {
  const body = h("textarea", { name: "body", maxlength: 4000, placeholder: "Internal note (never sent to the user). OTPs / PINs are redacted automatically." });
  const b = h("button", { class: "btn btn-sm btn-primary", type: "button" }, "Add note");
  b.addEventListener("click", async () => {
    if (!body.value.trim()) return;
    const r = await runAction(b, () => api(`cases/${c.id}/notes`, { method: "POST", body: { body: body.value } }), "Note added");
    if (r) reload();
  });
  return section("Internal notes", `${c.notes.length} note${c.notes.length === 1 ? "" : "s"}`,
    c.notes.length ? c.notes.map((n) => h("div", { class: "note" }, h("div", { class: "note-meta" }, `${n.author} · ${fmtDate(n.created_at)}`), n.body))
      : h("p", { class: "muted small" }, "No notes yet."),
    h("div", { class: "stack", style: { gap: "8px" } }, body, h("div", {}, b)));
}

function userMessageSection(c, reload) {
  const body = h("textarea", { name: "message", maxlength: 1500, placeholder: "Message to the user (they get: 'You have received an update on your case'). OTPs / PINs are redacted automatically." });
  const b = h("button", { class: "btn btn-sm btn-primary", type: "button" }, "Send to user");
  const resolved = c.status === "RESOLVED";
  if (resolved) { body.disabled = true; b.disabled = true; }
  b.addEventListener("click", async () => {
    if (body.value.trim().length < 2) return;
    const r = await runAction(b, () => api(`cases/${c.id}/reply`, { method: "POST", body: { message: body.value } }), "Message queued for the user");
    if (r) reload();
  });
  const sent = c.events.filter((e) => e.event_type === "user_message_sent");
  return section("Message to user", resolved ? "reopen the case to message the user" : "sent through the notification outbox",
    sent.length ? sent.map((e) => h("div", { class: "note" }, h("div", { class: "note-meta" }, `${e.actor} · ${fmtDate(e.created_at)}`), (e.details || {}).message || ""))
      : h("p", { class: "muted small" }, "No messages sent to the user yet."),
    h("div", { class: "stack", style: { gap: "8px" } }, body, h("div", {}, b)));
}

function followUpSection(c) {
  const fu = c.follow_up || null;
  const rows = [];
  if (!fu) rows.push(h("p", { class: "muted small" }, "No follow-up planned for this case."));
  else {
    const kv = [["Follow-up", label(fu.status)], fu.status === "scheduled" ? ["Due", fmtDate(fu.due_at)] : null, fu.opted_out ? ["Opted out", "Yes"] : null].filter(Boolean);
    if (fu.needs_attention) rows.push(h("div", { class: "badge panic", style: { marginBottom: "8px" } }, "User says they still need help"));
    rows.push(h("dl", { class: "kv" }, kv.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])));
    (fu.replies || []).slice().reverse().forEach((r) => rows.push(h("div", { class: "note" },
      h("div", { class: "note-meta" }, `user reply · ${label(r.outcome)} · ${fmtDate(r.at)}`), r.text || "")));
  }
  const notes = c.notifications || [];
  rows.push(h("h3", { class: "small muted", style: { margin: "12px 0 6px" } }, `Notifications to the user (${notes.length})`));
  rows.push(notes.length ? h("ul", { class: "timeline" }, [...notes].reverse().map((n) => h("li", {},
      h("div", {}, h("strong", {}, label(n.event)), " ", n.simulated ? h("span", { class: "badge demo" }, "SIMULATED") : null,
        h("span", { class: "muted small" }, ` · ${n.status}`)),
      h("div", { class: "when" }, `${fmtDate(n.created_at)} · ${fmtAgo(n.created_at)}`))))
    : h("p", { class: "muted small" }, "None yet."));
  return section("Follow-up & notifications", "test delivery, not WhatsApp yet", ...rows);
}

function incidentForm(c, ctx, reload) {
  const { meta } = ctx;
  const collected = (c.panic && c.panic.collected) || {};
  const inputs = {};
  const fields = meta.incident_fields.map((f) => {
    const value = (collected[f] && collected[f].value) || "";
    const input = f === "incident_description"
      ? h("textarea", { name: f, maxlength: 1500 }, value)
      : h("input", { type: "text", name: f, value, maxlength: f === "transaction_reference" ? 64 : 500 });
    inputs[f] = [input, value];
    return h("label", { class: `field${f === "incident_description" ? " full" : ""}` }, h("span", {}, label(f)), input);
  });
  const cat = select("scam_category", meta.categories, c.scam_category);
  const ind = select("industry", meta.industries, c.industry);
  const reroute = h("input", { type: "checkbox", name: "reroute" });
  const b = h("button", { class: "btn btn-sm btn-primary", type: "button" }, "Save incident details");
  b.addEventListener("click", async () => {
    const body = {};
    for (const [f, [el, old]] of Object.entries(inputs)) if (el.value.trim() !== old) body[f] = el.value.trim();
    if (cat.value !== c.scam_category) body.scam_category = cat.value;
    if (ind.value !== c.industry) body.industry = ind.value;
    if (reroute.checked) body.reroute = true;
    if (!Object.keys(body).length) { toast("Nothing changed: edit a field first.", { ok: false, title: "No changes" }); return; }
    const r = await runAction(b, () => api(`cases/${c.id}/incident`, { method: "PATCH", body }), "Incident details saved");
    if (r) reload();
  });
  return h("section", { class: "card flat" }, fold(c.status === "RESOLVED" ? "Edit details (reopen the case first)" : "Edit details",
    h("div", {},
      h("div", { class: "form-grid" }, fields,
        h("label", { class: "field" }, h("span", {}, "Fraud category"), cat),
        h("label", { class: "field" }, h("span", {}, "Industry"), ind),
        h("label", { class: "full small", style: { display: "flex", gap: "8px", alignItems: "center", fontWeight: 700 } }, reroute, "Re-run routing after saving (case returns to the queue if the team changes)")),
      h("div", { style: { marginTop: "12px" } }, b),
      h("p", { class: "perm-note" }, "Assigned agent or supervisor. Every change is audited and regenerates the complaint draft."))));
}

// ------------------------------------------------------------------ page

let openTab = { id: null, tab: 0 }; // stays on the same tab when an action re-reads the case

function tabs(id, items) {
  if (openTab.id !== id) openTab = { id, tab: 0 };
  const panels = items.map(([, body], i) => h("div", { class: "stack", role: "tabpanel", id: `panel-${i}`, "aria-labelledby": `tab-${i}` }, body));
  const buttons = items.map(([title], i) => h("button", { class: "tab", type: "button", role: "tab", id: `tab-${i}`, "aria-controls": `panel-${i}` }, title));
  const show = (n) => {
    openTab.tab = n;
    buttons.forEach((b, i) => { b.setAttribute("aria-selected", String(i === n)); b.tabIndex = i === n ? 0 : -1; panels[i].hidden = i !== n; });
  };
  buttons.forEach((b, i) => {
    b.addEventListener("click", () => show(i));
    b.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (step) { const n = (i + step + items.length) % items.length; show(n); buttons[n].focus(); }
    });
  });
  show(openTab.tab);
  return h("div", {}, h("div", { class: "tabs", role: "tablist", "aria-label": "Case sections" }, buttons), panels);
}

export async function renderCase(view, id, isCurrent) {
  clear(view, h("a", { class: "back", href: "#/cases" }, "← All cases"), h("br"), h("br"), loadingState());
  let c, conv, meta, teams, agents;
  try {
    [c, conv, meta, teams, agents] = await Promise.all([
      api(`cases/${id}`), api(`cases/${id}/conversation`, { query: { page_size: 200 } }), getMeta(), getTeams(), getAgents(),
    ]);
  } catch (err) {
    if (isCurrent()) clear(view, h("a", { class: "back", href: "#/cases" }, "← All cases"), h("br"), h("br"), errorState(err, () => renderCase(view, id, isCurrent)));
    return;
  }
  if (!isCurrent()) return;
  const me = agents.find((a) => a.handle === currentAgent()) || { handle: currentAgent(), role: "agent" };
  const ctx = { me, agents, teams, meta };
  const reload = () => renderCase(view, id, isCurrent);

  clear(view,
    h("div", { class: "case-head", style: { marginBottom: "22px" } },
      h("a", { class: "back", href: "#/cases" }, "← All cases"),
      h("div", { class: "case-title" },
        h("h1", {}, c.case_ref), badge("status", c.status), badge("priority", c.priority, `${c.priority} priority`),
        c.panic_mode ? h("span", { class: "badge panic" }, "Panic Mode") : null,
        c.is_demo ? h("span", { class: "badge demo", title: "Created by the demo seed command" }, "Demo data") : null,
        c.previous_case_id ? h("a", { class: "small", href: `#/cases/${c.previous_case_id}` }, `previous case #${c.previous_case_id}`) : null),
      h("div", { class: "small muted" }, `Opened ${fmtAgo(c.created_at)} · updated ${fmtAgo(c.updated_at)}`,
        c.resolved_at ? ` · resolved ${fmtAgo(c.resolved_at)}` : "", c.resolution_note ? ` · "${c.resolution_note}"` : ""),
      (c.follow_up || {}).needs_attention ? h("div", { class: "reason" }, "The user says they still need help.") : null),
    h("div", { class: "split" },
      tabs(id, [
        ["Summary", [atAGlance(c), complaint(c) || panicSection(c, meta), incidentForm(c, ctx, reload)]],
        [`Chat (${conv.total})`, [conversation(c, conv)]],
        ["Scam check", [investigation(c), suspicious(c), triage(c)]],
        ["Updates to user", [userMessageSection(c, reload), followUpSection(c)]],
        [`Notes & history`, [notesSection(c, reload), caseInfo(c), timeline(c)]],
      ]),
      actionsPanel(c, ctx, reload)));
}
