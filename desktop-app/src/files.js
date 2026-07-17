import { api } from "./api.js";
import { openFile } from "./tauri.js";

let pollHandle = null;
let allFiles = [];
let categoriesCache = [];
let searchQuery = "";
let statusFilter = "all";
// Category the user has picked in a row's dropdown but not yet submitted --
// keyed by content_hash. Without this, every 5s poll rebuilds the row from
// scratch and resets the <select> back to the file's current category,
// making it impossible to pick something different before clicking "Move".
const pendingCategoryChoice = new Map();

const STATUS_LABELS = {
  auto_filed: "Auto-filed",
  pending_review: "Pending review",
  confirmed: "Confirmed",
  undone: "Undone",
};

export function renderFiles(container) {
  refresh(container, true);
  clearInterval(pollHandle);
  pollHandle = setInterval(() => refresh(container, false), 5000);
}

export function stopFilesPolling() {
  clearInterval(pollHandle);
}

async function refresh(container, resetControls) {
  if (!container.isConnected) {
    stopFilesPolling();
    return;
  }
  try {
    [allFiles, categoriesCache] = await Promise.all([api.files(), api.categories()]);
  } catch (err) {
    return; // transient fetch failure -- next poll retries
  }

  // Prune stale pending choices: the file no longer exists, or the server
  // has caught up to what was picked (e.g. the move already succeeded).
  const byHash = new Map(allFiles.map((f) => [f.content_hash, f]));
  for (const hash of [...pendingCategoryChoice.keys()]) {
    const file = byHash.get(hash);
    if (!file || pendingCategoryChoice.get(hash) === file.category) {
      pendingCategoryChoice.delete(hash);
    }
  }
  draw(container, resetControls);
}

function draw(container, resetControls) {
  if (resetControls || !container.querySelector("#files-search")) {
    container.innerHTML = `
      <h1>Files</h1>
      <div class="row" style="margin-bottom:16px">
        <input type="text" id="files-search" placeholder="Search by filename, topic, or category…" aria-label="Search files by filename, topic, or category" value="${escapeAttr(searchQuery)}" />
        <select id="files-status-filter">
          <option value="all">All statuses</option>
          <option value="auto_filed">Auto-filed</option>
          <option value="pending_review">Pending review</option>
          <option value="confirmed">Confirmed</option>
          <option value="undone">Undone</option>
        </select>
      </div>
      <div id="files-list"></div>`;

    const searchInput = container.querySelector("#files-search");
    searchInput.oninput = (e) => {
      searchQuery = e.target.value;
      renderList(container);
    };
    const statusSelect = container.querySelector("#files-status-filter");
    statusSelect.value = statusFilter;
    statusSelect.onchange = (e) => {
      statusFilter = e.target.value;
      renderList(container);
    };
  }
  renderList(container);
}

function topicLabelFor(file) {
  return file.topic_heading || (file.topic_keywords && file.topic_keywords.length ? file.topic_keywords.slice(0, 3).join(", ") : "");
}

function sortByCategoryThenTopic(files) {
  return [...files].sort((a, b) => {
    // Uncategorized sorts after every named category.
    const catA = a.category ? a.category.toLowerCase() : "￿";
    const catB = b.category ? b.category.toLowerCase() : "￿";
    if (catA !== catB) return catA < catB ? -1 : 1;

    const topicA = topicLabelFor(a).toLowerCase();
    const topicB = topicLabelFor(b).toLowerCase();
    if (topicA !== topicB) return topicA < topicB ? -1 : 1;
    return 0;
  });
}

function renderList(container) {
  const listEl = container.querySelector("#files-list");
  const query = searchQuery.trim().toLowerCase();

  const filtered = allFiles.filter((f) => {
    if (statusFilter !== "all" && f.status !== statusFilter) return false;
    if (!query) return true;
    const haystack = [f.filename, f.topic_heading, f.category, ...(f.topic_keywords || [])]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(query);
  });

  if (allFiles.length === 0) {
    listEl.innerHTML = `
      <div class="empty-state">
        <div class="icon">🗂</div>
        <p><strong>No files processed yet.</strong></p>
        <p class="small">Once files are dropped into a watched folder, they'll show up here with their topic, category, and a preview.</p>
      </div>`;
    return;
  }

  if (filtered.length === 0) {
    listEl.innerHTML = `<p class="muted small" style="padding:20px 0">No files match your search.</p>`;
    return;
  }

  const sorted = sortByCategoryThenTopic(filtered);

  let html = "";
  let lastCategory = undefined;
  for (const file of sorted) {
    const categoryLabel = file.category || "Uncategorized";
    if (categoryLabel !== lastCategory) {
      html += `<h2 style="margin-top:20px">${escapeHtml(categoryLabel)}</h2>`;
      lastCategory = categoryLabel;
    }
    html += renderRow(file);
  }
  listEl.innerHTML = html;

  listEl.querySelectorAll(".open-file-btn").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await openFile(btn.dataset.path);
      } catch (err) {
        alert(`Couldn't open file: ${err.message || err}`);
      }
    };
  });

  filtered.forEach((file) => wireReclassify(container, file));
}

function categoryOptions(selectedName) {
  const opts = categoriesCache
    .map((c) => `<option value="${escapeAttr(c.name)}" ${c.name === selectedName ? "selected" : ""}>${escapeHtml(c.name)}</option>`)
    .join("");
  return opts + `<option value="__new__">+ Create new category&hellip;</option>`;
}

function renderRow(file) {
  const topicLabel = topicLabelFor(file) || null;
  const keywordChips = (file.topic_keywords || [])
    .filter((k) => k !== topicLabel)
    .slice(0, 5)
    .map((k) => `<span class="chip">${escapeHtml(k)}</span>`)
    .join("");

  const statusLabel = STATUS_LABELS[file.status] || file.status;
  const errorHtml = file.error ? `<p class="small" style="color:var(--danger)">⚠ ${escapeHtml(file.error)}</p>` : "";

  return `
    <div class="card" data-hash="${escapeAttr(file.content_hash)}">
      <div class="between">
        <div>
          <strong>${escapeHtml(file.filename)}</strong>
          <span class="reason-tag reason-review_low_confidence" style="margin-left:8px">${escapeHtml(statusLabel)}</span>
        </div>
        <button class="open-file-btn" data-path="${escapeAttr(file.current_path)}">Open</button>
      </div>
      <div style="margin-top:8px">
        ${topicLabel ? `<div><strong>${escapeHtml(topicLabel)}</strong></div>` : `<div class="muted small">No topic detected</div>`}
        ${keywordChips ? `<div style="margin-top:4px">${keywordChips}</div>` : ""}
      </div>
      <p class="text-preview">${escapeHtml((file.text_preview || "").slice(0, 220))}${(file.text_preview || "").length > 220 ? "…" : ""}</p>
      <div class="row" style="margin-top:10px">
        <select class="reclassify-select" data-hash="${escapeAttr(file.content_hash)}">${categoryOptions(pendingCategoryChoice.get(file.content_hash) ?? file.category)}</select>
        <div class="new-cat-fields hidden" data-hash="${escapeAttr(file.content_hash)}" style="flex:1">
          <input type="text" class="new-cat-name" placeholder="New category name" style="margin-bottom:6px" />
          <input type="text" class="new-cat-desc" placeholder="Short description (used for matching future files)" />
        </div>
        <button class="reclassify-btn" data-hash="${escapeAttr(file.content_hash)}">Move</button>
      </div>
      <div class="small muted" style="margin-top:6px">${escapeHtml(file.current_path)}</div>
      ${errorHtml}
    </div>`;
}

function wireReclassify(container, file) {
  const card = container.querySelector(`.card[data-hash="${cssEscape(file.content_hash)}"]`);
  if (!card) return;
  const select = card.querySelector(".reclassify-select");
  const newFields = card.querySelector(".new-cat-fields");
  const btn = card.querySelector(".reclassify-btn");

  select.onchange = () => {
    newFields.classList.toggle("hidden", select.value !== "__new__");
    if (select.value === file.category) {
      pendingCategoryChoice.delete(file.content_hash);
    } else {
      pendingCategoryChoice.set(file.content_hash, select.value);
    }
  };

  btn.onclick = async () => {
    btn.disabled = true;
    const originalLabel = btn.textContent;
    btn.textContent = "Moving…";
    try {
      const payload = { category: select.value };
      if (select.value === "__new__") {
        const name = card.querySelector(".new-cat-name").value.trim();
        const desc = card.querySelector(".new-cat-desc").value.trim();
        if (!name) {
          alert("Give the new category a name first.");
          btn.disabled = false;
          btn.textContent = originalLabel;
          return;
        }
        payload.category = name;
        payload.new_category_description = desc;
      } else if (payload.category === file.category) {
        // No-op: already in this category.
        btn.disabled = false;
        btn.textContent = originalLabel;
        return;
      }
      await api.reclassifyFile(file.content_hash, payload);
      pendingCategoryChoice.delete(file.content_hash);
      refresh(container, false);
    } catch (err) {
      alert(`Couldn't reclassify: ${err.message}`);
      btn.disabled = false;
      btn.textContent = originalLabel;
    }
  };
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str ?? "";
  return div.innerHTML;
}

function escapeAttr(str) {
  return escapeHtml(str).replace(/"/g, "&quot;");
}

function cssEscape(str) {
  return window.CSS && CSS.escape ? CSS.escape(str) : str.replace(/"/g, '\\"');
}
