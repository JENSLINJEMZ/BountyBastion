"use strict";

(() => {
  const state = { token: "", overview: null, selectedRun: null };
  const byId = (id) => document.getElementById(id);
  const loginPanel = byId("login-panel");
  const dashboard = byId("dashboard");
  const loginError = byId("login-error");
  const overviewError = byId("overview-error");
  const runsBody = byId("runs-body");
  const jobsBody = byId("jobs-body");

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = String(text);
    return element;
  }

  function formatDate(value) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
  }

  function pill(status) {
    return node("span", `pill ${String(status || "").toLowerCase().replace(/[^a-z0-9_-]/g, "")}`, status || "unknown");
  }

  async function request(path) {
    const response = await fetch(path, {
      headers: { Authorization: `Bearer ${state.token}`, Accept: "application/json" },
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
    byId("admin-token").value = "";
    dashboard.hidden = true;
    loginPanel.hidden = false;
    byId("connection-state").classList.remove("online");
    byId("connection-state").lastChild.textContent = "Locked";
    byId("refresh-button").disabled = true;
    byId("logout-button").hidden = true;
    loginError.textContent = message;
    loginError.hidden = !message;
  }

  function renderSummary(data) {
    const statuses = new Map((data.run_statuses || []).map((item) => [item.status, Number(item.count)]));
    const totals = data.totals || {};
    const values = [
      ["Total runs", totals.total_runs || 0],
      ["Runs in progress", totals.active_runs || 0],
      ["Running agents", totals.running_agent_jobs || 0],
      ["Validated findings", totals.validated_findings || 0],
      ["Awaiting approval", statuses.get("awaiting_approval") || 0],
    ];
    const cards = byId("summary-cards");
    cards.replaceChildren(...values.map(([label, value]) => {
      const card = node("div", "stat-card");
      card.append(node("div", "stat-label", label), node("div", "stat-value", value));
      return card;
    }));

    const select = byId("status-filter");
    const current = select.value;
    select.replaceChildren(node("option", "", "All statuses"));
    select.firstChild.value = "";
    [...statuses.keys()].sort().forEach((status) => {
      const option = node("option", "", `${status} (${statuses.get(status)})`);
      option.value = status;
      select.append(option);
    });
    select.value = current;
  }

  function matchesFilter(run) {
    const query = byId("run-search").value.trim().toLowerCase();
    const status = byId("status-filter").value;
    const content = `${run.id} ${run.handle} ${run.platform} ${run.status}`.toLowerCase();
    return (!query || content.includes(query)) && (!status || run.status === status);
  }

  function renderRuns() {
    if (!state.overview) return;
    const visible = (state.overview.runs || []).filter(matchesFilter);
    byId("run-count").textContent = `${visible.length} shown`;
    byId("empty-runs").hidden = visible.length > 0;
    runsBody.replaceChildren(...visible.map((run) => {
      const row = node("tr", state.selectedRun === run.id ? "selected" : "");
      row.dataset.runId = run.id;
      const program = node("td");
      program.append(node("div", "program", `${run.handle} · ${run.platform}`), node("div", "subline", run.id));
      const status = node("td");
      status.append(pill(run.status));
      row.append(
        program,
        status,
        node("td", "", run.running_job_count ? `${run.running_job_count} running / ${run.agent_job_count}` : run.agent_job_count),
        node("td", "", `${run.validated_count}/${run.finding_count}`),
        node("td", "", formatDate(run.updated_at)),
      );
      row.addEventListener("click", () => loadRun(run.id));
      return row;
    }));
  }

  function section(title, content) {
    const wrapper = node("section");
    wrapper.append(node("h3", "section-title", title), content);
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

    const meta = node("div", "meta-grid");
    [
      ["Status", run.status],
      ["Created", formatDate(run.created_at)],
      ["Updated", formatDate(run.updated_at)],
      ["In-scope assets found", data.assets_count],
    ].forEach(([label, value]) => {
      const item = node("div", "meta-item");
      item.append(node("span", "", label), node("strong", "", value));
      meta.append(item);
    });
    content.append(meta);

    const jobs = node("div", "item-list");
    (data.jobs || []).forEach((job) => jobs.append(card(
      `${job.role} · ${job.task}`,
      job.status,
      `${job.id} · ${job.process} · ${formatDate(job.started_at)}${job.completed_at ? ` – ${formatDate(job.completed_at)}` : ""}${job.error ? ` · ${job.error}` : ""}`,
    )));
    content.append(section("Agent jobs", jobs));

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
    content.append(section(`Findings (${(data.findings || []).length})`, findings));

    const evidence = node("div", "item-list");
    (data.evidence || []).forEach((item) => evidence.append(card(
      `${item.kind} · ${item.id}`,
      "",
      `${formatDate(item.created_at)}${item.metadata?.content_type ? ` · ${item.metadata.content_type}` : ""}`,
    )));
    content.append(section(`Evidence index (${(data.evidence || []).length} latest)`, evidence));

    const timeline = node("div", "timeline");
    (data.audit_events || []).forEach((event) => {
      const item = node("div", "event");
      item.append(node("strong", "", event.event));
      const eventData = JSON.stringify(event.data || {});
      if (eventData !== "{}") item.append(node("div", "subline", eventData));
      item.append(node("time", "", formatDate(event.created_at)));
      timeline.append(item);
    });
    content.append(section("Audit history", timeline));
    root.replaceChildren(content);
    renderRuns();
  }

  function renderJobs(jobs) {
    byId("empty-jobs").hidden = jobs.length > 0;
    jobsBody.replaceChildren(...jobs.map((job) => {
      const row = node("tr");
      const agent = node("td");
      agent.append(node("strong", "", job.role), node("div", "subline", job.id));
      const status = node("td");
      status.append(pill(job.status));
      row.append(agent, node("td", "", job.task), node("td", "subline", job.run_id), status, node("td", "", formatDate(job.started_at)));
      row.addEventListener("click", () => loadRun(job.run_id));
      row.title = "Open this job's run";
      row.style.cursor = "pointer";
      return row;
    }));
  }

  async function refreshOverview() {
    if (!state.token) return;
    try {
      const data = await request("/control/dashboard");
      state.overview = data;
      renderSummary(data);
      renderRuns();
      renderJobs(data.recent_agent_jobs || []);
      byId("last-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
      overviewError.hidden = true;
      if (state.selectedRun) {
        const stillExists = data.runs.some((run) => run.id === state.selectedRun);
        if (stillExists) await loadRun(state.selectedRun, false);
        else state.selectedRun = null;
      }
    } catch (error) {
      if (error.status === 401) showLocked("Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again.");
      else {
        overviewError.textContent = error.message;
        overviewError.hidden = false;
      }
    }
  }

  async function loadRun(runId, markSelected = true) {
    if (markSelected) state.selectedRun = runId;
    try {
      const data = await request(`/control/dashboard/runs/${encodeURIComponent(runId)}`);
      renderRun(data);
      if (markSelected) byId("run-detail").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (error) {
      overviewError.textContent = error.message;
      overviewError.hidden = false;
    }
  }

  byId("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const token = byId("admin-token").value.trim();
    if (!token) return;
    state.token = token;
    loginError.hidden = true;
    try {
      const data = await request("/control/dashboard");
      state.overview = data;
      loginPanel.hidden = true;
      dashboard.hidden = false;
      byId("connection-state").classList.add("online");
      byId("connection-state").lastChild.textContent = "Unlocked";
      byId("refresh-button").disabled = false;
      byId("logout-button").hidden = false;
      renderSummary(data);
      renderRuns();
      renderJobs(data.recent_agent_jobs || []);
      byId("last-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
    } catch (error) {
      showLocked(error.status === 401 ? "Admin token rejected. Check GATEWAY_ADMIN_TOKEN and try again." : error.message);
    }
  });

  byId("refresh-button").addEventListener("click", refreshOverview);
  byId("logout-button").addEventListener("click", () => showLocked());
  byId("run-search").addEventListener("input", renderRuns);
  byId("status-filter").addEventListener("change", renderRuns);
  window.setInterval(refreshOverview, 30000);
})();
