"use strict";

(() => {
  const state = {
    token: "",
    overview: null,
    selectedRun: null,
    refreshing: false,
    activeSection: "overview",
    findingsOffset: 0,
    findingsLimit: 25,
    findingsRequestId: 0,
    assetsOffset: 0,
    assetsLimit: 25,
    assetsRequestId: 0,
  };
  const byId = (id) => document.getElementById(id);
  const loginPanel = byId("login-panel");
  const dashboard = byId("dashboard");
  const loginError = byId("login-error");
  const overviewError = byId("overview-error");
  const runsBody = byId("runs-body");
  const jobsBody = byId("jobs-body");
  const CATEGORY_LABELS = {
    bug_bounty: "Bug bounty",
    owned_lab: "Owned lab",
    internal_review: "Internal review",
  };

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = String(text);
    return element;
  }

  function controlButton(label, variant, action) {
    const button = node("button", `button ${variant}`);
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", action);
    return button;
  }

  async function runControl(action, runId) {
    const confirmations = {
      cancel: "Cancel this run? If an agent is currently working, it will finish before cancellation takes effect.",
      archive: "Archive this terminal run? It will remain stored and can be restored.",
    };
    if (confirmations[action] && !window.confirm(confirmations[action])) return;
    const notice = byId("control-notice");
    try {
      const result = await request(
        `/control/runs/${encodeURIComponent(runId)}/${action}`,
        { method: "POST" },
      );
      if (action === "resume") {
        notice.textContent = `Hold released. To continue, send /dispatch ${runId} in the originating Telegram chat.`;
      } else if (result.status === "pause_requested") {
        notice.textContent = "Pause requested. The current specialist will finish before the run pauses.";
      } else if (result.status === "cancel_requested") {
        notice.textContent = "Cancellation requested. The current specialist will finish before the run stops.";
      } else if (action === "pause") {
        notice.textContent = "Run paused. To resume, release the hold and send /dispatch in the originating Telegram chat.";
      } else if (action === "cancel") {
        notice.textContent = "Run cancelled. No further workstreams will be dispatched.";
      } else if (action === "archive") {
        notice.textContent = "Run archived. Its history remains available and can be restored.";
      } else {
        notice.textContent = "Run restored to the active records.";
      }
      notice.hidden = false;
      await refreshOverview();
      await loadRun(runId, false);
    } catch (error) {
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      notice.textContent = error.message;
      notice.hidden = false;
    }
  }

  function formatDate(value) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
  }

  function statusLabel(status) {
    return String(status || "unknown").replaceAll("_", " ");
  }

  function pill(status) {
    const label = statusLabel(status);
    return node("span", `pill ${String(status || "").toLowerCase().replace(/[^a-z0-9_-]/g, "")}`, label);
  }

  async function request(path, options = {}) {
    const headers = { Authorization: `Bearer ${state.token}`, Accept: "application/json" };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method: options.method || "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(data.detail || `Request failed (${response.status})`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function showLocked(message = "") {
    state.token = "";
    state.overview = null;
    state.selectedRun = null;
    state.findingsOffset = 0;
    state.findingsRequestId += 1;
    state.assetsOffset = 0;
    state.assetsRequestId += 1;
    byId("findings-body").replaceChildren();
    byId("assets-body").replaceChildren();
    byId("asset-summary").replaceChildren();
    byId("admin-token").value = "";
    dashboard.hidden = true;
    loginPanel.hidden = false;
    byId("connection-state").classList.remove("online");
    byId("connection-label").textContent = "Locked";
    byId("refresh-button").disabled = true;
    byId("logout-button").hidden = true;
    loginError.textContent = message;
    loginError.hidden = !message;
  }

  function renderSummary(data) {
    const statuses = new Map((data.run_statuses || []).map((item) => [item.status, Number(item.count)]));
    const totals = data.totals || {};
    const values = [
      ["Total runs", totals.total_runs || 0, "◷", "All recorded program runs"],
      ["Active runs", totals.active_runs || 0, "↗", "Currently in the pipeline"],
      ["Paused runs", totals.paused_runs || 0, "Ⅱ", "Held for operator review"],
      ["Running agents", totals.running_agent_jobs || 0, "⌘", "Workers executing now"],
      ["Validated findings", totals.validated_findings || 0, "✓", "Independently reproduced"],
      ["Awaiting approval", statuses.get("awaiting_approval") || 0, "◉", "Requires Telegram review"],
    ];
    const cards = byId("summary-cards");
    cards.replaceChildren(...values.map(([label, value, icon, footnote]) => {
      const card = node("div", "stat-card");
      const top = node("div", "stat-top");
      top.append(node("div", "stat-label", label), node("span", "stat-icon", icon));
      card.append(top, node("div", "stat-value", value), node("div", "stat-footnote", footnote));
      return card;
    }));
    byId("nav-run-count").textContent = totals.total_runs || 0;

    const select = byId("status-filter");
    const current = select.value;
    select.replaceChildren(node("option", "", "All statuses"));
    select.firstChild.value = "";
    [...statuses.keys()].sort().forEach((status) => {
      const option = node("option", "", `${statusLabel(status)} (${statuses.get(status)})`);
      option.value = status;
      select.append(option);
    });
    select.value = statuses.has(current) ? current : "";
    const categorySelect = byId("category-filter");
    const currentCategory = categorySelect.value;
    const categories = [...new Set((data.templates || []).map((template) => template.category))].sort();
    categorySelect.replaceChildren(node("option", "", "All categories"));
    categorySelect.firstChild.value = "";
    categories.forEach((category) => {
      const option = node("option", "", CATEGORY_LABELS[category] || category);
      option.value = category;
      categorySelect.append(option);
    });
    categorySelect.value = categories.includes(currentCategory) ? currentCategory : "";
    renderStatusDistribution(statuses);
    renderQueueOverview(data.recent_agent_jobs || [], totals.running_agent_jobs || 0);
    renderTemplates(data.templates || []);
  }

  function renderStatusDistribution(statuses) {
    const chart = byId("status-chart");
    const entries = [...statuses.entries()].sort((a, b) => b[1] - a[1]);
    const total = entries.reduce((sum, [, count]) => sum + count, 0);
    if (!total) {
      chart.replaceChildren(node("p", "chart-empty", "Run status data will appear here when runs are recorded."));
      return;
    }
    chart.replaceChildren(...entries.map(([status, count]) => {
      const row = node("div", "status-row");
      const track = node("progress", `status-track ${String(status).toLowerCase().replace(/[^a-z0-9_-]/g, "")}`);
      track.max = total;
      track.value = count;
      track.setAttribute("aria-label", `${statusLabel(status)}: ${count} of ${total} runs`);
      row.append(node("span", "status-row-label", statusLabel(status)), track, node("span", "status-row-count", count));
      return row;
    }));
  }

  function renderQueueOverview(jobs, runningTotal) {
    const running = Number(runningTotal);
    const failed = jobs.filter((job) => job.status === "failed").length;
    const completed = jobs.filter((job) => job.status === "completed").length;
    const queue = byId("queue-overview");
    queue.replaceChildren(
      ...[
        ["Running", running, "is-running"],
        ["Completed", completed, ""],
        ["Failed · latest 100", failed, "is-failed"],
      ].map(([label, value, className]) => {
        const metric = node("div", "queue-metric");
        metric.append(node("div", `queue-value ${className}`, value), node("div", "queue-label", label));
        return metric;
      }),
      node("div", "queue-caption", "Completion and failure counts are based on the latest 100 recorded jobs."),
    );
  }

  function matchesFilter(run) {
    const query = byId("run-search").value.trim().toLowerCase();
    const status = byId("status-filter").value;
    const archive = byId("archive-filter").value;
    const category = byId("category-filter").value;
    const content = `${run.id} ${run.handle} ${run.platform} ${run.status}`.toLowerCase();
    const archived = Boolean(run.archived_at);
    return (!query || content.includes(query)) &&
      (!status || run.status === status) &&
    (!category || run.category === category) &&
      (archive === "all" || (archive === "archived" ? archived : !archived));
  }

  function renderRuns() {
    if (!state.overview) return;
    const visible = (state.overview.runs || []).filter(matchesFilter);
    byId("run-count").textContent = `${visible.length} shown`;
    byId("empty-runs").hidden = visible.length > 0;
    runsBody.replaceChildren(...visible.map((run) => {
      const row = node("tr", state.selectedRun === run.id ? "selected" : "");
      row.dataset.runId = run.id;
      row.tabIndex = 0;
      row.setAttribute("aria-label", `Open run for ${run.handle} on ${run.platform}, status ${statusLabel(run.status)}`);
      const program = node("td");
      program.append(node("div", "program", `${run.handle} · ${run.platform}`), node("div", "subline", run.id));
      program.append(node("div", "subline", `${CATEGORY_LABELS[run.category] || run.category} · ${templateName(run.template_id)}`));
      const status = node("td");
      status.append(pill(run.status));
      if (run.archived_at) status.append(node("div", "subline", "Archived"));
      const jobCount = Number(run.agent_job_count || 0);
      const runningCount = Number(run.running_job_count || 0);
      const jobs = node("td", "");
      jobs.append(node("strong", "", jobCount), node("div", "subline", `${runningCount} running`));
      const findings = node("td", "");
      findings.append(node("strong", "", `${run.validated_count || 0} / ${run.finding_count || 0}`), node("div", "subline", "validated"));
      const actionCell = node("td", "");
      const action = node("button", "table-action");
      action.type = "button";
      action.setAttribute("aria-label", `View run ${run.handle}`);
      action.append(node("span", "", "↗"));
      action.addEventListener("click", (event) => {
        event.stopPropagation();
        loadRun(run.id);
      });
      actionCell.append(action);
      row.append(
        program,
        status,
        jobs,
        findings,
        node("td", "", formatDate(run.updated_at)),
        actionCell,
      );
      row.addEventListener("click", () => loadRun(run.id));
      row.addEventListener("keydown", (event) => {
        if (event.target === row && (event.key === "Enter" || event.key === " ")) {
          event.preventDefault();
          loadRun(run.id);
        }
      });
      return row;
    }));
  }

  function section(title, content, emptyMessage) {
    const wrapper = node("section");
    wrapper.append(node("h3", "section-title", title), content);
    if (!content.childElementCount) content.append(node("p", "detail-empty", emptyMessage));
    return wrapper;
  }

  function card(title, status, description, details) {
    const item = node("article", "item-card");
    const header = node("div", "item-card-header");
    header.append(node("strong", "", title));
    if (status) header.append(pill(status));
    item.append(header);
    if (description) item.append(node("p", "", description));
    if (details) {
      const disclosure = node("details");
      disclosure.append(node("summary", "", "View details"));
      disclosure.append(node("pre", "", details));
      item.append(disclosure);
    }
    return item;
  }

  function renderRun(data) {
    const root = byId("run-detail");
    const run = data.run;
    const content = node("div", "detail-content");
    const title = node("div", "detail-title");
    title.append(node("div", "eyebrow", "RUN DETAILS"), node("h2", "", `${run.handle} · ${run.platform}`), node("div", "subline", run.id));
    content.append(title);
    const controls = node("div", "run-controls");
    const activeStatuses = ["planned", "testing"];
    const terminalStatuses = ["test_failed", "no_findings", "rejected", "submitted", "cancelled"];
    if (["planned", "testing"].includes(run.status)) {
      controls.append(controlButton("Pause", "secondary", () => runControl("pause", run.id)));
    }
    if (run.status === "paused") {
      controls.append(controlButton("Release hold", "secondary", () => runControl("resume", run.id)));
    }
    if ([...activeStatuses, "pause_requested", "cancel_requested", "paused"].includes(run.status)) {
      controls.append(controlButton("Cancel run", "danger", () => runControl("cancel", run.id)));
    }
    if (terminalStatuses.includes(run.status) && !run.archived_at) {
      controls.append(controlButton("Archive", "secondary", () => runControl("archive", run.id)));
    }
    if (run.archived_at) {
      controls.append(controlButton("Restore", "secondary", () => runControl("restore", run.id)));
    }
    if (controls.childElementCount) content.append(controls);

    const workstreamNames = Array.isArray(run.workstreams)
      ? run.workstreams.join(", ")
      : run.workstreams && typeof run.workstreams === "object"
        ? Object.keys(run.workstreams).join(", ")
        : (run.workstreams || "—");
    const meta = node("div", "meta-grid");
    [
      ["Status", run.status],
      ["Category", CATEGORY_LABELS[run.category] || run.category],
      ["Template", templateName(run.template_id)],
      ["Created", formatDate(run.created_at)],
      ["Updated", formatDate(run.updated_at)],
      ["In-scope assets found", data.assets_count],
      ["Automation policy", run.automation_confirmed ? "Confirmed" : "Not confirmed"],
      ["Workstreams", workstreamNames],
    ].forEach(([label, value]) => {
      const item = node("div", "meta-item");
      item.append(node("span", "", label));
      item.append(label === "Status" ? pill(value) : node("strong", "", value));
      meta.append(item);
    });
    content.append(meta);

    content.append(renderCoverage(data.coverage || {}));
    const assets = node("div", "item-list");
    (data.assets || []).forEach((asset) => assets.append(card(
      asset.value,
      asset.type,
      `Recorded ${formatDate(asset.created_at)}`,
    )));
    if (Number(data.assets_count || 0) > (data.assets || []).length) {
      assets.append(node("p", "detail-empty", `Showing the latest ${(data.assets || []).length} of ${data.assets_count} recorded assets. Use the Assets view to search the full inventory.`));
    }
    content.append(section(`Asset inventory (${data.assets_count || 0})`, assets, "No validated assets have been recorded for this run."));

    const jobs = node("div", "item-list");
    (data.jobs || []).forEach((job) => jobs.append(card(
      `${job.role} · ${job.task}`,
      job.status,
      `${job.id} · ${job.process} · ${formatDate(job.started_at)}${job.completed_at ? ` – ${formatDate(job.completed_at)}` : ""}${job.error ? ` · ${job.error}` : ""}`,
    )));
    content.append(section("Agent jobs", jobs, "No agent jobs are recorded for this run."));

    const findings = node("div", "item-list");
    (data.findings || []).forEach((finding) => {
      const reportText = finding.report?.submission
        ? `${finding.report.submission.title}\n\n${finding.report.submission.description}`
        : "";
      const item = card(
        finding.title,
        finding.status,
        `${finding.asset} · ${finding.source_role}${finding.confidence === null ? "" : ` · confidence ${finding.confidence}`}${finding.validator_notes ? `\n${finding.validator_notes}` : ""}`,
        reportText || finding.description,
      );
      if (finding.evidence?.length) item.append(node("div", "subline", `Evidence references: ${finding.evidence.join(", ")}`));
      findings.append(item);
    });
    content.append(section(`Findings (${(data.findings || []).length})`, findings, "No findings have been recorded for this run."));

    const evidence = node("div", "item-list");
    (data.evidence || []).forEach((item) => evidence.append(card(
      `${item.kind} · ${item.id}`,
      "",
      `${formatDate(item.created_at)}${item.metadata?.content_type ? ` · ${item.metadata.content_type}` : ""}`,
    )));
    content.append(section(`Evidence index (${(data.evidence || []).length} latest)`, evidence, "No evidence metadata is available for this run."));

    content.append(renderRelations(run, data.related_runs || []));

    const timeline = node("div", "timeline");
    (data.audit_events || []).forEach((event) => {
      const item = node("div", "event");
      item.append(node("strong", "", event.event));
      const eventData = JSON.stringify(event.data || {});
      if (eventData !== "{}") item.append(node("div", "subline", eventData));
      item.append(node("time", "", formatDate(event.created_at)));
      timeline.append(item);
    });
    content.append(section("Audit history", timeline, "No audit events are available for this run."));
    root.replaceChildren(content);
    renderRuns();
  }

  function renderCoverage(coverage) {
    const wrapper = node("section", "coverage-section");
    wrapper.append(node("h3", "section-title", "Planned workstream coverage"));
    const planned = Number(coverage.planned_workstreams || 0);
    const completed = Number(coverage.completed_workstreams || 0);
    const progress = node("progress", "coverage-progress");
    progress.max = planned || 1;
    progress.value = completed;
    progress.setAttribute("aria-label", `${completed} of ${planned} planned workstreams completed`);
    const summary = node("div", "coverage-summary");
    summary.append(
      node("strong", "", `${completed} / ${planned} complete`),
      node("span", "", `${Number(coverage.progress_percent || 0)}%`),
    );
    wrapper.append(summary, progress);

    const items = node("div", "coverage-list");
    (coverage.items || []).forEach((item) => {
      const details = node("article", "coverage-item");
      const header = node("div", "item-card-header");
      header.append(node("strong", "", item.role), pill(item.status));
      details.append(header);
      details.append(node(
        "div",
        "subline",
        item.targets_count ? `${item.targets_count} authorized target${item.targets_count === 1 ? "" : "s"} assigned` : "No targets assigned",
      ));
      if (item.targets?.length) {
        details.append(node("div", "coverage-targets", item.targets.join("\n")));
      }
      if (item.targets_truncated) {
        details.append(node("div", "subline", "Target list truncated to the first 100 entries."));
      }
      items.append(details);
    });
    wrapper.append(items);
    wrapper.append(node("p", "coverage-note", coverage.note || "Progress reflects completed planned workstreams only."));
    return wrapper;
  }

  function templateName(templateId) {
    const template = (state.overview?.templates || []).find((item) => item.id === templateId);
    return template ? template.name : (templateId || "Default");
  }

  function renderTemplates(templates) {
    const list = byId("template-list");
    const available = templates || [];
    byId("template-count").textContent = `${available.length} available`;
    byId("empty-templates").hidden = available.length > 0;
    list.replaceChildren(...available.map((template) => {
      const card = node("article", "template-card");
      const header = node("div", "template-card-header");
      header.append(node("strong", "", template.name), pill(template.category));
      card.append(header, node("code", "template-id", template.id));
      if (template.description) card.append(node("p", "", template.description));
      if (!template.built_in) {
        card.append(controlButton("Delete", "danger", () => deleteTemplate(template.id)));
      }
      return card;
    }));
  }

  function renderRelations(run, relations) {
    const list = node("div", "item-list");
    if (!relations.length) {
      list.append(node("p", "detail-empty", "No linked engagements."));
    }
    relations.forEach((relation) => {
      const relationName = relation.relation_type === "follow_up_of"
        ? (relation.source_run_id === run.id ? "Follow-up of" : "Followed by")
        : "Related to";
      const item = node("article", "item-card");
      const header = node("div", "item-card-header");
      header.append(
        node("strong", "", `${relationName} · ${relation.other_handle} · ${relation.other_platform}`),
        pill(relation.other_status),
      );
      item.append(header, node("div", "subline", relation.other_run_id));
      const actions = node("div", "run-controls");
      actions.append(controlButton("Open run", "secondary", () => loadRun(relation.other_run_id)));
      actions.append(controlButton("Unlink", "danger", () => removeRelation(
        relation.source_run_id,
        relation.target_run_id,
        relation.relation_type,
        run.id,
      )));
      item.append(actions);
      list.append(item);
    });

    const form = node("form", "relation-form");
    const idLabel = node("label", "", "Related run ID");
    const idInput = node("input");
    idInput.required = true;
    idInput.maxLength = 36;
    idInput.placeholder = "Paste a run UUID";
    idInput.setAttribute("aria-label", "Related run ID");
    idLabel.append(idInput);
    const typeLabel = node("label", "", "Relationship");
    const typeSelect = node("select");
    [["related_to", "Related to"], ["follow_up_of", "Follow-up of"]].forEach(([value, label]) => {
      const option = node("option", "", label);
      option.value = value;
      typeSelect.append(option);
    });
    typeSelect.setAttribute("aria-label", "Relationship type");
    typeLabel.append(typeSelect);
    const submit = controlButton("Link run", "secondary", () => {});
    submit.type = "submit";
    form.append(idLabel, typeLabel, submit);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      addRelation(run.id, idInput.value.trim(), typeSelect.value);
    });
    list.append(form);
    return section("Related engagements", list, "No linked engagements.");
  }

  async function addRelation(runId, relatedRunId, relationType) {
    if (!relatedRunId || relatedRunId === runId) {
      byId("control-notice").textContent = "Enter a different run ID to create a relationship.";
      byId("control-notice").hidden = false;
      return;
    }
    await saveRelation(
      `/control/runs/${encodeURIComponent(runId)}/relations`,
      { method: "POST", body: { related_run_id: relatedRunId, relation_type: relationType } },
      runId,
      "Related engagement linked.",
    );
  }

  async function removeRelation(sourceRunId, targetRunId, relationType, currentRunId) {
    if (!window.confirm("Remove this engagement link?")) return;
    await saveRelation(
      `/control/runs/${encodeURIComponent(sourceRunId)}/relations/${encodeURIComponent(targetRunId)}?relation_type=${encodeURIComponent(relationType)}`,
      { method: "DELETE" },
      currentRunId,
      "Engagement link removed.",
    );
  }

  async function saveRelation(path, options, runId, successMessage) {
    const notice = byId("control-notice");
    try {
      const result = await request(path, options);
      notice.textContent = result.created === false ? "That engagement link already exists." : successMessage;
      notice.hidden = false;
      await refreshOverview();
      await loadRun(runId, false);
    } catch (error) {
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      notice.textContent = error.message;
      notice.hidden = false;
    }
  }

  async function deleteTemplate(templateId) {
    if (!window.confirm("Delete this template? Templates used by runs cannot be deleted.")) return;
    const notice = byId("control-notice");
    try {
      await request(`/control/templates/${encodeURIComponent(templateId)}`, { method: "DELETE" });
      notice.textContent = "Template deleted.";
      notice.hidden = false;
      await refreshOverview();
    } catch (error) {
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      notice.textContent = error.message;
      notice.hidden = false;
    }
  }

  function renderJobs(jobs) {
    byId("job-count").textContent = `${jobs.length} recent`;
    byId("empty-jobs").hidden = jobs.length > 0;
    jobsBody.replaceChildren(...jobs.map((job) => {
      const row = node("tr");
      row.dataset.runId = job.run_id;
      row.tabIndex = 0;
      row.setAttribute("aria-label", `Open run for ${job.role} job: ${job.task}`);
      const agent = node("td");
      agent.append(node("strong", "", job.role), node("div", "subline", job.id));
      const status = node("td");
      status.append(pill(job.status));
      const task = node("td", "");
      task.append(node("strong", "", job.task));
      const run = node("td", "");
      run.append(node("span", "run-id", job.run_id));
      const actionCell = node("td", "");
      const action = node("button", "table-action");
      action.type = "button";
      action.setAttribute("aria-label", `Open run ${job.run_id}`);
      action.append(node("span", "", "↗"));
      action.addEventListener("click", (event) => {
        event.stopPropagation();
        loadRun(job.run_id);
      });
      actionCell.append(action);
      row.append(agent, task, run, status, node("td", "", formatDate(job.started_at)), actionCell);
      row.addEventListener("click", () => loadRun(job.run_id));
      row.addEventListener("keydown", (event) => {
        if (event.target === row && (event.key === "Enter" || event.key === " ")) {
          event.preventDefault();
          loadRun(job.run_id);
        }
      });
      return row;
    }));
  }

  function renderFindings(data) {
    const findings = data.findings || [];
    const total = Number(data.total || 0);
    const limit = Number(data.limit || state.findingsLimit);
    const offset = Number(data.offset || 0);
    const body = byId("findings-body");
    body.replaceChildren(...findings.map((finding) => {
      const row = node("tr");
      const title = node("td");
      title.dataset.label = "Finding";
      title.append(
        node("strong", "", finding.title),
        node("div", "subline", finding.asset),
        node("div", "subline", `${finding.source_role} · ${finding.id}`),
      );
      const run = node("td");
      run.dataset.label = "Run";
      run.append(
        node("strong", "", `${finding.run_handle} · ${finding.platform}`),
        node("div", "subline", finding.run_id),
      );
      if (finding.archived_at) run.append(node("div", "subline", "Archived run"));
      const status = node("td");
      status.dataset.label = "Status";
      status.append(pill(finding.status));
      const confidence = typeof finding.confidence === "number"
        ? `${Math.round(finding.confidence * 100)}%`
        : "—";
      const confidenceCell = node("td", "", confidence);
      confidenceCell.dataset.label = "Confidence";
      const updatedCell = node("td", "", formatDate(finding.updated_at));
      updatedCell.dataset.label = "Updated";
      const action = controlButton("Open run", "secondary", () => loadRun(finding.run_id));
      const actionCell = node("td");
      actionCell.dataset.label = "Action";
      actionCell.append(action);
      row.append(
        title,
        run,
        status,
        confidenceCell,
        updatedCell,
        actionCell,
      );
      return row;
    }));
    byId("findings-count").textContent = `${total} total`;
    byId("nav-findings-count").textContent = total;
    byId("empty-findings").hidden = findings.length > 0;
    byId("findings-page-label").textContent = total
      ? `${offset + 1}–${Math.min(offset + limit, total)} of ${total} findings`
      : "No findings";
    byId("findings-prev").disabled = offset <= 0;
    byId("findings-next").disabled = offset + limit >= total;
  }

  function renderAssets(data) {
    const assets = data.assets || [];
    const total = Number(data.total || 0);
    const unique = Number(data.unique_count || 0);
    const limit = Number(data.limit || state.assetsLimit);
    const offset = Number(data.offset || 0);
    const body = byId("assets-body");
    body.replaceChildren(...assets.map((asset) => {
      const row = node("tr");
      const value = node("td");
      value.dataset.label = "Asset";
      value.append(node("strong", "", asset.value));
      const type = node("td", "", asset.type);
      type.dataset.label = "Type";
      const run = node("td");
      run.dataset.label = "Run";
      run.append(
        node("strong", "", `${asset.run_handle} · ${asset.platform}`),
        node("div", "subline", asset.run_id),
      );
      if (asset.archived_at) run.append(node("div", "subline", "Archived run"));
      const recorded = node("td", "", formatDate(asset.created_at));
      recorded.dataset.label = "Recorded";
      const action = node("td");
      action.dataset.label = "Action";
      action.append(controlButton("Open run", "secondary", () => loadRun(asset.run_id)));
      row.append(value, type, run, recorded, action);
      return row;
    }));
    byId("assets-count").textContent = `${total} assets`;
    byId("nav-asset-count").textContent = total;
    byId("asset-summary").replaceChildren(
      assetMetric("Asset records", total, "Observed by scoped runs"),
      assetMetric("Unique values", unique, "Across the current filters"),
    );
    byId("empty-assets").hidden = assets.length > 0;
    byId("assets-page-label").textContent = total
      ? `${offset + 1}–${Math.min(offset + limit, total)} of ${total} assets`
      : "No assets";
    byId("assets-prev").disabled = offset <= 0;
    byId("assets-next").disabled = offset + limit >= total;
  }

  function assetMetric(label, value, note) {
    const metric = node("div", "asset-metric");
    metric.append(node("span", "", label), node("strong", "", value), node("small", "", note));
    return metric;
  }

  async function loadFindings(offset = state.findingsOffset) {
    if (!state.token) return;
    state.findingsOffset = Math.max(0, offset);
    const requestId = ++state.findingsRequestId;
    const params = new URLSearchParams({
      limit: String(state.findingsLimit),
      offset: String(state.findingsOffset),
    });
    const query = byId("finding-search").value.trim();
    const status = byId("finding-status-filter").value;
    if (query) params.set("q", query);
    if (status) params.set("status", status);
    byId("findings-error").hidden = true;
    try {
      const data = await request(`/control/dashboard/findings?${params}`);
      if (requestId !== state.findingsRequestId) return;
      renderFindings(data);
    } catch (error) {
      if (requestId !== state.findingsRequestId) return;
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      byId("findings-error").textContent = error.message;
      byId("findings-error").hidden = false;
    }
  }

  async function loadAssets(offset = state.assetsOffset) {
    if (!state.token) return;
    state.assetsOffset = Math.max(0, offset);
    const requestId = ++state.assetsRequestId;
    const params = new URLSearchParams({
      limit: String(state.assetsLimit),
      offset: String(state.assetsOffset),
    });
    const query = byId("asset-search").value.trim();
    const assetType = byId("asset-type-filter").value.trim();
    if (query) params.set("q", query);
    if (assetType) params.set("asset_type", assetType);
    byId("assets-error").hidden = true;
    try {
      const data = await request(`/control/dashboard/assets?${params}`);
      if (requestId !== state.assetsRequestId) return;
      renderAssets(data);
    } catch (error) {
      if (requestId !== state.assetsRequestId) return;
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      byId("assets-error").textContent = error.message;
      byId("assets-error").hidden = false;
    }
  }

  async function refreshOverview() {
    if (!state.token || state.refreshing) return;
    state.refreshing = true;
    byId("refresh-button").disabled = true;
    byId("refresh-button").setAttribute("aria-busy", "true");
    try {
      const data = await request("/control/dashboard");
      state.overview = data;
      renderSummary(data);
      renderRuns();
      renderJobs(data.recent_agent_jobs || []);
      byId("last-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
      overviewError.hidden = true;
      if (state.selectedRun) {
        const stillExists = (data.runs || []).some((run) => run.id === state.selectedRun);
        if (stillExists) await loadRun(state.selectedRun, false);
        else {
          state.selectedRun = null;
          renderEmptyRun();
        }
      }
      if (state.activeSection === "findings-section") {
        await loadFindings(state.findingsOffset);
      }
      if (state.activeSection === "assets-section") {
        await loadAssets(state.assetsOffset);
      }
    } catch (error) {
      if (error.status === 401) showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
      else {
        overviewError.textContent = error.message;
        overviewError.hidden = false;
      }
    } finally {
      state.refreshing = false;
      byId("refresh-button").disabled = !state.token;
      byId("refresh-button").removeAttribute("aria-busy");
    }
  }

  async function loadRun(runId, markSelected = true) {
    if (markSelected) state.selectedRun = runId;
    overviewError.hidden = true;
    try {
      const data = await request(`/control/dashboard/runs/${encodeURIComponent(runId)}`);
      renderRun(data);
      if (markSelected) byId("run-detail").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (error) {
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      overviewError.textContent = error.message;
      overviewError.hidden = false;
    }
  }

  function renderEmptyRun() {
    const empty = node("div", "empty-state");
    empty.append(
      node("span", "empty-icon", "↗"),
      node("h2", "", "Select a run to inspect"),
      node("p", "", "Run details include scope-validated assets, planned workstream coverage, findings, evidence metadata, and the audit timeline."),
    );
    byId("run-detail").replaceChildren(empty);
  }

  async function createTemplate(event) {
    event.preventDefault();
    const notice = byId("control-notice");
    try {
      const template = await request("/control/templates", {
        method: "POST",
        body: {
          name: byId("template-name").value.trim(),
          category: byId("template-category").value,
          description: byId("template-description").value.trim(),
        },
      });
      byId("template-form").reset();
      notice.textContent = `Template created. Use ID ${template.id} with /target PROGRAM_URL ${template.id}.`;
      notice.hidden = false;
      await refreshOverview();
    } catch (error) {
      if (error.status === 401) {
        showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
        return;
      }
      notice.textContent = error.message;
      notice.hidden = false;
    }
  }

  byId("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const token = byId("admin-token").value.trim();
    if (!token) return;
    state.token = token;
    loginError.hidden = true;
    const submit = byId("login-form").querySelector('button[type="submit"]');
    submit.disabled = true;
    try {
      const data = await request("/control/dashboard");
      state.overview = data;
      loginPanel.hidden = true;
      dashboard.hidden = false;
      byId("connection-state").classList.add("online");
      byId("connection-label").textContent = "Connected";
      byId("refresh-button").disabled = false;
      byId("logout-button").hidden = false;
      renderSummary(data);
      renderRuns();
      renderJobs(data.recent_agent_jobs || []);
      byId("last-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
      await loadFindings(0);
      await loadAssets(0);
    } catch (error) {
      showLocked(error.status === 401 ? "Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again." : error.message);
    } finally {
      submit.disabled = false;
    }
  });

  byId("refresh-button").addEventListener("click", refreshOverview);
  byId("logout-button").addEventListener("click", () => showLocked());
  byId("run-search").addEventListener("input", renderRuns);
  byId("status-filter").addEventListener("change", renderRuns);
  byId("archive-filter").addEventListener("change", renderRuns);
  byId("category-filter").addEventListener("change", renderRuns);
  byId("template-form").addEventListener("submit", createTemplate);
  let findingSearchTimer;
  byId("finding-search").addEventListener("input", () => {
    window.clearTimeout(findingSearchTimer);
    findingSearchTimer = window.setTimeout(() => loadFindings(0), 250);
  });
  byId("finding-status-filter").addEventListener("change", () => loadFindings(0));
  byId("findings-prev").addEventListener("click", () => {
    loadFindings(state.findingsOffset - state.findingsLimit);
  });
  byId("findings-next").addEventListener("click", () => {
    loadFindings(state.findingsOffset + state.findingsLimit);
  });
  let assetSearchTimer;
  byId("asset-search").addEventListener("input", () => {
    window.clearTimeout(assetSearchTimer);
    assetSearchTimer = window.setTimeout(() => loadAssets(0), 250);
  });
  byId("asset-type-filter").addEventListener("input", () => {
    window.clearTimeout(assetSearchTimer);
    assetSearchTimer = window.setTimeout(() => loadAssets(0), 250);
  });
  byId("assets-prev").addEventListener("click", () => {
    loadAssets(state.assetsOffset - state.assetsLimit);
  });
  byId("assets-next").addEventListener("click", () => {
    loadAssets(state.assetsOffset + state.assetsLimit);
  });
  document.querySelectorAll(".nav-link").forEach((link) => {
    link.addEventListener("click", () => {
      document.querySelectorAll(".nav-link").forEach((item) => {
        item.classList.remove("active");
        item.removeAttribute("aria-current");
      });
      link.classList.add("active");
      link.setAttribute("aria-current", "page");
      state.activeSection = link.getAttribute("href").slice(1);
      if (state.activeSection === "findings-section") {
        loadFindings(state.findingsOffset);
      }
      if (state.activeSection === "assets-section") {
        loadAssets(state.assetsOffset);
      }
    });
  });
  window.setInterval(refreshOverview, 30000);
})();
