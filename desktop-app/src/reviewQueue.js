import { api, getApiBaseUrl } from "./api.js";

const SHORTCUTS_DISMISSED_KEY = "fileorg_reviewqueue_shortcuts_dismissed";
const SNOOZE_PRESETS = [
  { label: "1 hour", minutes: 60 },
  { label: "4 hours", minutes: 240 },
  { label: "Tomorrow", minutes: 60 * 24 },
];

let pollHandle = null;
let categoriesCache = [];
const selected = new Set();

// Keyboard/preview state -- which card is "focused" for arrow-key nav and
// which item's preview is showing in the side panel.
let focusedId = null;
let lastRenderedItems = []; // the filtered items from the most recent refresh(), for number-key candidate lookup
let lastConfirmUndoId = null;
let showSnoozed = false;
let showIgnored = false;
let filterText = "";
let filterExt = "";
let filterFrom = "";
let filterTo = "";
let keyHandlerBound = false;
// Category the user has picked in a card's dropdown but not yet confirmed --
// keyed by item id. Without this, every 5s poll rebuilds the card from
// scratch and resets the <select> back to the top suggested candidate,
// making it impossible to pick something different before clicking "Confirm".
const pendingCategoryChoice = new Map();

export function renderReviewQueue(container) {
  refresh(container);
  clearInterval(pollHandle);
  pollHandle = setInterval(() => refresh(container), 5000);
  if (!keyHandlerBound) {
    document.addEventListener("keydown", (e) => onKeyDown(e, container));
    keyHandlerBound = true;
  }
}

export function stopReviewQueuePolling() {
  clearInterval(pollHandle);
}

async function refresh(container) {
  if (!container.isConnected) {
    stopReviewQueuePolling();
    return;
  }
  // Every poll cycle re-renders the whole view's innerHTML, which would
  // otherwise silently steal focus away from wherever the user currently
  // is (e.g. mid-keyboard-navigation, or mid-typing in the filter box).
  // Capture and restore it across the re-render.
  const activeId = document.activeElement?.id;
  const wasFilterFocused = activeId === "filter-filename";
  const caretPos = wasFilterFocused ? document.activeElement.selectionStart : null;

  let items, snoozed, ignored;
  try {
    [items, categoriesCache, snoozed, ignored] = await Promise.all([
      api.reviewQueue(),
      api.categories(),
      api.snoozedReviewItems(),
      api.ignoredFiles(),
    ]);
  } catch (err) {
    return;
  }

  const stillPresent = new Set(items.map((i) => i.id));
  [...selected].forEach((id) => {
    if (!stillPresent.has(id)) selected.delete(id);
  });
  if (focusedId !== null && !stillPresent.has(focusedId)) focusedId = null;
  // Drop pending choices for items that are gone (confirmed/snoozed/ignored elsewhere).
  [...pendingCategoryChoice.keys()].forEach((id) => {
    if (!stillPresent.has(id)) pendingCategoryChoice.delete(id);
  });

  const filtered = applyFilters(items);
  lastRenderedItems = filtered;

  if (items.length === 0) {
    container.innerHTML = `
      <h1>Review Queue</h1>
      ${renderQueueToolbar(snoozed.length, ignored.length)}
      <div class="empty-state">
        <div class="icon">✅</div>
        <p><strong>All caught up!</strong></p>
        <p class="small">Files the app isn't confident about will show up here for you to sort.</p>
      </div>
      ${renderSnoozedPanel(snoozed)}
      ${renderIgnoredPanel(ignored)}`;
    wireToolbar(container, snoozed, ignored);
    return;
  }

  if (focusedId === null && filtered.length > 0) focusedId = filtered[0].id;

  container.innerHTML = `
    <h1>Review Queue</h1>
    ${renderShortcutsLegend()}
    ${renderQueueToolbar(snoozed.length, ignored.length)}
    ${renderFilterBar()}
    ${renderCategoryDropzones()}
    <div id="bulk-bar" class="card between hidden">
      <span id="bulk-count" class="small"></span>
      <div class="row">
        <select id="bulk-category">${categoryOptions()}</select>
        <button class="primary" id="bulk-apply-btn">Apply to selected</button>
      </div>
    </div>
    <div class="review-layout">
      <div id="review-list" class="review-list-col">${
        filtered.length
          ? filtered.map(renderCard).join("")
          : '<p class="muted small">No items match your filters.</p>'
      }</div>
      <div id="review-preview" class="review-preview-col card"><p class="muted small">Select a file to preview it.</p></div>
    </div>
    ${renderSnoozedPanel(snoozed)}
    ${renderIgnoredPanel(ignored)}`;

  filtered.forEach((item) => wireCard(container, item));
  wireDropzones(container);
  wireFilterBar(container, wasFilterFocused, caretPos);
  wireToolbar(container, snoozed, ignored);
  wireShortcutsLegend(container);
  container.querySelector("#bulk-apply-btn").onclick = () => bulkApply(container);
  updateBulkBar(container);

  if (focusedId !== null) {
    highlightFocused(container);
    loadPreview(container, focusedId);
  }
}

// -- filtering ---------------------------------------------------------

function applyFilters(items) {
  return items.filter((item) => {
    if (filterText && !item.filename.toLowerCase().includes(filterText.toLowerCase())) return false;
    if (filterExt && (item.extension || "").toLowerCase() !== filterExt) return false;
    if (filterFrom && item.timestamp < new Date(filterFrom).getTime() / 1000) return false;
    if (filterTo && item.timestamp > new Date(filterTo).getTime() / 1000 + 86400) return false;
    return true;
  });
}

function renderFilterBar() {
  return `
    <div class="card row review-filter-bar">
      <input type="text" id="filter-filename" placeholder="Filter by filename&hellip;" value="${escapeAttr(filterText)}" style="flex:2" />
      <select id="filter-ext" style="flex:1">
        <option value="">Any file type</option>
        ${[".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".odt"].map((ext) => `<option value="${ext}" ${ext === filterExt ? "selected" : ""}>${ext}</option>`).join("")}
      </select>
      <label class="small muted" style="margin:0">From <input type="date" id="filter-from" value="${escapeAttr(filterFrom)}" /></label>
      <label class="small muted" style="margin:0">To <input type="date" id="filter-to" value="${escapeAttr(filterTo)}" /></label>
    </div>`;
}

function wireFilterBar(container, restoreFocus, caretPos) {
  const nameEl = container.querySelector("#filter-filename");
  const extEl = container.querySelector("#filter-ext");
  const fromEl = container.querySelector("#filter-from");
  const toEl = container.querySelector("#filter-to");
  if (!nameEl) return;
  nameEl.oninput = (e) => { filterText = e.target.value; refresh(container); };
  extEl.onchange = (e) => { filterExt = e.target.value; refresh(container); };
  fromEl.onchange = (e) => { filterFrom = e.target.value; refresh(container); };
  toEl.onchange = (e) => { filterTo = e.target.value; refresh(container); };
  // refresh() re-renders the whole view's innerHTML on every keystroke (and
  // on every 5s poll) -- restore focus/caret only if this box actually had
  // it, otherwise a background poll would yank focus away from the user.
  if (restoreFocus) {
    nameEl.focus();
    nameEl.setSelectionRange(caretPos ?? nameEl.value.length, caretPos ?? nameEl.value.length);
  }
}

// -- category drop-zones (drag-and-drop target) -------------------------

function renderCategoryDropzones() {
  if (categoriesCache.length === 0) return "";
  const chips = categoriesCache
    .map((c) => `<div class="category-dropzone" data-category="${escapeAttr(c.name)}" tabindex="0" role="button"
      aria-label="Drop a file here to file it under ${escapeAttr(c.name)}">${escapeHtml(c.name)}</div>`)
    .join("");
  return `<div class="category-dropzone-strip" aria-label="Drag a file card onto a category to confirm it">${chips}</div>`;
}

function wireDropzones(container) {
  container.querySelectorAll(".category-dropzone").forEach((zone) => {
    zone.ondragover = (e) => { e.preventDefault(); zone.classList.add("drag-over"); };
    zone.ondragleave = () => zone.classList.remove("drag-over");
    zone.ondrop = async (e) => {
      e.preventDefault();
      zone.classList.remove("drag-over");
      const itemId = Number(e.dataTransfer.getData("text/review-item-id"));
      if (!itemId) return;
      await confirmItem(container, itemId, zone.dataset.category);
    };
  });
}

// -- shortcuts legend (dismissible, once) --------------------------------

function renderShortcutsLegend() {
  if (localStorage.getItem(SHORTCUTS_DISMISSED_KEY)) return "";
  return `
    <div class="card review-shortcuts-legend" id="shortcuts-legend">
      <div class="between">
        <strong>Keyboard shortcuts</strong>
        <button id="dismiss-shortcuts-btn" aria-label="Dismiss shortcuts legend">Got it</button>
      </div>
      <p class="small muted">
        <kbd>&uarr;</kbd>/<kbd>&darr;</kbd> move between files &middot;
        <kbd>1</kbd>-<kbd>9</kbd> assign to a suggested category &middot;
        <kbd>Enter</kbd> confirm &middot;
        <kbd>&#8984;/Ctrl</kbd>+<kbd>Z</kbd> undo last confirm
      </p>
    </div>`;
}

function wireShortcutsLegend(container) {
  const btn = container.querySelector("#dismiss-shortcuts-btn");
  if (!btn) return;
  btn.onclick = () => {
    localStorage.setItem(SHORTCUTS_DISMISSED_KEY, "1");
    container.querySelector("#shortcuts-legend")?.remove();
  };
}

// -- toolbar (snoozed / ignored toggles) ---------------------------------

function renderQueueToolbar(snoozedCount, ignoredCount) {
  return `
    <div class="row" style="margin-bottom:12px">
      <button id="toggle-snoozed-btn">${showSnoozed ? "Hide" : "Show"} snoozed (${snoozedCount})</button>
      <button id="toggle-ignored-btn">${showIgnored ? "Hide" : "Show"} ignored (${ignoredCount})</button>
    </div>`;
}

function wireToolbar(container, snoozed, ignored) {
  const snoozeBtn = container.querySelector("#toggle-snoozed-btn");
  const ignoreBtn = container.querySelector("#toggle-ignored-btn");
  if (snoozeBtn) snoozeBtn.onclick = () => { showSnoozed = !showSnoozed; refresh(container); };
  if (ignoreBtn) ignoreBtn.onclick = () => { showIgnored = !showIgnored; refresh(container); };
  wireSnoozedPanel(container, snoozed);
  wireIgnoredPanel(container, ignored);
}

function renderSnoozedPanel(snoozed) {
  if (!showSnoozed) return "";
  if (snoozed.length === 0) {
    return `<div class="card"><h2>Snoozed</h2><p class="muted small">Nothing snoozed right now.</p></div>`;
  }
  return `
    <div class="card">
      <h2>Snoozed</h2>
      ${snoozed
        .map(
          (item) => `
        <div class="folder-row between">
          <div><strong>${escapeHtml(item.filename)}</strong>
            <div class="small muted">Reappears ${new Date(item.snoozed_until * 1000).toLocaleString()}</div>
          </div>
          <button class="unsnooze-btn" data-id="${item.id}">Unsnooze now</button>
        </div>`
        )
        .join("")}
    </div>`;
}

function wireSnoozedPanel(container, snoozed) {
  container.querySelectorAll(".unsnooze-btn").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await api.unsnoozeReviewItem(Number(btn.dataset.id));
        refresh(container);
      } catch (err) {
        alert(`Couldn't unsnooze: ${err.message}`);
        btn.disabled = false;
      }
    };
  });
}

function renderIgnoredPanel(ignored) {
  if (!showIgnored) return "";
  if (ignored.length === 0) {
    return `<div class="card"><h2>Ignored files</h2><p class="muted small">Nothing ignored.</p></div>`;
  }
  return `
    <div class="card">
      <h2>Ignored files</h2>
      ${ignored
        .map(
          (f) => `
        <div class="folder-row between">
          <div><strong>${escapeHtml(f.filename)}</strong>
            <div class="small muted">${escapeHtml(f.original_path)}</div>
          </div>
          <button class="unignore-btn" data-hash="${escapeAttr(f.content_hash)}">Un-ignore</button>
        </div>`
        )
        .join("")}
    </div>`;
}

function wireIgnoredPanel(container, ignored) {
  container.querySelectorAll(".unignore-btn").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await api.unignoreFile(btn.dataset.hash);
        refresh(container);
      } catch (err) {
        alert(`Couldn't un-ignore: ${err.message}`);
        btn.disabled = false;
      }
    };
  });
}

// -- preview pane ---------------------------------------------------------

async function loadPreview(container, itemId) {
  const pane = container.querySelector("#review-preview");
  if (!pane) return;
  pane.innerHTML = `<p class="muted small">Loading preview&hellip;</p>`;
  try {
    const preview = await api.reviewItemPreview(itemId);
    if (!container.querySelector(`#review-preview`)) return; // view changed while awaiting
    if (preview.kind === "pdf") {
      const base = getApiBaseUrl();
      pane.innerHTML = `<iframe class="pdf-preview-frame" title="PDF preview" src="${base}/review-queue/${itemId}/file"></iframe>`;
    } else {
      const text = preview.text || "";
      pane.innerHTML = text
        ? `<h2>Preview</h2><div class="preview-text">${escapeHtml(text)}</div>`
        : `<p class="muted small">No extracted text available to preview.</p>`;
    }
  } catch (err) {
    pane.innerHTML = `<p class="small" style="color:var(--danger)">Couldn't load preview: ${escapeHtml(err.message)}</p>`;
  }
}

// -- rendering ------------------------------------------------------------

function categoryOptions(selectedName) {
  const opts = categoriesCache
    .map((c) => `<option value="${escapeAttr(c.name)}" ${c.name === selectedName ? "selected" : ""}>${escapeHtml(c.name)}</option>`)
    .join("");
  return opts + `<option value="__new__">+ Create new category&hellip;</option>`;
}

const REASON_LABELS = {
  review_low_confidence: "Low confidence",
  review_close_call: "Close call",
  review_uncategorized: "Uncategorized",
  review_insufficient_text: "Couldn't process",
};

function renderCard(item) {
  const candidatesHtml = item.candidates.length
    ? item.candidates
        .map((c, i) => `<span class="chip">${i + 1}: ${escapeHtml(c.category)} &middot; ${(c.score * 100).toFixed(0)}%</span>`)
        .join("")
    : '<span class="muted small">No candidates matched</span>';

  const errorHtml = item.error ? `<p class="small" style="color:var(--danger)">⚠ ${escapeHtml(item.error)}</p>` : "";
  const topCandidate = item.candidates[0]?.category;
  const preselected = pendingCategoryChoice.get(item.id) ?? topCandidate;

  return `
    <div class="card review-card" data-id="${item.id}" draggable="true" tabindex="0">
      <div class="between">
        <label class="row" style="width:auto">
          <input type="checkbox" class="select-check" data-id="${item.id}" style="width:auto" />
          <strong>${escapeHtml(item.filename)}</strong>
        </label>
        <span class="reason-tag reason-${item.reason}">${REASON_LABELS[item.reason] || item.reason}</span>
      </div>
      <p class="text-preview">${escapeHtml((item.text_snippet || "").slice(0, 220))}${(item.text_snippet || "").length > 220 ? "…" : ""}</p>
      <div>${candidatesHtml}</div>
      ${errorHtml}
      <div class="row" style="margin-top:10px">
        <select class="category-select" data-id="${item.id}">${categoryOptions(preselected)}</select>
        <div class="new-cat-fields hidden" data-id="${item.id}" style="flex:1">
          <input type="text" class="new-cat-name" placeholder="New category name" style="margin-bottom:6px" />
          <input type="text" class="new-cat-desc" placeholder="Short description (used for matching future files)" />
        </div>
        <button class="primary confirm-btn" data-id="${item.id}">Confirm</button>
      </div>
      <div class="row" style="margin-top:8px">
        ${SNOOZE_PRESETS.map((p) => `<button class="small snooze-btn" data-id="${item.id}" data-minutes="${p.minutes}">Snooze ${p.label}</button>`).join("")}
        <button class="small danger ignore-btn" data-id="${item.id}">Not a document — ignore</button>
      </div>
    </div>`;
}

function wireCard(container, item) {
  const card = container.querySelector(`.review-card[data-id="${item.id}"]`);
  const select = card.querySelector(".category-select");
  const newFields = card.querySelector(".new-cat-fields");
  const checkbox = card.querySelector(".select-check");

  checkbox.checked = selected.has(item.id);
  checkbox.onchange = (e) => {
    if (e.target.checked) selected.add(item.id);
    else selected.delete(item.id);
    updateBulkBar(container);
  };

  select.onchange = () => {
    newFields.classList.toggle("hidden", select.value !== "__new__");
    pendingCategoryChoice.set(item.id, select.value);
  };

  card.onclick = (e) => {
    if (e.target.closest("button, input, select, label")) return;
    focusedId = item.id;
    highlightFocused(container);
    loadPreview(container, item.id);
  };

  card.ondragstart = (e) => {
    e.dataTransfer.setData("text/review-item-id", String(item.id));
    e.dataTransfer.effectAllowed = "move";
  };

  card.querySelector(".confirm-btn").onclick = async () => {
    const btn = card.querySelector(".confirm-btn");
    btn.disabled = true;
    btn.textContent = "Confirming…";
    try {
      let category = select.value;
      let newCategoryDescription;
      if (select.value === "__new__") {
        const name = card.querySelector(".new-cat-name").value.trim();
        const desc = card.querySelector(".new-cat-desc").value.trim();
        if (!name) {
          alert("Give the new category a name first.");
          btn.disabled = false;
          btn.textContent = "Confirm";
          return;
        }
        category = name;
        newCategoryDescription = desc;
      }
      await confirmItem(container, item.id, category, newCategoryDescription);
    } catch (err) {
      alert(`Couldn't confirm: ${err.message}`);
      btn.disabled = false;
      btn.textContent = "Confirm";
    }
  };

  card.querySelector(".ignore-btn").onclick = async () => {
    if (!confirm(`Ignore "${item.filename}"? It'll be moved back to its original folder and never processed again unless you remove it from the ignore list.`)) return;
    try {
      await api.ignoreReviewItem(item.id);
      refresh(container);
    } catch (err) {
      alert(`Couldn't ignore: ${err.message}`);
    }
  };

  card.querySelectorAll(".snooze-btn").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api.snoozeReviewItem(item.id, Number(btn.dataset.minutes));
        refresh(container);
      } catch (err) {
        alert(`Couldn't snooze: ${err.message}`);
      }
    };
  });
}

async function confirmItem(container, itemId, category, newCategoryDescription) {
  const payload = { category };
  if (newCategoryDescription !== undefined) payload.new_category_description = newCategoryDescription;
  const result = await api.confirmReview(itemId, payload);
  lastConfirmUndoId = result.undo_id ?? null;
  selected.delete(itemId);
  pendingCategoryChoice.delete(itemId);
  showToast(`Moved to ${category}${lastConfirmUndoId ? " (Cmd/Ctrl+Z to undo)" : ""}`);
  refresh(container);
}

function highlightFocused(container) {
  container.querySelectorAll(".review-card").forEach((card) => {
    card.classList.toggle("focused", Number(card.dataset.id) === focusedId);
  });
}

function updateBulkBar(container) {
  const bar = container.querySelector("#bulk-bar");
  if (!bar) return;
  bar.classList.toggle("hidden", selected.size === 0);
  const countEl = container.querySelector("#bulk-count");
  if (countEl) countEl.textContent = `${selected.size} selected`;
}

async function bulkApply(container) {
  const select = container.querySelector("#bulk-category");
  let category = select.value;
  if (category === "__new__") {
    const name = prompt("New category name:");
    if (!name) return;
    category = name;
  }
  const btn = container.querySelector("#bulk-apply-btn");
  btn.disabled = true;
  try {
    const result = await api.bulkConfirmReview([...selected], category);
    if (result.failed && result.failed.length > 0) {
      alert(`${result.succeeded.length} confirmed, ${result.failed.length} failed. Check the review queue for details.`);
    }
    selected.clear();
    refresh(container);
  } catch (err) {
    alert(`Bulk confirm failed: ${err.message}`);
    btn.disabled = false;
  }
}

// -- keyboard shortcuts ---------------------------------------------------

function onKeyDown(e, container) {
  // Views stay in the DOM (just `.hidden`) when you navigate away, so a
  // global keydown listener must explicitly check visibility -- otherwise
  // these shortcuts would keep firing while looking at another view.
  if (!container.isConnected || container.classList.contains("hidden")) return;
  const list = container.querySelector("#review-list");
  if (!list) return; // review queue is visible but currently empty

  const isUndo = (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z";
  if (isUndo) {
    e.preventDefault();
    undoLastConfirm(container);
    return;
  }

  const editing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
  if (editing) return;

  const cards = [...list.querySelectorAll(".review-card")];
  if (cards.length === 0) return;
  const currentIndex = cards.findIndex((c) => Number(c.dataset.id) === focusedId);

  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const nextIndex = e.key === "ArrowDown"
      ? Math.min(cards.length - 1, currentIndex + 1)
      : Math.max(0, currentIndex - 1);
    focusedId = Number(cards[nextIndex].dataset.id);
    highlightFocused(container);
    cards[nextIndex].scrollIntoView({ block: "nearest" });
    loadPreview(container, focusedId);
    return;
  }

  if (e.key === "Enter" && focusedId !== null) {
    e.preventDefault();
    const card = container.querySelector(`.review-card[data-id="${focusedId}"]`);
    card?.querySelector(".confirm-btn")?.click();
    return;
  }

  if (/^[1-9]$/.test(e.key) && focusedId !== null) {
    const item = lastRenderedItems.find((i) => i.id === focusedId);
    const candidate = item?.candidates[Number(e.key) - 1];
    if (!candidate) return; // no suggested category at that position
    e.preventDefault();
    confirmItem(container, focusedId, candidate.category).catch((err) => alert(`Couldn't confirm: ${err.message}`));
  }
}

async function undoLastConfirm(container) {
  if (lastConfirmUndoId === null) return;
  const id = lastConfirmUndoId;
  lastConfirmUndoId = null;
  try {
    await api.undo(id);
    showToast("Undone");
    refresh(container);
  } catch (err) {
    alert(`Couldn't undo: ${err.message}`);
  }
}

// -- lightweight in-app toast (OS notifications may be disabled) ---------

function showToast(message) {
  let toast = document.getElementById("app-toast");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "app-toast";
    document.body.appendChild(toast);
  }
  toast.textContent = message;
  toast.classList.add("visible");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => toast.classList.remove("visible"), 2500);
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str ?? "";
  return div.innerHTML;
}

function escapeAttr(str) {
  return escapeHtml(str).replace(/"/g, "&quot;");
}
