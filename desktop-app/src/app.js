import { api, setApiPort } from "./api.js";
import { getBackendStatus, getBackendLogs, retryBackend, listen, hasTauri } from "./tauri.js";
import { renderOnboarding } from "./onboarding.js";
import { renderDashboard, stopDashboardPolling } from "./dashboard.js";
import { renderReviewQueue, stopReviewQueuePolling } from "./reviewQueue.js";
import { renderFiles, stopFilesPolling } from "./files.js";
import { renderProjects, stopProjectsPolling } from "./projects.js";
import { renderSettings } from "./settings.js";

const BOOT_TIMEOUT_MS = 30000;

const bootScreen = document.getElementById("boot-screen");
const bootLoading = document.getElementById("boot-loading");
const bootError = document.getElementById("boot-error");
const bootErrorMessage = document.getElementById("boot-error-message");
const bootLogsEl = document.getElementById("boot-logs");
const onboardingScreen = document.getElementById("onboarding-screen");
const appEl = document.getElementById("app");

const views = {
  dashboard: document.getElementById("view-dashboard"),
  review: document.getElementById("view-review"),
  files: document.getElementById("view-files"),
  projects: document.getElementById("view-projects"),
  settings: document.getElementById("view-settings"),
};

let currentView = "dashboard";

// What was showing underneath the boot screen the last time it was hidden
// -- null until the first successful boot picks "onboarding" or "app".
// Lets a mid-session crash recovery restore exactly that screen (see
// onBackendReady/showBootError) instead of either resetting to the
// dashboard or leaving two screens visible at once.
let activeScreen = null;

async function boot() {
  const deadline = Date.now() + BOOT_TIMEOUT_MS;

  while (Date.now() < deadline) {
    const status = await getBackendStatus();
    if (status && status.status === "running" && status.port) {
      await onBackendReady(status.port);
      return;
    }
    if (status && status.status === "gave_up") {
      await showBootError("The background service failed to start after several attempts.");
      return;
    }
    await sleep(400);
  }
  await showBootError("Timed out waiting for the background service to start.");
}

async function onBackendReady(port) {
  setApiPort(port);
  // Give the API a moment in case the port was reported just before the
  // HTTP server was fully ready to accept connections.
  for (let i = 0; i < 10; i++) {
    try {
      await api.health();
      break;
    } catch (_) {
      await sleep(300);
    }
  }

  // A crash mid-session (backend auto-restarts on its own -- see
  // src-tauri/src/lib.rs's RestartDecision::Retry path) re-emits this same
  // "backend-ready" event once the new process reports its port. If we've
  // already booted once, this *is* that recovery: just hide the boot
  // screen (clearing whatever error "backend-crashed" put up) and restore
  // whichever screen was active before, rather than re-running first-boot/
  // onboarding logic or resetting the current view.
  bootScreen.classList.add("hidden");
  if (activeScreen === "app") {
    appEl.classList.remove("hidden");
    return;
  }
  if (activeScreen === "onboarding") {
    onboardingScreen.classList.remove("hidden");
    return;
  }

  const onboarding = await api.onboardingStatus();
  if (!onboarding.complete) {
    activeScreen = "onboarding";
    onboardingScreen.classList.remove("hidden");
    renderOnboarding(onboardingScreen, () => {
      onboardingScreen.classList.add("hidden");
      activeScreen = "app";
      showMainApp();
    });
  } else {
    activeScreen = "app";
    showMainApp();
  }
}

async function showBootError(message) {
  // `#boot-error` is a child of `#boot-screen`, and the initial successful
  // boot hides `#boot-screen` for good in the normal case. Without
  // re-showing it here too, a crash that happens *after* that first boot --
  // i.e. exactly the case this function exists to surface -- would toggle
  // an error banner inside a container that's still `display:none`,
  // invisible to the user despite the DOM state being "correct". Also hide
  // whatever screen was active underneath it (app or onboarding), which
  // would otherwise still render behind/above the error since neither
  // container is positioned to overlay the other.
  bootScreen.classList.remove("hidden");
  bootLoading.classList.add("hidden");
  bootError.classList.remove("hidden");
  bootErrorMessage.textContent = message;
  appEl.classList.add("hidden");
  onboardingScreen.classList.add("hidden");

  document.getElementById("retry-backend-btn").onclick = async () => {
    bootError.classList.add("hidden");
    bootLoading.classList.remove("hidden");
    await retryBackend();
    boot();
  };
  document.getElementById("toggle-logs-btn").onclick = async () => {
    const logs = await getBackendLogs();
    bootLogsEl.textContent = (logs || []).join("\n") || "(no logs captured yet)";
    bootLogsEl.classList.toggle("hidden");
  };
}

function showMainApp() {
  appEl.classList.remove("hidden");
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.onclick = () => switchView(el.dataset.view);
    el.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        switchView(el.dataset.view);
      }
    };
  });
  switchView("dashboard");

  if (hasTauri) {
    listen("tray-opened", async () => {
      const status = await api.status();
      switchView(status.review_queue_count > 0 ? "review" : "dashboard");
    });
    listen("backend-status", (event) => {
      updateReviewBadge(event.payload.review_queue_count);
    });
  }
}

function switchView(name) {
  if (name === currentView && views[name].innerHTML !== "") {
    return;
  }
  currentView = name;

  Object.entries(views).forEach(([key, el]) => el.classList.toggle("hidden", key !== name));
  document.querySelectorAll(".nav-item").forEach((el) => el.classList.toggle("active", el.dataset.view === name));

  stopDashboardPolling();
  stopReviewQueuePolling();
  stopFilesPolling();
  stopProjectsPolling();

  if (name === "dashboard") renderDashboard(views.dashboard);
  else if (name === "review") renderReviewQueue(views.review);
  else if (name === "files") renderFiles(views.files);
  else if (name === "projects") renderProjects(views.projects);
  else if (name === "settings") renderSettings(views.settings);
}

function updateReviewBadge(count) {
  const badge = document.getElementById("review-badge");
  badge.textContent = count;
  badge.classList.toggle("hidden", count === 0);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Registered once, here, rather than inside boot() -- boot() re-runs every
// time the "Retry" button on the boot-error screen is clicked, and
// listen()'ing again on each of those calls would stack duplicate handlers.
if (hasTauri) {
  listen("backend-crashed", () => showBootError("The background service stopped unexpectedly."));
  // The backend auto-restarts itself after a crash (see src-tauri's
  // RestartDecision::Retry) and re-emits this on success. Without a
  // persistent listener for it, the app would stay stuck on the
  // "backend-crashed" error screen forever even after the backend already
  // recovered on its own -- onBackendReady() clears that screen below.
  listen("backend-ready", (event) => onBackendReady(event.payload));
}

boot();
