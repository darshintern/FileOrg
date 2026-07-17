import { api } from "./api.js";
import { pickFolder } from "./tauri.js";

const TOTAL_STEPS = 4;

export function renderOnboarding(container, onComplete) {
  const state = {
    step: 1,
    watchFolder: null,
    recursive: true,
    categories: [],
  };

  api.starterCategories().then((starters) => {
    state.categories = starters.map((c) => ({ ...c, included: true }));
    renderStep();
  });

  function dots() {
    let html = '<div class="onboarding-step-dots">';
    for (let i = 1; i <= TOTAL_STEPS; i++) {
      html += `<span class="dot ${i === state.step ? "active" : ""}"></span>`;
    }
    return html + "</div>";
  }

  function renderStep() {
    if (state.step === 1) return renderWelcome();
    if (state.step === 2) return renderFolderPicker();
    if (state.step === 3) return renderCategoryPicker();
    return renderDone();
  }

  function renderWelcome() {
    container.innerHTML = `
      <div class="onboarding-card">
        ${dots()}
        <h1 style="font-size:22px">Welcome to File Organizer</h1>
        <p class="muted">It watches a folder you choose, reads new documents as they arrive, and files
        them into categories automatically using on-device AI &mdash; nothing is ever sent to the cloud.</p>
        <div class="actions-row" style="justify-content:center">
          <button class="primary" id="next-btn">Get Started</button>
        </div>
      </div>`;
    container.querySelector("#next-btn").onclick = () => {
      state.step = 2;
      renderStep();
    };
  }

  function renderFolderPicker() {
    container.innerHTML = `
      <div class="onboarding-card">
        ${dots()}
        <h1 style="font-size:20px">Choose a folder to watch</h1>
        <p class="muted">New files dropped here will be read and sorted automatically. You can add more folders later from Settings.</p>
        <div class="card" style="text-align:center">
          <p id="chosen-folder" class="${state.watchFolder ? "" : "muted"}">${state.watchFolder || "No folder chosen yet"}</p>
          <button id="choose-btn">Choose Folder&hellip;</button>
        </div>
        <label class="row" style="margin-top:8px">
          <input type="checkbox" id="recursive-check" ${state.recursive ? "checked" : ""} style="width:auto" />
          <span>Include subfolders</span>
        </label>
        <div class="actions-row">
          <button id="back-btn">Back</button>
          <button class="primary" id="next-btn" ${state.watchFolder ? "" : "disabled"}>Next</button>
        </div>
      </div>`;

    container.querySelector("#choose-btn").onclick = async () => {
      const folder = await pickFolder();
      if (folder) {
        state.watchFolder = folder;
        renderStep();
      }
    };
    container.querySelector("#recursive-check").onchange = (e) => {
      state.recursive = e.target.checked;
    };
    container.querySelector("#back-btn").onclick = () => {
      state.step = 1;
      renderStep();
    };
    const nextBtn = container.querySelector("#next-btn");
    if (nextBtn) {
      nextBtn.onclick = () => {
        state.step = 3;
        renderStep();
      };
    }
  }

  function renderCategoryPicker() {
    const rows = state.categories
      .map(
        (cat, i) => `
      <div class="starter-category-row">
        <input type="checkbox" data-i="${i}" class="cat-include" ${cat.included ? "checked" : ""} style="width:auto;margin-top:6px" />
        <div style="flex:1">
          <input type="text" class="cat-name" data-i="${i}" value="${escapeHtml(cat.name)}" style="font-weight:600;margin-bottom:6px" />
          <input type="text" class="cat-desc" data-i="${i}" value="${escapeHtml(cat.description)}" />
        </div>
      </div>`
      )
      .join("");

    container.innerHTML = `
      <div class="onboarding-card wide">
        ${dots()}
        <h1 style="font-size:20px">Starter categories</h1>
        <p class="muted">Uncheck any you don't want, edit the descriptions, or start from scratch below.</p>
        <div class="card" style="max-height:280px;overflow-y:auto">${rows}</div>
        <div class="row" style="margin-top:10px">
          <button id="add-cat-btn">+ Add custom category</button>
          <button class="link-button" id="skip-all-btn">Start with zero categories</button>
        </div>
        <div class="actions-row">
          <button id="back-btn">Back</button>
          <button class="primary" id="next-btn">Next</button>
        </div>
      </div>`;

    container.querySelectorAll(".cat-include").forEach((el) => {
      el.onchange = (e) => (state.categories[+e.target.dataset.i].included = e.target.checked);
    });
    container.querySelectorAll(".cat-name").forEach((el) => {
      el.oninput = (e) => (state.categories[+e.target.dataset.i].name = e.target.value);
    });
    container.querySelectorAll(".cat-desc").forEach((el) => {
      el.oninput = (e) => (state.categories[+e.target.dataset.i].description = e.target.value);
    });
    container.querySelector("#add-cat-btn").onclick = () => {
      state.categories.push({ name: "New Category", path: "New Category", description: "", keywords: [], included: true });
      renderStep();
    };
    container.querySelector("#skip-all-btn").onclick = () => {
      state.categories.forEach((c) => (c.included = false));
      renderStep();
    };
    container.querySelector("#back-btn").onclick = () => {
      state.step = 2;
      renderStep();
    };
    container.querySelector("#next-btn").onclick = () => {
      state.step = 4;
      renderStep();
    };
  }

  function renderDone() {
    container.innerHTML = `
      <div class="onboarding-card">
        ${dots()}
        <h1 style="font-size:20px">You're all set!</h1>
        <p class="muted">File Organizer will start watching <strong>${escapeHtml(state.watchFolder)}</strong> now.</p>
        <p class="small muted">The app keeps running in the menu bar/tray even if you close this window &mdash;
        your files keep getting organized in the background.</p>
        <div class="actions-row">
          <button id="back-btn">Back</button>
          <button class="primary" id="finish-btn">Get Started</button>
        </div>
      </div>`;

    container.querySelector("#back-btn").onclick = () => {
      state.step = 3;
      renderStep();
    };
    container.querySelector("#finish-btn").onclick = async () => {
      const btn = container.querySelector("#finish-btn");
      btn.disabled = true;
      btn.textContent = "Setting up…";
      try {
        const included = state.categories
          .filter((c) => c.included)
          .map((c) => ({ name: c.name, path: c.path || c.name, description: c.description, keywords: c.keywords || [] }));
        await api.completeOnboarding({
          watch_folder: state.watchFolder,
          recursive: state.recursive,
          categories: included,
        });
        onComplete();
      } catch (err) {
        btn.disabled = false;
        btn.textContent = "Get Started";
        alert(`Couldn't finish setup: ${err.message}`);
      }
    };
  }

  renderStep();
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str ?? "";
  return div.innerHTML;
}
