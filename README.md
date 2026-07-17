# Folder Watcher + Text Extraction + Classification + Desktop App

A file-organization pipeline, plus a desktop GUI that wraps it:

- **Step 1 (watcher)** — a headless background service that watches one or
  more directories, waits for files to finish being written, and emits a
  structured `FileEvent` for each created/modified/deleted file.
- **Step 2 (extraction)** — takes those `FileEvent`s and produces plain text
  + metadata (`ExtractionResult`) for `.txt`, `.md`, `.rtf`, `.doc`, `.docx`,
  `.odt`, and `.pdf` (including scanned/image-only PDFs via OCR).
- **Step 3 (classification)** — takes those `ExtractionResult`s and decides a
  category using local embedding similarity against a user-edited taxonomy
  (`ClassificationResult`). No LLM calls anywhere in this step; high-confidence
  matches auto-file, everything else goes to a review queue.
- **Step 4 (desktop app)** — a Tauri + vanilla-JS app (`desktop-app/`) that
  runs Steps 1-3 as a bundled local backend (`api.py`, a FastAPI wrapper) and
  gives it onboarding, a dashboard, a review queue UI, settings, a system
  tray icon, and native notifications. See the "Desktop app" section below.

Steps 1-3 alone (everything above this file) are a headless library/CLI --
`main.py` runs them standalone with no GUI. The desktop app doesn't change
any of that logic, it only wraps and exposes it.

## Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### External tools (Step 2 only)

Two extraction paths shell out to a system binary instead of a Python
library, because no reliable pure-Python option exists:

| Tool | Used for | Install (macOS) |
|---|---|---|
| **LibreOffice** (`soffice`) | Converting legacy `.doc` to text | `brew install --cask libreoffice` |
| **Tesseract** (`tesseract`) | OCR on scanned/image-only PDFs | `brew install tesseract` |

Both are optional. If either is missing, `ExtractionService` detects it once
at startup (not per-file), logs a single clear error, and affected files come
back with `status="unavailable"` instead of crashing or repeating the same
failure for every file. `antiword` is also supported as a lighter-weight
`.doc` fallback if LibreOffice isn't installed.

Step 3 needs no external binaries — `sentence-transformers` downloads the
`all-MiniLM-L6-v2` model weights (~90MB) once on first run and caches them
locally; everything after that is offline, CPU-only, and free.

## Run

```bash
cp config.example.yaml config.yaml           # edit watch_paths at minimum
cp categories.example.yaml categories.yaml   # edit to your own categories
python main.py config.yaml
```

## Architecture

**Step 1 — watcher**

- [`file_watcher/models.py`](file_watcher/models.py) — `FileEvent` / `ExtractionResult` dataclasses and their enums.
- [`file_watcher/filters.py`](file_watcher/filters.py) — extension/ignore-pattern checks, content hashing, file-id, lock detection. Shared by both the live watcher and crash recovery so they can't disagree.
- [`file_watcher/config.py`](file_watcher/config.py) — loads/validates `WatcherConfig` from YAML or JSON, with defaults for everything (both steps share one config).
- [`file_watcher/state_store.py`](file_watcher/state_store.py) — JSON-backed "last known files" snapshot, used to reconcile on startup.
- [`file_watcher/watcher.py`](file_watcher/watcher.py) — `FolderWatcher`: wraps `watchdog.Observer`, debounces raw fs events into settled `FileEvent`s, and dispatches them to registered callbacks via an internal queue.

`FolderWatcher` is a producer: settled events go onto an internal
`queue.Queue` and are drained by a dispatch thread that calls every callback
registered via `watcher.on_event(fn)`. Swapping the queue for SQLite, a
message broker, or a direct callback pipeline later only touches
`_dispatch_loop` / `_emit_settled` — the debounce and filtering logic is
unaffected.

**Step 2 — text extraction**

- [`file_watcher/extractor.py`](file_watcher/extractor.py) — `ExtractionService`: routes a `FileEvent` to the right per-format handler, times it, wraps the result, caches it, and dispatches to callbacks.
- [`file_watcher/extractors/`](file_watcher/extractors/) — one isolated module per format (`text_extractor.py`, `rtf_extractor.py`, `docx_extractor.py`, `odt_extractor.py`, `doc_legacy_extractor.py`, `pdf_extractor.py`). Each exposes a single `extract(path, config, availability) -> ExtractionOutcome` function with no knowledge of the others — adding a new format means adding a new module and one line in `extractor.py`'s dispatch map.
- [`file_watcher/text_cleaning.py`](file_watcher/text_cleaning.py) — whitespace normalization and the repeated-header/footer/page-number stripping heuristic, shared by every page-based format.
- [`file_watcher/dependency_check.py`](file_watcher/dependency_check.py) — one-time startup probe for LibreOffice/antiword/tesseract.
- [`file_watcher/extraction_cache.py`](file_watcher/extraction_cache.py) — JSON cache of results keyed by content hash, so an unchanged file is never re-extracted.
- [`main.py`](main.py) — example standalone runner wiring Step 1 → Step 2 and printing both.

`ExtractionService` offers both a synchronous `process(file_event)` (used
directly by tests and simple callers) and an async `submit(file_event)` that
runs on a `ProcessPoolExecutor` (size = `extraction_workers`, default CPU
count) and calls every callback registered via `service.on_result(fn)` when
done — so one large PDF doesn't block extraction of everything else queued.

> **Note:** because `submit()` is backed by a process pool, any script that
> calls it on macOS/Windows must guard its entry point with
> `if __name__ == "__main__":` (see `main.py`) — this is a standard
> requirement of Python's `multiprocessing` under the `spawn` start method,
> not something specific to this codebase. Calling `process()` synchronously
> has no such requirement.

**Step 3 — classification**

- [`file_watcher/taxonomy.py`](file_watcher/taxonomy.py) — `Category` + `TaxonomyManager`: loads the human-edited `categories.yaml`, hot-reloads it (a background thread polls its mtime), and exposes `add_category`/`update_category`/`remove_category` for a future review-queue UI.
- [`file_watcher/embedding_matcher.py`](file_watcher/embedding_matcher.py) — `EmbeddingMatcher` wraps `sentence-transformers`; a model-load failure raises immediately (no LLM fallback exists for this step, so it must fail loudly, not degrade silently). Also has `cosine_similarity`/`rank_categories`.
- [`file_watcher/corrections.py`](file_watcher/corrections.py) — `CorrectionStore` (SQLite: file path, text snippet, category, embedding, timestamp) and `CorrectionManager`, which owns the live in-memory centroid cache and the `blend_centroid` drift math.
- [`file_watcher/classifier.py`](file_watcher/classifier.py) — `ClassifierService`: builds the classification text (first ~1200 chars + detected heading), embeds it, ranks against every category centroid, and applies the threshold decision tree (see below).

`ClassifierService` starts the embedding model once, rebuilds all category
centroids on startup and whenever the taxonomy file changes, and offers both
a single-document `classify(extraction_result)` and a `classify_batch(...)`
that embeds a whole backlog in one model call (falling back to per-document
embedding if the batch call itself fails, so one bad document can't sink the
rest). `record_correction(file_path, category, extracted_text)` is the hook
a future review-queue UI calls when the user confirms/corrects a decision.

## Config options

Config is a single YAML (`.yaml`/`.yml`, requires `pyyaml`) or JSON (`.json`)
file. Any key you omit uses the default below; a missing file entirely uses
all defaults.

| Key | Type | Default | Notes |
|---|---|---|---|
| `watch_paths` | list of strings | `[]` | Directories to watch. `~` is expanded. A path that doesn't exist at startup is logged as an error and skipped (not fatal for the others). |
| `recursive` | bool | `true` | Watch subdirectories too. Applies to every path in `watch_paths`. |
| `debounce_seconds` | float | `2.0` | After a file changes, how long its size+mtime must stay stable before it's considered "settled" and an event fires. Reset every time the file changes again, so multi-chunk writes keep pushing the window out. |
| `allowed_extensions` | list of strings | `[".txt", ".md", ".rtf", ".doc", ".docx", ".odt", ".pdf"]` | Only these extensions produce events. Case-insensitive; a leading `.` is added automatically if you omit it. |
| `ignored_patterns` | list of glob strings | `["*.tmp", "*.crdownload", "*.part", "~$*.doc*", ".DS_Store", "Thumbs.db"]` | Filenames matching any pattern (via `fnmatch`) are never scheduled, even if the extension would otherwise match. |
| `max_file_size_mb` | float | `200` | Files above this size are skipped with a `WARNING` log instead of silently dropped. |
| `state_file` | string or `null` | OS app-data dir (see below) | Path to the crash-recovery state JSON file. |
| `log_level` | string | `"INFO"` | One of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`. |
| `ocr_confidence_threshold` | float | `60.0` | Tesseract's average per-word confidence (0-100 scale) below which OCR text is flagged `quality="ocr_low_confidence"` instead of `"ocr"`. |
| `max_ocr_pages` | int | `50` | OCR stops after this many pages on a scanned PDF; a warning is logged and attached to the result noting the truncation. |
| `subprocess_timeout_seconds` | float | `60.0` | Hard timeout for any subprocess call (LibreOffice conversion) or OCR call (tesseract) on a single file/page. |
| `pdf_min_chars_per_page` | float | `50.0` | If a PDF's text layer averages fewer characters per page than this, it's treated as scanned/image-based and routed to OCR. |
| `extraction_workers` | int | CPU count | Max concurrent worker processes for `ExtractionService.submit()`. |
| `extraction_cache_file` | string or `null` | OS app-data dir (see below) | Path to the content-hash-keyed extraction cache JSON file. |
| `taxonomy_file` | string or `null` | `categories.yaml` (cwd) | Path to the human-edited category taxonomy YAML — see below. |
| `taxonomy_reload_interval_seconds` | float | `2.0` | How often the background thread checks the taxonomy file's mtime for hot-reload. |
| `embedding_model_name` | string | `"all-MiniLM-L6-v2"` | Any `sentence-transformers` model name; small/CPU-only ones are the point of this step. |
| `classification_text_chars` | int | `1200` | How much of the extracted text (plus a detected heading) gets embedded per document. |
| `min_classification_text_length` | int | `20` | Below this many characters, skip embedding entirely and route to review as `"insufficient text"`. |
| `auto_file_threshold` | float | `0.75` | Top match at or above this, with no close runner-up, auto-files. |
| `close_call_margin` | float | `0.05` | If the top two categories are within this margin, it's ambiguous regardless of absolute score — routes to review. |
| `uncategorized_floor` | float | `0.35` | Below this, nothing in the taxonomy resembles the document — flagged distinctly, suggesting a new category may be needed. |
| `centroid_drift_weight` | float | `0.10` | Weight given to a newly confirmed document when blended into its category's centroid (0.10 = 90% existing / 10% new). |
| `corrections_db_file` | string or `null` | OS app-data dir (see below) | Path to the SQLite database of recorded corrections. |

Default `state_file`/`extraction_cache_file`/`corrections_db_file` location by OS when not set:

- macOS: `~/Library/Application Support/FileOrganizer/{watcher_state,extraction_cache,corrections}.{json,sqlite3}`
- Windows: `%LOCALAPPDATA%\FileOrganizer\{watcher_state,extraction_cache,corrections}.{json,sqlite3}`
- Linux: `$XDG_DATA_HOME/FileOrganizer/{watcher_state,extraction_cache,corrections}.{json,sqlite3}` (or `~/.local/share/...`)

See [`config.example.yaml`](config.example.yaml) for a filled-out example.

### Threshold calibration — read before trusting the defaults

The `0.75`/`0.05`/`0.35` defaults above are the values requested by this
step's spec, but they assume higher absolute cosine similarities than
`all-MiniLM-L6-v2` actually produces for short, abstract category
descriptions compared to real documents. In testing, a real invoice scored
**~0.38** against an "Invoices" description (not ~0.75), while two different
real invoices scored **~0.59** against each other. In other words: this
model separates *document-to-abstract-description* similarity from
*document-to-document* similarity by a wide margin, and centroid drift
(blending in confirmed real documents) is what closes that gap — it is not
optional polish, it is load-bearing for this model. The end-to-end smoke
test in this repo uses recalibrated values (`auto_file_threshold=0.35`,
`uncategorized_floor=0.15`, `close_call_margin=0.05` — the last one turned
out fine at the spec default) that were derived empirically the same way
you'd calibrate for your own documents: classify a handful of known-good
examples, look at the actual top/runner-up scores logged, and set the
thresholds relative to what you observe rather than assuming 0.75 is
reachable cold-start.

**Semantically similar categories** — the desktop app's starter taxonomy
(`STARTER_CATEGORIES` in `api.py`) includes three categories whose purpose
overlaps by design: Reference, Research, and Information. Calibration
against `all-MiniLM-L6-v2` confirms they're genuinely hard for this model
to tell apart: their description embeddings sit at 0.31-0.48 cosine
similarity with each other (vs. 0.07-0.39 against the other four
categories), and a small hand-built test set of representative documents
(assembly instructions, literature review notes, a library FAQ handout,
etc.) was only correctly top-ranked 5/9 of the time on description
similarity alone, even after tightening the three descriptions to
emphasize the intended distinction (Reference = *instructions for a
specific product*, Research = *original notes/findings you produced*,
Information = *someone else's explainer for casual reading*). As with the
thresholds above, this is a property of the model, not a bug: expect these
three to need real corrections through the review queue before centroid
drift makes them reliably separable, and if your own documents don't
naturally split this finely, consider merging Research and Information
(the closest pair, ~0.47-0.48) into one category instead of fighting the
model on wording.

## Category taxonomy (`categories.yaml`)

```yaml
categories:
  - name: Invoices
    path: Finance/Invoices
    description: Bills, receipts, and payment confirmations from vendors
    keywords: [invoice, receipt, amount due, payment]
  - name: Contracts
    path: Legal/Contracts
    description: Signed agreements, NDAs, terms of service documents
```

- `name` — must be unique; this is what gets returned in `ClassificationResult.category`.
- `path` — the destination folder Step 4 (the file-mover) will use; not touched by this step.
- `description` — required in practice (an empty one falls back to embedding just the category name, which works poorly). This is the text that gets embedded to form the category's base vector.
- `keywords` — optional; appended to the description before embedding for an extra nudge.

Edit this file while the service is running and it picks up the change
within `taxonomy_reload_interval_seconds` — no restart needed. `TaxonomyManager`
also exposes `add_category()`/`update_category()`/`remove_category()` for a
future review-queue UI to call directly instead of writing YAML by hand;
either path ends up persisted to the same file.

## Behavior notes

- **Debounce/settle**: an event only fires once a file's `(size, mtime)` stop
  changing for `debounce_seconds`. This absorbs staged writes (temp file →
  rename, or chunked writes) so a "Save As" from Word produces exactly one
  `created` event, not one per intermediate state.
- **Locked files**: if a file can't be opened for reading once it looks
  stable (common on Windows while another process holds it open), the
  watcher retries on the same debounce interval (up to 30 attempts) instead
  of firing prematurely or giving up immediately.
- **Dedup**: events carry a SHA-256 `content_hash`. If a file's metadata
  changes (e.g. a `touch`) but its content hash is unchanged, no event is
  emitted — this also applies across the crash-recovery reconciliation path.
- **Crash recovery**: on `start()`, each watched directory's current contents
  are compared against the last saved state file. Files added, changed, or
  removed while the process wasn't running are reported as if they had just
  happened, before live watching begins.
- **Clean shutdown**: `stop()` cancels all pending debounce timers, runs one
  final synchronous stability check for anything mid-debounce so in-flight
  work isn't silently lost, then stops the observer and dispatch thread.

### Step 2 extraction behavior

- **Two-stage PDF handling**: text-layer extraction (PyMuPDF) is always
  tried first. Only if the average characters-per-page falls below
  `pdf_min_chars_per_page` is the PDF treated as scanned and rendered
  page-by-page for OCR.
- **Protected files**: a `.docx`/`.odt` wrapped in encryption, or a PDF that
  needs a password, comes back with `status="protected"` — detected at the
  container/format level (OLE magic bytes for OOXML, the ODF manifest's
  `encryption-data` element, or PyMuPDF's `is_encrypted`/`authenticate`),
  not by guessing at exception text.
- **Corrupt/truncated files**: parser exceptions are caught per format;
  if no text at all could be recovered the result is `status="failed"` with
  the reason in `errors`, never an unhandled exception.
- **Missing tools**: checked once at `ExtractionService.__init__`, not per
  file — see "External tools" above.
- **Text cleaning**: whitespace is normalized (blank-line runs collapsed,
  paragraph breaks kept) and a best-effort heuristic strips lines that
  recur on more than half of a PDF's pages (running headers/footers/page
  numbers, with page numbers normalized so "Page 3 of 10" still matches
  "Page 4 of 10"). OCR text is never spell-corrected — only flagged via
  `quality`/`ocr_confidence` so the classifier can weight it appropriately.
- **Caching**: results are cached by `content_hash` (from the Step 1
  `FileEvent`), so re-processing an unchanged file — even under a different
  path — is skipped.

### Step 3 classification behavior

- **Decision order matters**: for each document, the checks run
  uncategorized-floor → close-call → auto-file-threshold → low-confidence,
  in that order. A close call is checked *before* the auto-file threshold
  specifically so two categories scoring 0.90 and 0.89 still route to review
  instead of picking arbitrarily — "regardless of absolute score," per spec.
- **Insufficient text**: documents with fewer than `min_classification_text_length`
  characters (empty extraction, a failed/protected/unavailable Step 2 result,
  etc.) are routed to review as `review_insufficient_text` without ever
  calling the embedding model.
- **No categories configured**: an empty or missing taxonomy routes every
  document to `review_uncategorized` with an explanatory error, rather than
  crashing — check the startup log for "Taxonomy file not found".
- **The feedback loop is the accuracy mechanism**: `record_correction(file_path,
  category, extracted_text)` embeds the confirmed document, stores it in
  SQLite, and blends it into that category's live centroid
  (`centroid_drift_weight`). `rebuild_centroids()` recomputes every
  centroid from scratch — the base description embedding, replayed through
  all historical corrections for that category in chronological order — for
  when drift needs a reset; it also runs automatically on every taxonomy
  reload.
- **Never crashes on one bad document**: both `classify()` and
  `classify_batch()` catch per-document exceptions and return a
  `review_uncategorized` result with the error attached, rather than
  stopping the queue or the batch.
- **Model load is a hard dependency**: unlike Steps 1-2 (which degrade a
  missing external tool to `status="unavailable"` per file),
  `ClassifierService.__init__` raises immediately if the embedding model
  fails to load — there's no LLM fallback for this step, so a broken
  embedding model must stop startup loudly rather than silently produce
  meaningless classifications.

## Tests

```bash
pip install -r requirements-dev.txt
pytest tests/ -v
```

Step 1: debounce/settle timing, ignored-pattern and extension filtering,
oversized-file handling, dedup of identical content, and crash-recovery
reconciliation — all via `tmp_path` fixtures, no real OS-level file watching
required.

Step 2: one test module per format (`tests/test_extract_*.py`), each against
small generated fixtures (see `tests/fixture_builders.py`), covering the
success path, protected/encrypted detection, and corrupt-file handling; a
scanned-image PDF fixture exercises the OCR fallback (tesseract itself is
mocked for determinism, `doc_legacy_extractor` is tested against a fake
`soffice`/`antiword` executable so the real subprocess/timeout code path is
exercised without needing LibreOffice installed); `tests/test_extraction_service.py`
covers the cache and the async worker-pool path end-to-end.

Step 3: `tests/test_taxonomy.py` covers YAML loading, CRUD persistence, and
both direct and background-thread hot-reload; `tests/test_embedding_matcher.py`
covers the pure similarity/ranking math plus one real-model integration check;
`tests/test_corrections.py` covers the centroid-drift math, SQLite storage,
and chronological-replay rebuild; `tests/test_classifier.py` drives every
threshold-decision branch (auto-file, close-call, low-confidence,
uncategorized, insufficient-text, one-bad-document-in-a-batch) with a
deterministic fake embedding matcher (`tests/fake_embedding_matcher.py`) so
each branch is hit exactly, plus an integration test proving centroid drift
measurably raises a borderline document's score after several corrections.

Step 4 (Python side): `tests/test_topic_extractor.py` covers heading/keyword
derivation in isolation; `tests/test_app_db.py` covers the activity/review-
queue/undo-log/file-index SQLite tables and GUI settings JSON roundtrip;
`tests/test_pipeline_runtime.py` covers the full move/stage/confirm/undo
lifecycle including that the file index follows a single file through every
move (keyed by content hash, never duplicated) and that pausing skips
processing entirely. The Rust/frontend side has no automated tests — verified
by hand (backend lifecycle via curl, UI via a real running backend loaded in
a browser, and the final packaged `.app` launched directly) since this is a
GUI shell with no meaningful unit-testable logic of its own.

## Step 4 file moving (`main.py`, CLI)

`main.py` wires a fourth stage onto Steps 1-3: [`file_watcher/mover.py`](file_watcher/mover.py)'s
`FileMoverService.move(classification_result) -> MoveResult` physically
files each classified document into `<organized_root>/<category.path>`
(review-routed documents go to `<organized_root>/_Needs Review` instead),
maintaining a SQLite undo log via [`file_watcher/undo.py`](file_watcher/undo.py).
Compared to the desktop app's `file_mover.py` (below), this is the more
heavily hardened implementation: locked-file retry with backoff, atomic
same-volume moves vs. copy-verify-delete across volumes (never deletes the
source before the copy's content hash is confirmed), content-hash
duplicate skipping, and disk-full/permission-specific failure statuses
that halt further moves instead of retrying blindly. See
[`file_watcher/collision.py`](file_watcher/collision.py) for the naming-
collision/duplicate rules shared between a forward move and an undo. It is
currently wired into `main.py` only — the desktop app's `pipeline_runtime.py`
still uses the simpler `file_mover.py` in production; migrating the GUI
onto `mover.py`/`undo.py` would be a reasonable follow-up but hasn't been
done here to avoid touching the already-shipped GUI path.

## Desktop app (Step 4)

`desktop-app/` is a Tauri (Rust shell + vanilla HTML/CSS/JS frontend, no
bundler) app that wraps Steps 1-3 into an installable, windowed application
with a system tray icon. It does not change any pipeline logic — it's a
thin shell around `api.py`, a FastAPI wrapper exposing the pipeline over a
local HTTP API on `127.0.0.1` (OS-assigned free port).

**Architecture**

- [`api.py`](api.py) — FastAPI app: onboarding, status, activity feed,
  review-queue list/confirm/bulk-confirm, category CRUD, watched-folder
  CRUD, settings get/set, undo log, pause/resume. Binds an ephemeral port
  and prints `PORT=<n>` as the first line of stdout so the Rust shell can
  capture it.
- [`file_watcher/pipeline_runtime.py`](file_watcher/pipeline_runtime.py) —
  wires `FolderWatcher` → `ExtractionService` → `ClassifierService` →
  [`file_mover.py`](file_watcher/file_mover.py) together: auto-filed
  documents get moved into `<organized_root>/<category.path>`; everything
  else gets staged into a review folder and recorded via
  [`app_db.py`](file_watcher/app_db.py) (SQLite: activity log, review queue,
  undo log, file index; JSON: onboarding/settings state).
- [`file_watcher/topic_extractor.py`](file_watcher/topic_extractor.py) —
  derives a per-file "topic" (heading + keyword phrases) from its extracted
  text with plain term-frequency, no LLM/ML model — see "Files browser"
  below.
- [`desktop-app/src-tauri/src/lib.rs`](desktop-app/src-tauri/src/lib.rs) —
  spawns the backend as a sidecar process, restarts it on an unexpected
  crash (bounded retries, surfaced to the UI rather than looping forever),
  polls `/status` to keep the tray icon's badge/tooltip current and fire
  native notifications, and provides the native folder-picker/notification/
  open-file Tauri commands the frontend calls.
- [`desktop-app/src/`](desktop-app/src/) — the frontend: `app.js` (boot
  sequence + router), `onboarding.js`, `dashboard.js`, `reviewQueue.js`,
  `files.js`, `settings.js`, `api.js` (the only thing that talks to the
  backend), and `tauri.js` (thin wrapper over the injected
  `window.__TAURI__` bridge).

**Files browser** (the fourth sidebar tab): every file the pipeline has
ever touched, wherever it currently lives — auto-filed, awaiting review, or
undone — with a search box, a status filter, and an Open button (native
"launch with default app" via `tauri-plugin-opener`, never a raw filesystem
path handed to the frontend). Backed by `file_index`, a SQLite table keyed
by content hash so the same row follows a file through every move
(auto-file → confirm → undo all update it in place rather than creating
duplicates). Each row's "topic" is a heading (first short line of the
document) plus a few keyword phrases (stopword-filtered term frequency) —
deliberately not an LLM summary, consistent with the fully-local, no-LLM
design used throughout this app; see `topic_extractor.py`.

**Two important things that only showed up when actually running the
built app** (not from reading the code):

1. **Reprocessing loop.** The review-staging and auto-file destination
   folders must never be nested inside a *recursively watched* folder —
   moving a file into them would immediately re-trigger the watcher on
   that same file. Onboarding defaults both to siblings of the watched
   folder, and both `/onboarding/complete` and `/settings` reject a
   configuration that would nest one inside the other.
2. **`multiprocessing.freeze_support()`.** Without it, every extraction
   worker `ProcessPoolExecutor` spawns inside the frozen app re-launches
   the *entire* backend (new server, new port) instead of running as a
   worker — see [`packaging/README.md`](packaging/README.md).

**Dev workflow**: `cd desktop-app && cargo tauri dev` (runs the backend
straight from the repo's `.venv`, no freezing). **Packaging**: see
[`packaging/README.md`](packaging/README.md) for the full production build
(PyInstaller onedir + Tauri resource bundling, and why onefile mode was
rejected — it added ~85s to every single launch).

## Out of scope (by design)

No file moving/renaming (Step 4), no review-queue UI (Step 5) beyond the
`record_correction` hook it will call, no GUI, no handling of non-text file
types (standalone images, video, etc.), and no LLM calls anywhere in Step 3.
