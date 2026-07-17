import { api } from "./api.js";

const FOLDER_UNAVAILABLE_ATTENTION_SECONDS = 2 * 3600; // 2 hours
const REVIEW_STALE_ATTENTION_SECONDS = 3 * 86400; // 3 days
const TREND_DAYS = 14;

const CATEGORY_ICONS = ["📄", "🧾", "📁", "📚", "🔬", "💡", "✉️", "🗂️"];

let pollHandle = null;

export function renderDashboard(container) {
  draw(container);
  refresh(container);
  clearInterval(pollHandle);
  pollHandle = setInterval(() => refresh(container), 5000);
}

export function stopDashboardPolling() {
  clearInterval(pollHandle);
}

function draw(container) {
  container.innerHTML = `
    <div class="dash-header">
      <h1>Dashboard</h1>
      <div class="dash-header-sub" id="dash-header-sub"></div>
    </div>
    <div id="dash-warning"></div>
    <div id="dash-attention"></div>
    <div class="stat-grid">
      <div class="stat-tile"><div class="stat-icon">📂</div><div class="value" id="stat-folders">&mdash;</div><div class="label">Folders watched</div></div>
      <div class="stat-tile"><div class="stat-icon">☀️</div><div class="value" id="stat-today">&mdash;</div><div class="label">Processed today</div></div>
      <div class="stat-tile"><div class="stat-icon">📅</div><div class="value" id="stat-week">&mdash;</div><div class="label">Processed this week</div></div>
      <div class="stat-tile"><div class="stat-icon">🔍</div><div class="value" id="stat-review">&mdash;</div><div class="label">Awaiting review</div></div>
    </div>
    <div class="card between">
      <div>
        <strong id="pause-status">&mdash;</strong>
        <div class="small muted">Pausing stops watching for new files; anything already queued stays untouched.</div>
      </div>
      <button id="pause-toggle-btn">&mdash;</button>
    </div>
    <div class="dash-columns">
      <div class="card" id="trend-card">
        <h2>Last ${TREND_DAYS} days</h2>
        <div id="trend-chart"></div>
      </div>
      <div class="card" id="breakdown-card">
        <h2>Where things landed</h2>
        <div id="category-breakdown"></div>
      </div>
    </div>
    <div class="card">
      <h2>Recent activity</h2>
      <div id="activity-list"></div>
    </div>`;

  container.querySelector("#pause-toggle-btn").onclick = async (e) => {
    const btn = e.target;
    btn.disabled = true;
    const status = await api.status();
    if (status.paused) await api.resume();
    else await api.pause();
    await refresh(container);
    btn.disabled = false;
  };
}

async function refresh(container) {
  if (!container.isConnected) {
    stopDashboardPolling();
    return;
  }
  let status, activity, reviewQueue, stats;
  try {
    [status, activity, reviewQueue, stats] = await Promise.all([api.status(), api.activity(20), api.reviewQueue(), api.stats(TREND_DAYS)]);
  } catch (err) {
    return; // transient fetch failure -- next poll will retry
  }

  const categoryColor = makeCategoryColorPicker(stats.category_breakdown);

  container.querySelector("#stat-folders").textContent = status.watched_folders.length;
  container.querySelector("#stat-today").textContent = status.processed_today;
  container.querySelector("#stat-week").textContent = status.processed_this_week;
  container.querySelector("#stat-review").textContent = status.review_queue_count;

  container.querySelector("#dash-header-sub").textContent =
    stats.total_organized > 0
      ? `${stats.total_organized.toLocaleString()} file${stats.total_organized === 1 ? "" : "s"} organized in total`
      : "";

  const warningEl = container.querySelector("#dash-warning");
  if (status.unavailable_folders && status.unavailable_folders.length > 0) {
    warningEl.innerHTML = `<div class="warning-banner">⚠ ${status.unavailable_folders.length} watched folder(s) are currently unavailable
      (unplugged drive or deleted folder?): ${status.unavailable_folders.map(escapeHtml).join(", ")}</div>`;
  } else {
    warningEl.innerHTML = "";
  }

  renderNeedsAttention(container, status, reviewQueue);

  container.querySelector("#pause-status").textContent = status.paused ? "Paused" : "Running";
  const toggleBtn = container.querySelector("#pause-toggle-btn");
  toggleBtn.textContent = status.paused ? "Resume" : "Pause";
  toggleBtn.className = status.paused ? "primary" : "";

  renderTrend(container.querySelector("#trend-chart"), stats.daily_trend);
  renderCategoryBreakdown(container.querySelector("#category-breakdown"), stats.category_breakdown, categoryColor);

  const list = container.querySelector("#activity-list");
  if (activity.length === 0) {
    list.innerHTML = `<div class="empty-state small">
      <div class="icon">🌤️</div>
      <p>Nothing processed yet. Drop a file into a watched folder to see it here.</p>
    </div>`;
  } else {
    list.innerHTML = activity
      .map((item) => {
        const label = item.decision_path === "auto_filed" ? "Auto-filed" : item.decision_path === "confirmed" ? "Confirmed" : item.decision_path === "undone" ? "Undone" : item.decision_path;
        const dot = item.category ? `<span class="category-dot" style="background:${categoryColor(item.category)}"></span>` : "";
        return `<div class="activity-row between">
          <div>
            <strong>${escapeHtml(item.filename)}</strong>
            <div class="small muted">${dot}${item.category ? escapeHtml(item.category) : "&mdash;"} &middot; ${label}</div>
          </div>
          <span class="small muted">${timeAgo(item.timestamp)}</span>
        </div>`;
      })
      .join("");
  }
}

// Deterministic per-category coloring (same category always gets the same
// color across the breakdown card, the trend chart, and the activity list)
// by hashing the name into a fixed, theme-aware palette rather than relying
// on insertion order (which shifts as new categories appear).
function makeCategoryColorPicker(categoryBreakdown) {
  const names = (categoryBreakdown || []).map((c) => c.category).sort();
  return (name) => {
    const index = names.indexOf(name);
    const slot = index === -1 ? hashString(name) % 8 : index % 8;
    return `var(--chart-${slot + 1})`;
  };
}

function hashString(str) {
  let hash = 0;
  for (let i = 0; i < str.length; i++) {
    hash = (hash * 31 + str.charCodeAt(i)) | 0;
  }
  return Math.abs(hash);
}

function renderTrend(el, dailyTrend) {
  if (!el) return;
  const byDate = new Map((dailyTrend || []).map((d) => [d.date, d.count]));
  const days = [];
  for (let i = TREND_DAYS - 1; i >= 0; i--) {
    const d = new Date();
    d.setDate(d.getDate() - i);
    const key = d.toISOString().slice(0, 10);
    days.push({ key, count: byDate.get(key) || 0, label: d.toLocaleDateString(undefined, { weekday: "short" }) });
  }
  const max = Math.max(1, ...days.map((d) => d.count));
  const total = days.reduce((sum, d) => sum + d.count, 0);

  if (total === 0) {
    el.innerHTML = `<p class="muted small">No activity in the last ${TREND_DAYS} days yet.</p>`;
    return;
  }

  el.innerHTML = `
    <div class="trend-bars">
      ${days
        .map(
          (d) => `
        <div class="trend-bar-col" title="${d.count} file${d.count === 1 ? "" : "s"}">
          <div class="trend-bar" style="height:${Math.max(3, Math.round((d.count / max) * 64))}px"></div>
          <div class="trend-bar-label">${d.count > 0 ? d.count : ""}</div>
        </div>`
        )
        .join("")}
    </div>
    <div class="trend-axis small muted">
      <span>${days[0].label}</span>
      <span>${days[days.length - 1].label}</span>
    </div>`;
}

function renderCategoryBreakdown(el, breakdown, categoryColor) {
  if (!el) return;
  if (!breakdown || breakdown.length === 0) {
    el.innerHTML = `<div class="empty-state small">
      <div class="icon">🗂️</div>
      <p>No files organized yet.</p>
    </div>`;
    return;
  }
  const total = breakdown.reduce((sum, c) => sum + c.count, 0);
  el.innerHTML = breakdown
    .map((c, i) => {
      const pct = Math.round((c.count / total) * 100);
      const icon = CATEGORY_ICONS[i % CATEGORY_ICONS.length];
      const color = categoryColor(c.category);
      return `
      <div class="category-row">
        <div class="between">
          <span>${icon} ${escapeHtml(c.category)}</span>
          <span class="small muted">${c.count} &middot; ${pct}%</span>
        </div>
        <div class="category-bar-track"><div class="category-bar-fill" style="width:${pct}%;background:${color}"></div></div>
      </div>`;
    })
    .join("");
}

function timeAgo(unixSeconds) {
  const diff = Date.now() / 1000 - unixSeconds;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function formatDuration(seconds) {
  if (seconds < 3600) return `${Math.max(1, Math.floor(seconds / 60))}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  return `${Math.floor(seconds / 86400)}d`;
}

// Non-urgent but important states surfaced passively here rather than as
// intrusive popups -- e.g. a review backlog building up, or a watched
// folder that's been unreachable for a while (not just "unavailable right
// now", which the banner above already covers).
function renderNeedsAttention(container, status, reviewQueue) {
  const el = container.querySelector("#dash-attention");
  if (!el) return;

  const now = Date.now() / 1000;
  const lines = [];

  (status.unavailable_folders_detail || [])
    .filter((f) => now - f.unavailable_since > FOLDER_UNAVAILABLE_ATTENTION_SECONDS)
    .forEach((f) => {
      lines.push(`"${f.path}" hasn't been reachable for ${formatDuration(now - f.unavailable_since)}.`);
    });

  const staleCount = (reviewQueue || []).filter((item) => now - item.timestamp > REVIEW_STALE_ATTENTION_SECONDS).length;
  if (staleCount > 0) {
    lines.push(`${staleCount} file${staleCount === 1 ? "" : "s"} pending review for over 3 days.`);
  }

  if (lines.length === 0) {
    el.innerHTML = "";
    return;
  }

  el.innerHTML = `
    <div class="warning-banner needs-attention">
      <strong>Needs attention</strong>
      <ul>${lines.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>
    </div>`;
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str ?? "";
  return div.innerHTML;
}
