import { api } from "./api.js";
import { openFile } from "./tauri.js";

let pollHandle = null;
let projectsCache = [];
let allFiles = [];
// Which project cards currently have their "+ Add files" picker open, and
// what's typed into each picker's search box -- keyed by project name.
const openPickers = new Map();

export function renderProjects(container) {
  refresh(container);
  clearInterval(pollHandle);
  pollHandle = setInterval(() => refresh(container), 5000);
}

export function stopProjectsPolling() {
  clearInterval(pollHandle);
}

async function refresh(container) {
  if (!container.isConnected) {
    stopProjectsPolling();
    return;
  }
  // Preserve focus/caret in an open picker's search box across the poll,
  // same reasoning as the review queue's filter bar.
  const active = document.activeElement;
  const activePicker = active?.classList.contains("project-file-search") ? active.dataset.project : null;
  const caretPos = activePicker ? active.selectionStart : null;

  try {
    [projectsCache, allFiles] = await Promise.all([api.projects(), api.files()]);
  } catch (err) {
    return; // transient fetch failure -- next poll retries
  }

  draw(container);

  if (activePicker) {
    const input = container.querySelector(`.project-file-search[data-project="${cssEscape(activePicker)}"]`);
    if (input) {
      input.focus();
      input.setSelectionRange(caretPos ?? input.value.length, caretPos ?? input.value.length);
    }
  }
}

function draw(container) {
  container.innerHTML = `
    <h1>Projects</h1>
    <p class="small muted" style="margin-top:-12px;margin-bottom:20px">
      Manual, cross-cutting folders for grouping files by project rather than by category --
      e.g. every invoice, contract, and reference doc for one renovation, case, or trip in one place.
    </p>
    <div class="card row" id="new-project-row">
      <input type="text" id="new-project-name" placeholder="New project name&hellip;" />
      <button class="primary" id="new-project-btn">Create project</button>
    </div>
    <div id="projects-list"></div>`;

  container.querySelector("#new-project-btn").onclick = () => createProject(container);
  container.querySelector("#new-project-name").onkeydown = (e) => {
    if (e.key === "Enter") createProject(container);
  };

  const listEl = container.querySelector("#projects-list");
  if (projectsCache.length === 0) {
    listEl.innerHTML = `
      <div class="empty-state">
        <div class="icon">📁</div>
        <p><strong>No projects yet.</strong></p>
        <p class="small">Create one above, then add files to it from here or from the Files tab.</p>
      </div>`;
    return;
  }

  listEl.innerHTML = projectsCache.map(renderProjectCard).join("");
  projectsCache.forEach((project) => wireProjectCard(container, project));
}

async function createProject(container) {
  const input = container.querySelector("#new-project-name");
  const name = input.value.trim();
  if (!name) {
    alert("Give the project a name first.");
    return;
  }
  const btn = container.querySelector("#new-project-btn");
  btn.disabled = true;
  try {
    await api.createProject(name);
    input.value = "";
    refresh(container);
  } catch (err) {
    alert(`Couldn't create project: ${err.message}`);
  } finally {
    btn.disabled = false;
  }
}

function renderProjectCard(project) {
  const filesInProject = allFiles.filter((f) => f.project === project.name);
  const pickerOpen = openPickers.has(project.name);

  const fileRows = filesInProject.length
    ? filesInProject
        .map(
          (f) => `
      <div class="folder-row between">
        <div>
          <strong>${escapeHtml(f.filename)}</strong>
          <div class="small muted">${escapeHtml(f.category || "Uncategorized")}${f.topic_heading ? ` &middot; ${escapeHtml(f.topic_heading)}` : ""}</div>
        </div>
        <button class="open-project-file-btn" data-path="${escapeAttr(f.current_path)}">Open</button>
      </div>`
        )
        .join("")
    : `<p class="muted small">No files in this project yet.</p>`;

  return `
    <div class="card project-card" data-project="${escapeAttr(project.name)}">
      <div class="between">
        <strong>${escapeHtml(project.name)}</strong>
        <span class="small muted">${project.file_count} file${project.file_count === 1 ? "" : "s"}</span>
      </div>
      <div style="margin-top:10px">${fileRows}</div>
      <div style="margin-top:12px">
        <button class="toggle-picker-btn" data-project="${escapeAttr(project.name)}">${pickerOpen ? "Cancel" : "+ Add files"}</button>
        ${pickerOpen ? renderFilePicker(project) : ""}
      </div>
    </div>`;
}

function renderFilePicker(project) {
  const query = (openPickers.get(project.name) || "").trim().toLowerCase();
  const candidates = allFiles.filter((f) => {
    if (f.project === project.name) return false; // already in this project
    if (!query) return true;
    const haystack = [f.filename, f.topic_heading, f.category, ...(f.topic_keywords || [])]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(query);
  });

  const rows = candidates.length
    ? candidates
        .slice(0, 50)
        .map(
          (f) => `
      <div class="folder-row between">
        <div>
          <strong>${escapeHtml(f.filename)}</strong>
          <div class="small muted">${escapeHtml(f.category || "Uncategorized")}</div>
        </div>
        <button class="add-to-project-btn" data-hash="${escapeAttr(f.content_hash)}" data-project="${escapeAttr(project.name)}">Add</button>
      </div>`
        )
        .join("")
    : `<p class="muted small">No matching files.</p>`;

  return `
    <div class="project-file-picker" style="margin-top:10px">
      <input type="text" class="project-file-search" data-project="${escapeAttr(project.name)}"
        placeholder="Search files to add&hellip;" value="${escapeAttr(openPickers.get(project.name) || "")}" />
      <div style="margin-top:8px;max-height:240px;overflow-y:auto">${rows}</div>
    </div>`;
}

function wireProjectCard(container, project) {
  const card = container.querySelector(`.project-card[data-project="${cssEscape(project.name)}"]`);
  if (!card) return;

  card.querySelectorAll(".open-project-file-btn").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await openFile(btn.dataset.path);
      } catch (err) {
        alert(`Couldn't open file: ${err.message || err}`);
      }
    };
  });

  const toggleBtn = card.querySelector(".toggle-picker-btn");
  toggleBtn.onclick = () => {
    if (openPickers.has(project.name)) openPickers.delete(project.name);
    else openPickers.set(project.name, "");
    draw(container);
  };

  const searchInput = card.querySelector(".project-file-search");
  if (searchInput) {
    searchInput.oninput = (e) => {
      openPickers.set(project.name, e.target.value);
      draw(container);
      // draw() rebuilds the DOM; restore focus/caret immediately (the
      // poll-driven restore in refresh() only covers the 5s timer path).
      const fresh = container.querySelector(`.project-file-search[data-project="${cssEscape(project.name)}"]`);
      if (fresh) {
        fresh.focus();
        fresh.setSelectionRange(e.target.selectionStart, e.target.selectionStart);
      }
    };
  }

  card.querySelectorAll(".add-to-project-btn").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      btn.textContent = "Adding…";
      try {
        await api.moveFileToProject(btn.dataset.hash, btn.dataset.project);
        refresh(container);
      } catch (err) {
        alert(`Couldn't add file to project: ${err.message}`);
        btn.disabled = false;
        btn.textContent = "Add";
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
