import { api } from "./api.js";
import { pickFolder } from "./tauri.js";

export function renderSettings(container) {
  draw(container);
  loadAll(container);
}

async function loadAll(container) {
  const [categories, folders, settings, undoLog] = await Promise.all([
    api.categories(),
    api.watchedFolders(),
    api.settings(),
    api.undoLog(10),
  ]);
  renderCategories(container, categories);
  renderFolders(container, folders);
  renderPipelineSettings(container, settings);
  renderUndoLog(container, undoLog);
}

function draw(container) {
  container.innerHTML = `
    <h1>Categories &amp; Settings</h1>

    <div class="card">
      <h2>Categories</h2>
      <div id="categories-list"></div>
      <div class="row" style="margin-top:12px">
        <input type="text" id="new-cat-name" placeholder="Name" />
        <input type="text" id="new-cat-desc" placeholder="Description" />
        <button id="add-cat-btn">Add</button>
      </div>
    </div>

    <div class="card">
      <h2>Watched folders</h2>
      <p class="small muted" style="margin-top:-6px">
        Files added here get organized automatically. "Stop watching" un-watches
        a folder without touching anything already organized or in review.
      </p>
      <div id="folders-list"></div>
      <button id="add-folder-btn" style="margin-top:10px">+ Add Folder</button>
    </div>

    <div class="card">
      <h2>Pipeline settings</h2>
      <div class="field">
        <label>How confident should the app be before filing automatically? <strong id="threshold-value"></strong></label>
        <input type="range" id="threshold-slider" class="slider-input" min="0" max="100" step="1" />
      </div>
      <div class="field">
        <label>Where uncertain files wait for review</label>
        <div class="muted small" id="staging-path">&mdash;</div>
      </div>
      <div class="field row between">
        <label style="margin:0">OCR on scanned PDFs (slower, but reads image-only PDFs)</label>
        <label class="toggle"><input type="checkbox" id="ocr-toggle" /><span class="slider"></span></label>
      </div>
      <div class="field row between">
        <label style="margin:0">Notify when a file is auto-filed</label>
        <label class="toggle"><input type="checkbox" id="notify-auto-toggle" /><span class="slider"></span></label>
      </div>
      <div class="field row between">
        <label style="margin:0">Notify when a file needs review</label>
        <label class="toggle"><input type="checkbox" id="notify-review-toggle" /><span class="slider"></span></label>
      </div>
      <button class="primary" id="save-settings-btn">Save settings</button>
      <span id="settings-saved-msg" class="small muted hidden" style="margin-left:8px">Saved ✓</span>
    </div>

    <div class="card">
      <h2>Undo log</h2>
      <div id="undo-list"></div>
    </div>`;

  container.querySelector("#add-cat-btn").onclick = async () => {
    const name = container.querySelector("#new-cat-name").value.trim();
    const description = container.querySelector("#new-cat-desc").value.trim();
    if (!name) return;
    try {
      await api.createCategory({ name, path: name, description, keywords: [] });
      container.querySelector("#new-cat-name").value = "";
      container.querySelector("#new-cat-desc").value = "";
      loadAll(container);
    } catch (err) {
      alert(`Couldn't add category: ${err.message}`);
    }
  };

  container.querySelector("#add-folder-btn").onclick = async () => {
    const folder = await pickFolder();
    if (!folder) return;
    try {
      await api.addWatchedFolder(folder, true);
      loadAll(container);
    } catch (err) {
      alert(`Couldn't add folder: ${err.message}`);
    }
  };

  container.querySelector("#threshold-slider").oninput = (e) => {
    container.querySelector("#threshold-value").textContent = `${e.target.value}%`;
  };

  container.querySelector("#save-settings-btn").onclick = async () => {
    const btn = container.querySelector("#save-settings-btn");
    btn.disabled = true;
    try {
      await api.updateSettings({
        auto_file_threshold: Number(container.querySelector("#threshold-slider").value) / 100,
        ocr_enabled: container.querySelector("#ocr-toggle").checked,
        notify_auto_filed: container.querySelector("#notify-auto-toggle").checked,
        notify_review_needed: container.querySelector("#notify-review-toggle").checked,
      });
      const msg = container.querySelector("#settings-saved-msg");
      msg.classList.remove("hidden");
      setTimeout(() => msg.classList.add("hidden"), 2000);
    } catch (err) {
      alert(`Couldn't save settings: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  };
}

function renderCategories(container, categories) {
  const list = container.querySelector("#categories-list");
  if (categories.length === 0) {
    list.innerHTML = `<p class="muted small">No categories yet — files will all go to the review queue until you add some.</p>`;
    return;
  }
  list.innerHTML = categories
    .map(
      (c) => `
    <div class="category-row">
      <div class="between">
        <strong>${escapeHtml(c.name)}</strong>
        <div class="row" style="width:auto">
          <button class="edit-cat-btn small" data-name="${escapeAttr(c.name)}">Edit</button>
          <button class="danger delete-cat-btn small" data-name="${escapeAttr(c.name)}">Delete</button>
        </div>
      </div>
      <div class="small muted">${escapeHtml(c.path)}</div>
      <div class="small">${escapeHtml(c.description)}</div>
      <div class="edit-form hidden" data-name="${escapeAttr(c.name)}" style="margin-top:8px">
        <div class="field">
          <label>Description <span class="muted">(editing this changes future matching)</span></label>
          <input type="text" class="edit-desc-input" value="${escapeAttr(c.description)}" />
        </div>
        <button class="primary save-edit-btn" data-name="${escapeAttr(c.name)}">Save</button>
      </div>
    </div>`
    )
    .join("");

  list.querySelectorAll(".edit-cat-btn").forEach((btn) => {
    btn.onclick = () => {
      list.querySelector(`.edit-form[data-name="${cssEscape(btn.dataset.name)}"]`).classList.toggle("hidden");
    };
  });
  list.querySelectorAll(".save-edit-btn").forEach((btn) => {
    btn.onclick = async () => {
      const form = list.querySelector(`.edit-form[data-name="${cssEscape(btn.dataset.name)}"]`);
      const description = form.querySelector(".edit-desc-input").value;
      try {
        await api.updateCategory(btn.dataset.name, { description });
        loadAll(container);
      } catch (err) {
        alert(`Couldn't update category: ${err.message}`);
      }
    };
  });
  list.querySelectorAll(".delete-cat-btn").forEach((btn) => {
    btn.onclick = async () => {
      if (!confirm(`Delete category "${btn.dataset.name}"? This won't move any already-filed files.`)) return;
      try {
        await api.deleteCategory(btn.dataset.name);
        loadAll(container);
      } catch (err) {
        alert(`Couldn't delete category: ${err.message}`);
      }
    };
  });
}

function renderFolders(container, folders) {
  const list = container.querySelector("#folders-list");
  if (folders.length === 0) {
    list.innerHTML = `<p class="muted small">No folders watched.</p>`;
    return;
  }
  list.innerHTML = folders
    .map(
      (f) => `
    <div class="folder-row between">
      <div>
        <div>${escapeHtml(f.path)} ${f.available ? "" : '<span style="color:var(--danger)">(unavailable)</span>'}</div>
        <label class="row small muted" style="width:auto;margin-top:4px">
          <input type="checkbox" class="recursive-check" data-path="${escapeAttr(f.path)}" ${f.recursive ? "checked" : ""} style="width:auto" />
          Include subfolders
        </label>
      </div>
      <button class="danger remove-folder-btn small" data-path="${escapeAttr(f.path)}" aria-label="Stop watching ${escapeAttr(f.path)}">Stop watching</button>
    </div>`
    )
    .join("");

  list.querySelectorAll(".recursive-check").forEach((el) => {
    el.onchange = async (e) => {
      try {
        await api.updateWatchedFolder(e.target.dataset.path, e.target.checked);
      } catch (err) {
        alert(`Couldn't update folder: ${err.message}`);
      }
    };
  });
  list.querySelectorAll(".remove-folder-btn").forEach((btn) => {
    btn.onclick = async () => {
      const isLastFolder = folders.length === 1;
      const warning = isLastFolder
        ? `Stop watching "${btn.dataset.path}"? This is your last watched folder -- nothing will be organized automatically until you add another. Files already organized or in the review queue won't be affected.`
        : `Stop watching "${btn.dataset.path}"? New files added there won't be picked up anymore. Files already organized or in the review queue won't be affected.`;
      if (!confirm(warning)) return;
      btn.disabled = true;
      try {
        await api.removeWatchedFolder(btn.dataset.path);
        loadAll(container);
      } catch (err) {
        alert(`Couldn't stop watching: ${err.message}`);
        btn.disabled = false;
      }
    };
  });
}

function renderPipelineSettings(container, settings) {
  container.querySelector("#threshold-slider").value = Math.round(settings.auto_file_threshold * 100);
  container.querySelector("#threshold-value").textContent = `${Math.round(settings.auto_file_threshold * 100)}%`;
  container.querySelector("#staging-path").textContent = settings.pending_staging_folder || "—";
  container.querySelector("#ocr-toggle").checked = settings.ocr_enabled;
  container.querySelector("#notify-auto-toggle").checked = settings.notify_auto_filed;
  container.querySelector("#notify-review-toggle").checked = settings.notify_review_needed;
}

function renderUndoLog(container, entries) {
  const list = container.querySelector("#undo-list");
  if (entries.length === 0) {
    list.innerHTML = `<p class="muted small">No moves yet.</p>`;
    return;
  }
  list.innerHTML = entries
    .map(
      (e) => `
    <div class="undo-row between">
      <div>
        <div class="small">${escapeHtml(e.category)} &middot; ${escapeHtml(e.dest_path)}</div>
        <div class="small muted">${new Date(e.timestamp * 1000).toLocaleString()}</div>
      </div>
      ${e.undone ? '<span class="small muted">Undone</span>' : `<button class="undo-btn small" data-id="${e.id}">Undo</button>`}
    </div>`
    )
    .join("");

  list.querySelectorAll(".undo-btn").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await api.undo(btn.dataset.id);
        loadAll(container);
      } catch (err) {
        alert(`Couldn't undo: ${err.message}`);
      }
    };
  });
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
