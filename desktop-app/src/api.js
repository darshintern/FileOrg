// Thin HTTP client for the local Python backend. Every pipeline interaction
// goes through here -- the frontend never touches the file system directly.

let baseUrl = null;

export function setApiPort(port) {
  baseUrl = `http://127.0.0.1:${port}`;
}

export function getApiBaseUrl() {
  return baseUrl;
}

export function isReady() {
  return baseUrl !== null;
}

async function request(method, path, body) {
  if (!baseUrl) throw new Error("API not ready yet");
  const res = await fetch(`${baseUrl}${path}`, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = data.detail || JSON.stringify(data);
    } catch (_) {
      /* ignore parse errors, fall back to statusText */
    }
    throw new Error(detail);
  }
  if (res.status === 204) return null;
  return res.json();
}

export const api = {
  health: () => request("GET", "/health"),
  status: () => request("GET", "/status"),
  onboardingStatus: () => request("GET", "/onboarding-status"),
  starterCategories: () => request("GET", "/onboarding/starter-categories"),
  completeOnboarding: (payload) => request("POST", "/onboarding/complete", payload),
  resetOnboarding: () => request("POST", "/onboarding/reset"),
  logs: (lines = 200) => request("GET", `/logs?lines=${lines}`),

  activity: (limit = 50) => request("GET", `/activity?limit=${limit}`),
  stats: (trendDays = 14) => request("GET", `/stats?trend_days=${trendDays}`),

  files: (limit = 1000) => request("GET", `/files?limit=${limit}`),
  reclassifyFile: (contentHash, payload) => request("POST", `/files/${encodeURIComponent(contentHash)}/reclassify`, payload),

  projects: () => request("GET", "/projects"),
  createProject: (name) => request("POST", "/projects", { name }),
  moveFileToProject: (contentHash, project) => request("POST", `/files/${encodeURIComponent(contentHash)}/move-to-project`, { project }),

  reviewQueue: () => request("GET", "/review-queue"),
  confirmReview: (id, payload) => request("POST", `/review-queue/${id}/confirm`, payload),
  bulkConfirmReview: (itemIds, category) => request("POST", "/review-queue/bulk-confirm", { item_ids: itemIds, category }),
  snoozedReviewItems: () => request("GET", "/review-queue/snoozed"),
  snoozeReviewItem: (id, minutes) => request("POST", `/review-queue/${id}/snooze`, { minutes }),
  unsnoozeReviewItem: (id) => request("POST", `/review-queue/${id}/unsnooze`),
  ignoreReviewItem: (id) => request("POST", `/review-queue/${id}/ignore`),
  reviewItemPreview: (id) => request("GET", `/review-queue/${id}/preview`),

  ignoredFiles: () => request("GET", "/ignored-files"),
  unignoreFile: (contentHash) => request("DELETE", `/ignored-files/${encodeURIComponent(contentHash)}`),

  categories: () => request("GET", "/categories"),
  createCategory: (payload) => request("POST", "/categories", payload),
  updateCategory: (name, payload) => request("PUT", `/categories/${encodeURIComponent(name)}`, payload),
  deleteCategory: (name) => request("DELETE", `/categories/${encodeURIComponent(name)}`),

  watchedFolders: () => request("GET", "/watched-folders"),
  addWatchedFolder: (path, recursive) => request("POST", "/watched-folders", { path, recursive }),
  updateWatchedFolder: (path, recursive) => request("PUT", "/watched-folders", { path, recursive }),
  removeWatchedFolder: (path) => request("DELETE", `/watched-folders?path=${encodeURIComponent(path)}`),

  settings: () => request("GET", "/settings"),
  updateSettings: (payload) => request("PUT", "/settings", payload),

  undoLog: (limit = 20) => request("GET", `/undo-log?limit=${limit}`),
  undo: (id) => request("POST", `/undo-log/${id}/undo`),

  pause: () => request("POST", "/pause"),
  resume: () => request("POST", "/resume"),

  retryStart: () => request("POST", "/retry-start"),
};
