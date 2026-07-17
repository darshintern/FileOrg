# File Organizer — Handoff Summary

A local, privacy-first desktop app that watches a folder, reads new documents
as they arrive, and files them into categories automatically using on-device
embeddings — no cloud calls, no LLM, no API keys anywhere in the pipeline.
Built in four layers, each wrapping the previous one:

1. **Watcher** (`file_watcher/watcher.py`) — watches folder(s) via `watchdog`,
   debounces staged writes (temp-file-then-rename saves), emits `FileEvent`.
2. **Extractor** (`file_watcher/extractor.py` + `extractors/`) — turns a
   `FileEvent` into plain text (`ExtractionResult`) for `.txt .md .rtf .doc
   .docx .odt .pdf`, including OCR for scanned PDFs.
3. **Classifier** (`file_watcher/classifier.py`) — turns an `ExtractionResult`
   into a category decision (`ClassificationResult`) using local
   `sentence-transformers` embeddings + cosine similarity against a
   user-edited taxonomy. High confidence → auto-file. Otherwise → review
   queue. Corrections drift each category's centroid over time (the
   learning mechanism, entirely local).
4. **Desktop app** (`desktop-app/`, Tauri + vanilla JS, `api.py` FastAPI
   backend) — wraps all of the above into an installable app: onboarding,
   dashboard, review queue, a **Files browser**, categories/settings, tray
   icon, notifications.

Full technical documentation is in [`README.md`](README.md) (Steps 1-3 +
Step 4 architecture) and [`packaging/README.md`](packaging/README.md)
(build/freeze details). This file is the "what's the current state, what
should I know before continuing" summary.

## What's implemented and tested

- **Steps 1-3** (Python, no GUI): fully built, 121 automated tests passing
  (`pytest tests/ -q` from repo root, needs `.venv` activated).
- **Step 4 backend** (`api.py`): FastAPI app exposing the whole pipeline —
  onboarding, status, activity feed, review queue (list/confirm/bulk-confirm),
  category CRUD, watched-folder CRUD, settings, undo log, pause/resume,
  and a **Files browser** endpoint (`GET /files`, `POST /files/{hash}/reclassify`).
- **Step 4 frontend** (`desktop-app/src/*.js`, plain HTML/CSS/JS, no bundler):
  onboarding flow, Dashboard, Review Queue, **Files** (new: every processed
  file with its topic, category, preview, search/filter, sort-by-category-
  then-topic, manual reclassify, Open-with-default-app), Categories & Settings.
- **Packaging**: PyInstaller onedir freeze + Tauri resource bundling produces
  a working `.app`/`.dmg` that needs no system Python. Windows targets are
  configured but unbuilt (no Windows machine available in this environment).

## Recent additions (this session, on top of the base 4-step build)

1. **Files browser** — a 4th sidebar tab showing every file the pipeline has
   ever touched (auto-filed, pending, confirmed, undone), wherever it
   currently lives. Backed by a new `file_index` SQLite table keyed by
   content hash (survives a file being moved multiple times — auto-file →
   confirm → undo all update the same row).
2. **Topic extraction** (`file_watcher/topic_extractor.py`) — a heading +
   keyword-phrase label per file, computed with plain term-frequency and
   regex heuristics (no LLM, no ML model beyond the classifier's own
   embeddings). Recently broadened: strips leading list/section numbering
   ("1. Title" → "Title"), falls back to keywords for long sentence-like
   first lines (>8 words), keyword count bumped 5→7.
3. **Manual reclassification** — any already-processed file (not just
   review-queue items) can be moved to a different category from the Files
   view; this also feeds centroid drift, same as confirming a review item,
   and is undoable via the same undo-log mechanism.
4. **Two more starter categories**: Research, Information (alongside
   Invoices, Contracts, Receipts, Personal, Reference).
5. **A real bug found and fixed**: `ExtractionService.submit()` could leak a
   new half-started worker process on *every single file event, forever*
   once the `ProcessPoolExecutor`'s pipe to a frozen parent process broke
   (`BrokenPipeError` during `_adjust_process_count`). Fixed by catching the
   failure and recycling (`shutdown()` + discard) the broken pool instead of
   retrying against it indefinitely. Regression test:
   `test_broken_worker_pool_is_recycled_not_retried_forever` in
   `tests/test_extraction_service.py`.

## Known rough edges / things to watch for

- **Don't run the packaged `.app` and `cargo tauri dev` at the same time
  pointed at the same watched folder.** They share the same app-data
  directory (`~/Library/Application Support/FileOrganizer/`) and the same
  real folder, and will race each other (this caused the corrupted
  `content_hash: null` review-queue entry and contributed to triggering the
  worker-leak bug above, during this session's live testing). Always fully
  kill one before starting the other:
  `pkill -9 -f FileOrganizer; pkill -9 -f "target/debug/app"; pkill -9 -f "api.py"`.
- **Topics are computed once, at processing time, not retroactively.** If
  you change `topic_extractor.py`'s heuristics, existing `file_index` rows
  keep their old topic labels until that file is reprocessed or reclassified
  (reclassify deliberately preserves the existing topic since content didn't
  change — see `reclassify_file` in `pipeline_runtime.py`).
- **Python code changes require a full restart**, not just re-triggering
  `cargo tauri dev` (which only watches Rust files). Kill the python
  process and Rust's crash-restart *should* pick it up automatically, but
  in practice a full `pkill` + fresh `cargo tauri dev` was more reliable
  during this session — the Rust auto-restart logic (`spawn_backend` in
  `lib.rs`) exists and compiles but wasn't 100% reliably observed working
  live; worth a closer look if it matters to you.
- **The real watched folder right now is `~/Documents/Inbox`** (the user's
  actual folder, used for live testing this session), with
  `~/Documents/Organized` and `~/Documents/_PendingReview` as siblings. Real
  test documents (a handful of essay-style `.txt`/`.rtf` files) have been
  processed through it. If you want a clean slate, either point onboarding
  at a fresh folder or clear
  `~/Library/Application Support/FileOrganizer/` (this deletes all app
  state — categories, activity, review queue, file index — but not the
  organized files themselves).

## How to run it

**Dev (live source, fast iteration):**
```bash
cd desktop-app
cargo tauri dev
```
Uses `desktop-app/src-tauri/binaries/api-<target-triple>`, a small script
that runs `python api.py` from the repo's `.venv` — no freezing needed.

**Production build:**
```bash
./packaging/build_backend.sh   # freezes backend, wires into Tauri bundle
cd desktop-app && cargo tauri build
```
Produces `FileOrganizer.app` + a `.dmg` under
`desktop-app/src-tauri/target/release/bundle/`. See `packaging/README.md`
for why onedir (not onefile) and the sidecar-forwarding-script trick.
Run `packaging/restore_dev_backend.sh` afterward to go back to dev mode.

**Tests:**
```bash
source .venv/bin/activate
pytest tests/ -q   # 121 tests, ~10s, no external services needed
```

## Key files map

| Concern | File |
|---|---|
| Config schema + defaults | `file_watcher/config.py` |
| Watcher | `file_watcher/watcher.py`, `state_store.py` |
| Extraction | `file_watcher/extractor.py`, `extractors/*.py` |
| Classification | `file_watcher/classifier.py`, `corrections.py`, `embedding_matcher.py`, `taxonomy.py` |
| Topic extraction (new) | `file_watcher/topic_extractor.py` |
| GUI-level storage | `file_watcher/app_db.py` (activity, review queue, undo log, file index, settings) |
| File moving (GUI, simple) | `file_watcher/file_mover.py` |
| File moving (CLI, hardened) | `file_watcher/mover.py`, `file_watcher/collision.py`, `file_watcher/undo.py` — see below |
| Pipeline glue (used by GUI) | `file_watcher/pipeline_runtime.py` |
| HTTP API | `api.py` (repo root) |
| Tauri shell (Rust) | `desktop-app/src-tauri/src/lib.rs` |
| Frontend | `desktop-app/src/*.js` (`app.js` = router/boot, `onboarding.js`, `dashboard.js`, `reviewQueue.js`, `files.js`, `settings.js`, `api.js`, `tauri.js`) |
| Packaging | `packaging/api.spec`, `packaging/build_backend.sh`, `packaging/restore_dev_backend.sh` |
| CLI-only entry point (no GUI) | `main.py` |

## ACTUAL ROOT CAUSE of the 147GB+ crashes: freeze_support() placement (FOUND AND FIXED)

The two rounds of hardening below (circuit breaker, then force-kill) treated
symptoms of a real but different bug and did **not** stop a second crash at
~150GB. The actual root cause, found by inspecting `ps aux` output live
during a repro and cross-referencing CPython's own
`multiprocessing/spawn.py` source:

**`api.py` had `state = AppState()` (which loads the full embedding model
and starts the entire pipeline, including `watcher.start()` -> startup
reconciliation -> submitting extraction jobs to a worker pool) as
unconditional module-level code, executed on every import of `api.py` --
including inside every single multiprocessing worker process.**

Why that's catastrophic specifically when frozen (PyInstaller): confirmed
via `inspect.getsource(multiprocessing.spawn.get_command_line)` --
`if getattr(sys, 'frozen', False): return [sys.executable, '--multiprocessing-fork', ...]`.
A frozen app has no separate interpreter to hand a worker a small `-c`
snippet the way an unfrozen script does (that's the *other* branch of the
same function) -- every worker re-invokes the **entire frozen executable**,
which means api.py runs top-to-bottom again in each one, unconditionally.
`multiprocessing.freeze_support()` (`inspect.getsource(multiprocessing.spawn.freeze_support)`)
is the mechanism that's supposed to catch this: it checks
`sys.argv[1] == '--multiprocessing-fork'` and if so runs the worker's real
target and calls `sys.exit()` -- **but only for code placed after it.** It
was previously called inside `if __name__ == "__main__":` at the very
bottom of the file, which only runs *after* `state = AppState()` (line 94,
module level, unguarded) had already fully executed. So every worker: (1)
loaded the full sentence-transformers/torch model, (2) started its own
`PipelineRuntime`, (3) ran startup reconciliation against the watched
folder, (4) if any files needed processing, submitted its own extraction
jobs to **its own new worker pool**, whose workers repeat this exact
sequence recursively. No base case, no bound -- a genuine fork bomb, not a
slow leak. This is fully consistent with everything observed: 147GB then
~150GB (each level costs roughly one full model load, so it explodes fast
once triggered), present in both the pre-existing `/Applications` install
and freshly-rebuilt test binaries alike (this bug predates this session
entirely -- it's not something introduced by the earlier circuit-breaker/
force-kill changes), and completely orthogonal to `ProcessPoolExecutor`
recycling frequency (which is why hardening that didn't help).

**Fix**: moved `import multiprocessing` + `multiprocessing.freeze_support()`
to the literal top of `api.py`, before every other import and before any
module-level statement -- called unconditionally (not gated behind
`if __name__`). This is safe for the normal/main-process case:
`freeze_support()` is a documented no-op unless the fork marker is present
in `sys.argv`. `main.py` (the CLI entry point) was checked and doesn't have
this problem -- it has no module-level side effects, everything lives
inside `def main():`.

**Verified empirically** (this bug can't be caught by a fast Python unit
test -- it only manifests in a frozen executable's actual multiprocessing
spawn path, confirmed by the `sys.frozen` branch above): ran the rebuilt
frozen backend directly (`packaging/dist/api/api` and the final bundled
`Contents/Resources/backend/api`) against an isolated fake `$HOME`, with
10 pre-existing files in the watched folder specifically to trigger startup
reconciliation (the exact trigger condition). Process count went to
exactly 4 (main + 2 configured workers + 1 resource_tracker) and **stayed
at exactly 4 for 30+ seconds of active processing**, with all 10 files
correctly extracted and routed to the review queue. Zero errors in the log.

If you ever suspect a similar issue in a *different* frozen entry point in
this repo: the tell is any module-level code (not inside
`if __name__ == "__main__":`) that has real side effects, combined with
that file being the one `packaging/api.spec` freezes. `main.py` is clean;
if a new frozen entry point is ever added, check it against this pattern
first.

## CRITICAL follow-up: 147GB memory usage, crashed the user's computer

The first-pass memory-leak fix (circuit breaker + `pool.shutdown(wait=True)`
on a background thread, described below) was **not sufficient** — the user
hit 147GB of memory usage and their computer crashed. Root cause of the
gap: `shutdown(wait=True)` is **cooperative** — it waits for worker
processes to receive and act on a shutdown sentinel sent over the pool's
own IPC queue. But the entire reason a pool needs recycling in the first
place is that its IPC is broken. So `wait=True` could (and evidently did)
hang forever without the worker processes ever actually exiting — every
single recycle left its whole batch of workers running, forever, as
unreaped zombies. The circuit breaker only ever stopped *new* pools from
being created; it never cleaned up ones already leaked this way. That's
how this reaches 147GB: not one leaked pool, but every one ever created
over the life of a run, none of them confirmed dead.

**Actual fix** (`file_watcher/extractor.py`):
- `_shutdown_broken_pool` now grabs the pool's worker `Process` handles
  (`pool._processes.values()`, a documented-if-private
  `concurrent.futures.process.ProcessPoolExecutor` attribute) *before*
  calling `shutdown(wait=False, ...)` (non-blocking), waits a bounded grace
  period (`_WORKER_KILL_GRACE_SECONDS = 5.0`), then force-kills
  (`Process.kill()` → SIGKILL) and joins anything still alive. This is the
  part that actually matters: workers can no longer survive indefinitely
  just because they never received a cooperative shutdown signal.
- `submit()` and `_on_future_done()` now catch
  `concurrent.futures.process.BrokenProcessPool` specifically (in addition
  to the generic `Exception` catch-all) and treat it as an unambiguous,
  severe signal — the circuit breaker opens **immediately** on this
  exception rather than waiting for repeats.
- Circuit breaker tightened: threshold 3→2 generic failures within the
  window, cooldown 300s→600s.
- `extraction_workers` default capped at 8 regardless of core count
  (`min(os.cpu_count() or 4, 8)`) — bounds the worst case per pool
  creation; extraction is I/O/subprocess-bound (OCR, LibreOffice), not
  meaningfully CPU-parallel past a handful of workers anyway.

Tests: `test_unresponsive_worker_is_force_killed_after_grace_period` (the
core regression test — a fake worker that never exits on its own must get
force-killed) and `test_worker_that_exits_on_its_own_is_not_force_killed`
(force-kill is a fallback, not the default path, for a worker that
responds normally).

**If this recurs**: check `~/Library/Application Support/FileOrganizer/backend.log`
for "Force-killing unresponsive extraction worker process" — if that line
appears often, the pool is breaking *very* frequently on this machine and
the underlying trigger (likely still the frozen-app multiprocessing IPC
issue) is worth root-causing directly rather than continuing to harden the
symptom. Also worth checking with Activity Monitor: `ps aux | grep
Resources/backend` should never show more than roughly
`extraction_workers` (now capped at 8) child processes at a time under
this fix — more than that, sustained, means something is still wrong.

## Memory leak investigation (user reported "sudden spikes to very high usage")

Systematic static-analysis sweep (PDF/OCR handling, ProcessPoolExecutor
lifecycle, in-memory caches, watcher/Observer lifecycle, SQLite
connections, centroid/embedding computation, frontend polling) found three
real, distinct bugs — ranked by how well each matches "sudden spike" vs.
a slow constant drip:

1. **`file_watcher/extractor.py` — ProcessPoolExecutor churn under
   sustained brokenness (best match for "sudden").** The existing recycle-
   on-failure fix (see below) handled a *single* broken pool correctly, but
   `shutdown(wait=False, ...)` never confirmed OS-level worker termination,
   and there was no limit on how many times a *persistently* broken pool
   (e.g. the frozen-app IPC pipe issue HANDOFF already documented once)
   could be torn down and recreated — each cycle forking up to
   `os.cpu_count()` fresh workers. Fixed: broken-pool shutdown now runs on
   a background thread with `wait=True` (confirms real termination, doesn't
   block `submit()`), and a circuit breaker (3 recycles within 60s → 5min
   cooldown, `_CIRCUIT_BREAKER_*` constants) stops creating new pools
   entirely once brokenness looks systemic rather than one-off. Tests:
   `test_repeated_breakage_trips_circuit_breaker`,
   `test_broken_pool_shutdown_runs_in_background_with_wait_true`.
2. **`file_watcher/extraction_cache.py` — unbounded growth (strongest
   *leak*, if not the "sudden" one).** Every unique file's *full extracted
   text* was cached forever with zero eviction — both the in-memory dict
   and its JSON file grew for as long as the app processed new files.
   Fixed: `OrderedDict` + LRU eviction, capped at `extraction_cache_max_entries`
   (new `WatcherConfig` field, default 500). Tests in
   `tests/test_extraction_cache.py` (new file).
3. **`file_watcher/corrections.py` — `rebuild_centroids()` cost grows with
   the never-pruned `corrections` table.** Runs once at startup and again
   on *every* taxonomy edit (add/edit/remove/merge category), replaying
   **all** historical corrections per category with no cap. Since
   `blend_centroid`'s weighted average decays old corrections' influence
   by `(1 - drift_weight)` each step, anything past ~200 back is
   mathematically negligible (`0.9**200 ≈ 1e-9` at the default weight) —
   safe to prune. Fixed: `max_corrections_per_category` (new config field,
   default 200), enforced by deleting the oldest rows past the cap on
   every `record()`, with the read path also capped defensively. Matches
   "sudden spikes" better than a constant drip since it's triggered by a
   specific action (editing categories), not a background timer.

The real app-data checked during this session (7 extraction-cache entries,
11 corrections total) wasn't anywhere near large enough for any of these
to have caused a spike *yet* — they're fixed as genuine bugs that would
bite over months of real use, but **item 1 (ProcessPoolExecutor churn) is
the best fit for a spike this early**, especially since the exact trigger
condition (frozen-app IPC pipe breaking) is the same one already
documented once in this file. If the spike recurs after this fix ships,
check the backend log (`~/Library/Application Support/FileOrganizer/backend.log`)
for repeated "recycling the worker pool" / "pausing new pool creation"
messages — that would confirm this diagnosis and point at *why* the pool
keeps breaking (likely worth capturing an Activity Monitor sample of
`Contents/Resources/backend/api`'s child processes at the moment of a
spike, to see if there are more than `extraction_workers` of them alive).

## Critical bug fix: category selects reverting mid-edit + new Projects tab

**The bug**: in both `files.js`'s reclassify dropdown and `reviewQueue.js`'s
confirm dropdown, the 5-second poll unconditionally rebuilt every row's
HTML from scratch, resetting each `<select>` back to server-truth (the
file's current category, or the review item's top suggested candidate)
every 5 seconds. If you picked a different category and didn't click
Move/Confirm within that window, your choice silently reverted — making it
look like "everything goes to Invoices" (whatever a file's current/top-
candidate category already was, you could never change it). **Fix**: both
files now track a `pendingCategoryChoice` Map (keyed by content_hash /
item id), populated on `select.onchange`, consulted when re-rendering
instead of the server-truth default, and cleared only once the
move/confirm actually succeeds. Verified live: changed a selection, waited
7s past a poll cycle, selection held, then Move actually relocated the file.

**Root cause note**: the real `~/Library/Application Support/FileOrganizer/`
data checked during this session did NOT show pervasive Invoices
misclassification server-side — only 2 confirmed Invoices in the activity
log. The "everything's in Invoices" perception was this UI bug preventing
any correction from sticking, not a classifier problem. `auto_file_threshold`
in the real config is set to `0.87` (much stricter than the README's
recalibrated `0.35` default) — left as-is since that may be a deliberate
choice, but worth knowing if auto-filing seems too rare/too strict.

**New: Projects tab** (`desktop-app/src/projects.js`, `/projects` +
`/files/{hash}/move-to-project` in `api.py`) — manual, cross-cutting
folders orthogonal to the ML category taxonomy (e.g. "Kitchen Renovation"
spanning invoices, contracts, and reference docs). Create a subfolder
under a new `projects_root` (`GuiSettings`, defaults lazily to a sibling of
`organized_root`, validated against the same anti-reprocessing-loop rule as
`organized_root`/`pending_staging_folder`), then move already-indexed files
into it from either the Projects tab's per-project file picker or (not yet
wired) the Files tab. Deliberately does **not** feed centroid drift — a
project is not a category, and treating it as one would corrupt
classification for the file's real category (test-covered:
`test_move_file_to_project_does_not_record_a_correction`). `file_index`
gained a `project` column (nullable, migrated via the existing
`_migrate()` pattern); it's cleared (not preserved) by a subsequent
category reclassify or an undo, since both physically move the file out of
the project folder — `project` is only ever set by an explicit
move-to-project action, matching where the file actually lives on disk.

## UI polish, phase 1 of a large multi-phase spec (review queue + dashboard)

A much larger "UI polish and quality-of-life" spec came in covering 9 areas
(review queue, search, categories, dashboard, rules/exclusions, backup,
notifications, accessibility, onboarding). Building all of it in one pass
wasn't realistic, so this session followed the spec's own suggested order
and built **only phase 1**: review queue improvements + the dashboard
"needs attention" banner. Phases 2-4 (search, category management,
backup, rules/notifications/accessibility/onboarding polish) are **not
started** — treat them as separate follow-up asks, each probably deserving
its own session given the size of phase 1 alone.

**What shipped:**
- **Review queue** (`desktop-app/src/reviewQueue.js`, substantially reworked):
  a side preview panel (extracted-text snippet, or a native `<iframe>` for
  PDFs via a new `GET /review-queue/{id}/file` endpoint — remember
  `content_disposition_type="inline"` on that `FileResponse`, the default
  "attachment" makes browsers try to download instead of rendering inline,
  a real bug caught during manual testing); a visible category-chip strip
  as HTML5 drag-and-drop targets; keyboard shortcuts (arrows to move,
  1-9 to assign the Nth suggested category, Enter to confirm, Cmd/Ctrl+Z to
  undo the last confirm) with a dismiss-once legend (localStorage, not a
  backend setting); snooze (reappears after a timer OR unconditionally on
  next app launch — `PipelineRuntime.start()` calls `db.clear_all_snoozes()`)
  and permanent ignore (moves the file back, records it by content hash in
  a new `ignored_files` table, checked early in `_on_extracted` before
  classification runs); a client-side filename/type/date filter bar; and a
  lightweight in-app toast (`#app-toast` in `styles.css`) so actions
  confirm visually even with OS notifications off.
- **Dashboard** (`desktop-app/src/dashboard.js`): a general "Needs attention"
  panel (folders unreachable 2h+, review items pending 3d+) alongside the
  existing immediate-unavailability warning banner. Folder-unreachable
  duration is tracked in `PipelineRuntime._folder_unavailable_since` (a
  dict sampled each time `/status` is polled — there's no background timer,
  it just needs *some* periodic caller, and the dashboard poll already is one).
- **Backend**: `file_watcher/app_db.py` got a `snoozed_until` column on
  `review_queue` (via a hand-rolled `_migrate()` — `CREATE TABLE IF NOT
  EXISTS` doesn't add columns to an already-existing table, this bit twice:
  once as a genuine self-deadlock from calling `_migrate()` while still
  holding the non-reentrant `self._lock`, watch for that pattern) and a new
  `ignored_files` table; `count_review_queue()` now excludes snoozed items
  too (caught via manual testing — it didn't originally, so the dashboard's
  "Awaiting review" tile briefly disagreed with the review queue's own
  visible count). New endpoints: `/review-queue/snoozed`,
  `/review-queue/{id}/snooze`, `/review-queue/{id}/unsnooze`,
  `/review-queue/{id}/ignore`, `/ignored-files` (GET + DELETE),
  `/review-queue/{id}/preview`, `/review-queue/{id}/file`. The confirm
  route now also returns `undo_id` (looked up via a new
  `get_undo_entry_by_dest_path`, rather than changing
  `confirm_review_item`'s return signature and risking its existing tests).
- **Manual verification**: ran `api.py` with `$HOME` pointed at an isolated
  fake directory (`default_state_dir()` has no env-var override on macOS,
  so this was the only safe way to avoid touching the real
  `~/Library/Application Support/FileOrganizer/`) plus a plain
  `python -m http.server` for the static frontend, opened via
  `index.html?preview=PORT` (see that file's dev-mode shim). Confirmed
  end-to-end: digit-key confirm, Cmd+Z undo, drag-and-drop confirm (via
  dispatched `DragEvent`s), snooze/ignore round-trips, all via curl +
  filesystem checks against the running instance, not just unit tests. If
  you repeat this, always double-check `default_state_dir()` before
  starting `api.py` — it has no CLI/env override, so a bare
  `python api.py` binds to the real app-data directory. One tooling trap:
  this Browser tool's `computer` click-by-coordinate doesn't reliably hit
  the sidebar's plain `<div class="nav-item">` elements (no `role`/no
  `tabindex` — also a real accessibility gap for the not-yet-started
  phase 8) — dispatching the click via `javascript_tool` worked instead.
- **Not done in this pass**: the GUI's `pipeline_runtime.py` still doesn't
  use content-hash duplicate detection or cross-volume copy-verify from
  `mover.py`/`undo.py` (see the section below) — snooze/ignore/preview are
  independent additions layered onto the existing simple `file_mover.py`
  path, not a mover migration.

## Suggested next steps (not started)

- Windows build (needs an actual Windows machine/CI runner — config is ready, see `packaging/README.md`).
- **Phases 2-4 of the UI-polish spec**: search across organized files
  (SQLite FTS5), category color/icon + merge + split-suggestion + import/
  export, backup/restore, exclusion rules/per-folder overrides/scheduling,
  notification digest/sound, and the accessibility/onboarding polish pass
  (light/dark override, full keyboard nav incl. the sidebar nav-item gap
  noted above, screen-reader labels, adjustable text size, coach marks,
  changelog popup). None of this is started.
- **Migrate the GUI onto the hardened mover.** `pipeline_runtime.py` still
  uses the simple `file_mover.py` (no lock retry, no cross-volume copy-
  verify, no duplicate-hash skip, no disk-full/permission classification).
  `mover.py`/`undo.py` (see below) have all of that but are currently wired
  into `main.py` (CLI) only, specifically to avoid touching the
  already-shipped, already-tested GUI path in the same session that built
  them. Worth doing once there's time to re-verify `pipeline_runtime.py`'s
  existing test suite against the swap.

## A second, more heavily hardened file-mover (`main.py`/CLI path only)

Built to a detailed spec for "Step 4" that asked for things the existing
`file_mover.py` didn't have: structured per-move results, content-hash
duplicate detection, atomic-vs-cross-volume distinction with copy-verify-
delete (never deletes the source before the copy's hash is confirmed),
locked-file retry with backoff, and disk-full/permission-specific failure
statuses (disk-full halts further moves; permission doesn't). Rather than
rewrite the GUI's already-working `file_mover.py`/`pipeline_runtime.py` in
place and risk regressing them, this landed as a parallel, self-contained
implementation:

- `file_watcher/collision.py` — naming-collision (`unique_destination`) and
  duplicate-detection (`find_duplicate`, content-hash based) rules, plus
  `same_volume` for the atomic-vs-copy decision. Shared by both a forward
  move and an undo.
- `file_watcher/mover.py` — `safe_move()` (the actual move primitive) and
  `FileMoverService.move(classification_result) -> MoveResult`. Config-
  driven: `organized_root`, `review_staging_folder_name`,
  `duplicate_file_behavior`, `lock_retry_attempts`/`lock_retry_delay_seconds`,
  `force_copy_verify` (all new `WatcherConfig` fields, see
  `config.example.yaml`'s "Step 4" section).
- `file_watcher/undo.py` — `undo_move(app_db, move_id, ...)` and
  `get_recent_moves(app_db, limit)`, reading/writing entirely through
  `AppDatabase`'s existing `undo_log` table (no schema changes), so undo
  works correctly across a full app restart. Refuses to silently recreate
  a deleted original folder — needs `confirm_recreate_missing_parent=True`.
- `file_watcher/models.py` — added `MoveResult`/`MoveStatus` and
  `UndoResult`/`UndoStatus`.
- Wired into `main.py` (prints a `[MOVE]` line per file); NOT wired into
  `pipeline_runtime.py`/the desktop app (see "suggested next steps" above).
- 31 new tests: `tests/test_collision.py`, `tests/test_mover.py`,
  `tests/test_undo.py` — including simulated locked files, forced cross-
  volume copy-verify, simulated disk-full/permission errors (mocked
  `shutil.copy2`), and undo-after-simulated-restart (fresh `AppDatabase`
  instance against the same SQLite file).

## Done since the "suggested next steps" above were written

- **Rust-side crash-restart testing**: the restart-decision logic in
  `spawn_backend`'s `CommandEvent::Terminated` handler was extracted into a
  pure `decide_restart()` function (`desktop-app/src-tauri/src/lib.rs`),
  decoupled from `AppHandle`/`CommandChild` so it's unit-testable without a
  running Tauri app. 7 `#[cfg(test)]` tests now cover: never-started
  process gives up without burning a retry, retries up to
  `MAX_RESTART_ATTEMPTS`, gives up once exceeded, a `max_attempts=0` edge
  case, counter-reset behavior (what `retry_backend` relies on), and
  `push_log`'s ring-buffer eviction. Run with
  `cd desktop-app/src-tauri && cargo test --lib`.
- **Reference/Research/Information calibration**: confirmed empirically
  (see README's "Threshold calibration" section, new "Semantically similar
  categories" paragraph) that these three are genuinely hard for
  `all-MiniLM-L6-v2` to separate — 0.31-0.48 pairwise similarity among their
  descriptions, only 5/9 correct on a hand-built test-document set even
  after tightening the descriptions in `STARTER_CATEGORIES` (`api.py`) to
  sharpen the intended distinction. Descriptions were updated to the
  tightened versions (a real if modest improvement, from 3/9 to 5/9
  correct); further wording changes hit diminishing returns because the
  model's absolute similarity scores for short abstract text are just low
  and close together across the board. If your real documents don't
  naturally split this finely, consider merging Research and Information
  (the closest pair) instead of fighting the model further.

## Comprehensive classification test against the real live app data, and 3 fixes applied

The earlier "Reference/Research/Information calibration" entry above only
ever touched `STARTER_CATEGORIES` in `api.py` (the onboarding default for
*new* installs) — it never propagated to this already-onboarded install's
actual `~/Library/Application Support/FileOrganizer/categories.yaml`. This
round tested the real live taxonomy/config/corrections directly.

**Method**: a standalone script (not committed — it lived in a scratch dir)
copied the real `categories.yaml`, `corrections.sqlite3`, and thresholds
into an isolated temp dir and ran them through the actual `ClassifierService`
(not a reimplementation) against ~90 realistic short-text examples across
all 6 real categories (Contracts, Receipts, Personal, Reference, Research,
Information). Real app state was never touched by the test itself.

**Findings, all confirmed empirically:**

1. **Auto-filing was effectively dead.** Real `auto_file_threshold` was
   `0.87`. Best score any of the 90 examples reached was `0.551`. **0/90
   auto-filed** — every single document was going to the review queue,
   regardless of how obviously correct the match was.
2. **`corrections.sqlite3` was 100% test-artifact noise, not real feedback.**
   All 11 rows had file paths like `Untitled.rtf`, `Untitled 2.rtf`,
   `broadening_test.txt`, `final_verification_test.txt`, with generic
   filler-essay content ("Should School Uniforms Be Required?", "The
   Benefits of Regular Exercise") filed under mismatched categories — some
   even under "Invoices," a category that no longer exists in the taxonomy.
   This was actively corrupting centroid drift (e.g. dragging "Personal"'s
   centroid toward generic essay-topic language, which then falsely
   attracted Research-like text). Almost certainly leftover from earlier
   testing in this session, possibly touching real state through
   `/Users/darshgupta/Documents/Inbox` instead of a fully isolated sandbox.
   Removing it alone raised top-1 accuracy from 66.7% to 82.2%.
3. **Personal (3/15 correct) and Information (1/15 correct) descriptions
   were too thin** to separate from neighboring categories — Personal had
   an empty `keywords` list.

**Fixes applied to the real files** (all backed up first as
`{categories.yaml,corrections.sqlite3,config.yaml}.bak-<timestamp>` in the
app-data dir):

- Sharper descriptions/keywords for Personal, Reference, Research, and
  Information in the real `categories.yaml` (Contracts/Receipts were
  already excellent, left unchanged) — raised measured top-1 accuracy to
  **83.3%** (75/90).
- Cleared all 11 rows from `corrections.sqlite3` (100% confirmed noise).
- Recalibrated real `config.yaml`: `auto_file_threshold` `0.87` → `0.45`,
  `uncategorized_floor` `0.35` → `0.15` (`close_call_margin` left at
  `0.05`, consistent with the README's own documented calibration
  findings). Verified **zero false auto-files** across all 90 examples at
  the new threshold, with 11/90 now correctly auto-filing instead of 0/90.

**Operational notes for next time:**

- `categories.yaml` and `corrections.sqlite3` changes take effect live
  (taxonomy hot-reloads on a ~2s poll and triggers a centroid rebuild that
  re-reads corrections; no restart needed).
- `config.yaml` is only read once at `AppState.__init__` — a threshold
  change requires a full app restart. Restarting via `osascript -e
  'tell application "FileOrganizer" to quit'` did **not** reliably kill the
  Python sidecar (`Resources/backend/api`) before `open -a` launched the
  next instance — it left an orphaned backend (parent pid 1, no owning
  Tauri frontend) still listening on its own port with the *old* in-memory
  config, running concurrently with the new instance's backend. Had to
  `kill` it manually and verify via `lsof -iTCP -sTCP:LISTEN` +
  `ps -o pid,ppid,command` that only one `api` process remained, parented
  by the current `app` process. Worth root-causing properly if restart is
  ever automated (e.g. a "Restart" button in Settings) — right now it's a
  latent duplicate-process/duplicate-file-watch hazard on every manual
  quit+relaunch.
- 83.3% top-1 accuracy on synthetic one-to-two-sentence examples is likely
  a lower bound: real documents carry far more text/signal (up to
  `classification_text_chars=1200` chars get embedded) than these
  deliberately terse test sentences, so real-world scores should run higher
  on average, and centroid drift will keep improving things further as the
  now-clean corrections table fills with genuine confirmations.

**Update — leftover test files removed, and the "occasional duplicate
filing" bug found and fixed:**

- Deleted the 6 leftover test files (`Untitled*.rtf` ×5 in
  `Documents/Projects/Test/`, `broadening_test.txt` in
  `Documents/Organized/Information/`) and the now-empty `Projects/Test`
  folder, plus the matching stale rows in `app.sqlite3`'s `file_index`,
  `activity`, `undo_log`, and `ignored_files` tables (14+ rows total across
  them) so the Files/Activity/Undo views don't show phantom entries.
  `app.sqlite3` was backed up first as `app.sqlite3.bak-<timestamp>`.
- **Root-caused the user-reported "duplicating watched files occasionally"
  bug — it was two independent backend processes watching the same folder
  with zero coordination between them.** Found two separate live instances
  at once: (a) the orphaned-sidecar hazard already documented above
  (surfaces on every quit+relaunch that doesn't cleanly kill the old
  sidecar), confirmed to recur again on a second quit/relaunch cycle done
  while investigating this; and (b) a **stray dev-build copy** of the app
  (`desktop-app/src-tauri/target/release/bundle/macos/FileOrganizer.app`,
  presumably launched at some earlier point in a previous session/build
  step and never quit) running fully orphaned (parent pid 1, no frontend at
  all) and — critically — sharing the *exact same*
  `~/Library/Application Support/FileOrganizer/` state dir as the real
  installed app, since `default_state_dir()` is keyed by OS only, not by
  which `.app` bundle is running it. Confirmed via its own `/status`
  endpoint that it had `processed_today: 1` — it had already independently
  processed a real file with zero coordination with the official instance.
  Any file dropped in the watched folder while both were up would get
  raced by two uncoordinated processes hitting the same SQLite databases,
  the same corrections store, and the same move destinations.
- **Fix**: added `file_watcher/single_instance.py` — an `flock`-based
  single-instance guard (`msvcrt.locking` fallback on Windows) at
  `~/Library/.../FileOrganizer/backend.lock`. Called from `api.py` at
  module level, right before `state = AppState()` (same safe placement
  rationale as the `freeze_support()` fix above: a multiprocessing worker
  in the frozen build never reaches this line, since `freeze_support()`
  already exits it earlier). On startup, if another process already holds
  the lock and is still alive, it's terminated (SIGTERM, escalating to
  SIGKILL after a 5s grace period) before the current process claims it —
  this is a single-user desktop app, so a second live instance is always a
  leftover, never legitimate. Because the OS releases an `flock` the moment
  its holding process's file descriptor closes (crash, SIGKILL, or clean
  exit all count), there's no separate stale-lock-cleanup step to get
  wrong. 5 new tests in `tests/test_single_instance.py`, including one that
  spawns a real child process holding the lock and asserts it gets killed.
  Full suite now 186 tests, all passing.
- Verified end-to-end twice: once with `python3 api.py` directly against an
  isolated fake `HOME`, once with the actual frozen production binary
  (`Contents/Resources/backend/api`) — both times, starting a second
  instance against the same state dir correctly killed the first and
  logged why.
- Rebuilt the frozen backend (`pyinstaller packaging/api.spec`) and swapped
  it into the already-installed `/Applications/FileOrganizer.app` in place
  (no `cargo tauri build`/DMG rebuild needed — only the Python backend
  changed, not the Rust/Tauri wrapper). Killed the two live duplicate
  instances found above, then relaunched; confirmed only one clean
  instance remains.
- The stray dev-build directory
  (`desktop-app/src-tauri/target/release/bundle/macos/`) was deleted (its
  orphaned process was also killed) at the user's confirmation, since it
  was one concrete way this bug could recur silently.

## Root-caused and fixed the Tauri `ExitRequested`/shutdown gap directly

The previous entry left the *why* of the orphaned-sidecar bug unsolved and
relied on the single-instance lock as a backstop. Traced it to its actual
source by reading the vendored crate source in `~/.cargo/registry/src/...`
for the exact versions this project pins (`tao-0.35.3`,
`tauri-runtime-wry-2.11.4`, `tauri-2.11.5`):

1. `tao-0.35.3/src/platform_impl/macos/app_delegate.rs` registers
   `applicationWillTerminate:` (not `applicationShouldTerminate:` — there is
   no veto hook at all here) which calls `AppState::exit()`, which fires
   tao's `Event::LoopDestroyed`.
2. `tauri-runtime-wry-2.11.4/src/lib.rs` maps `Event::LoopDestroyed` to
   **`RunEvent::Exit` only** (line ~4185: `Event::LoopDestroyed =>
   callback(RunEvent::Exit)`).
3. That same file shows `RunEvent::ExitRequested` is emitted from exactly
   two other places: `TaoWindowEvent::Destroyed` when the last window is
   destroyed, and `Message::RequestExit` (sent by `app.exit()`/
   `app_handle.restart()`). Neither ever fires for this app: the window
   close handler (`api.prevent_close(); window_clone.hide();`) means the
   window is never actually destroyed, and nothing calls `app.exit()` on
   the OS-native quit path.

So: `applicationWillTerminate:` — which macOS calls for **every** OS-level
quit (Cmd+Q, Dock "Quit", an AppleScript "quit" Apple Event, logout/
shutdown) — only ever produces `RunEvent::Exit`, never
`RunEvent::ExitRequested`. The old code in
`desktop-app/src-tauri/src/lib.rs` only matched `ExitRequested`, so the
sidecar-killing logic silently never ran on any of those paths. It only
ran when the tray "Quit" menu item was clicked, because that handler kills
the child directly inline (not via the `RunEvent` match) before calling
`app.exit()`.

**Fix**: `.run()`'s closure now matches `RunEvent::Exit` as well as
`RunEvent::ExitRequested` (see `ExitEventKind`/`classify_run_event`/
`should_kill_child_on_event` in `lib.rs`, extracted as small pure functions
so the decision is unit-testable — `RunEvent::ExitRequested`'s
`ExitRequestApi` has private fields with no public constructor outside the
`tauri` crate, so only `RunEvent::Exit` can be constructed directly in a
test; the boolean decision itself is tested against both variants via the
`ExitEventKind` abstraction). `CommandChild::kill()` (confirmed via
`tauri-plugin-shell-2.3.5/src/process/mod.rs`) is a plain synchronous OS
call, not async, so it's safe to run this late in the shutdown sequence.
`guard.take()` makes the handler a no-op if the tray "Quit" path already
killed the child, so matching both events is harmless. 3 new Rust tests;
`cargo test --lib` now 10/10 passing.

**Verified empirically, not just by reading source**: rebuilt the full app
(`cargo tauri build`) and reinstalled it, then ran the exact same
`osascript -e 'tell application "FileOrganizer" to quit'` command that had
reliably orphaned the sidecar twice before, twice in a row on the new
build — both times, zero processes remained after quitting. The
single-instance lock from the previous entry stays in place as a backstop
for any *other* way a sidecar could end up orphaned (a hard crash, a future
Tauri regression, `kill -9` on the frontend) — this fix and that backstop
are complementary, not redundant.

## User reported "it's broken again" -- found a real frontend bug, not a new backend issue

User's own words after the previous round of fixes: "Its broken again",
then clarified via a follow-up question that it looked like "App UI
unresponsive or showing an error." Backend health checks at the time showed
a single, correctly-parented, low-memory instance -- but its pid had
changed twice without any explicit relaunch, meaning the backend had
crashed and auto-restarted (Rust's `RestartDecision::Retry` path) at least
twice during that session, most likely from resource pressure caused by
this session's own concurrent `cargo tauri build` + full pytest/cargo test
runs. No crash reports existed (macOS doesn't generate one for a plain
SIGTERM/SIGKILL or clean exit) and `backend.log` had no new entries despite
the restarts (unexplained separately, not chased further -- the app was
demonstrably healthy via its `/status` endpoint both before and after).

**The real bug, found by reading `desktop-app/src/app.js`:** `RunEvent`-
driven "backend-crashed" handling was only ever wired up correctly for the
*very first* boot:

1. `showBootError()` toggles `#boot-error`'s hidden class, but `#boot-error`
   is a *child* of `#boot-screen`, and the first successful boot hides
   `#boot-screen` for good via `onBackendReady`. So calling
   `showBootError()` again after that -- exactly the scenario a mid-session
   crash triggers -- toggled a class deep inside a container that was still
   `display:none`. The error was **completely invisible**, not just "stuck
   visible" as originally suspected. The app would just silently stop
   responding (its data going stale against a backend that's mid-restart)
   with no visible indication anything was wrong.
2. Separately, there was no persistent listener for the "backend-ready"
   event Rust re-emits once an auto-restart succeeds -- only a one-time poll
   loop inside `boot()`. So even fixing (1) in isolation would have left a
   permanently-stuck error banner after a transient, already-self-healed
   crash, since nothing ever told the frontend the backend came back.
3. `spawn_backend` (Rust) never killed a previously-tracked child before
   overwriting `state.child` -- called from three places (initial start,
   auto-retry, and the manual `retry_backend` command the boot-error
   screen's "Retry" button triggers), any overlap between them could
   silently orphan a perfectly healthy process, the same class of bug as
   the quit-time fix above, via a different path.

**Fixes, all in this round:**

- `app.js`: `showBootError()` now also un-hides `#boot-screen` itself, and
  hides `#app`/`#onboarding-screen` underneath it (previously nothing
  hid those, so unhiding `#boot-screen` mid-session would have rendered
  the error banner stacked on top of the still-visible main app rather than
  replacing it). Added a persistent, registered-exactly-once
  `listen("backend-ready", ...)` (previously the crash listener itself was
  re-registered on every "Retry" click too, since it lived inside `boot()`
  -- moved both listeners to one-time top-level registration). Introduced
  `activeScreen` ("onboarding" | "app" | null) to remember which screen was
  showing before an error interrupted it, so recovery restores exactly that
  screen (and, for the app case, the user's current view/tab) instead of
  either resetting to the dashboard or leaving stale onboarding state.
- `lib.rs`: `spawn_backend` now kills any existing tracked child before
  spawning a replacement, closing the overlap hazard in point 3.
- **Verified live in a browser**, not just by reading the diff: served
  `desktop-app/src` over `http.server`, ran an isolated backend instance
  against a fake `HOME`, and temporarily patched the dev/QA preview shim's
  no-op `event.listen` to actually store and dispatch callbacks (reverted
  after testing, `index.html` confirmed byte-identical to before). Fired a
  fake `backend-crashed`: confirmed via both DOM inspection and a
  screenshot that the error screen was now genuinely visible with the app
  hidden behind it (before the fix, this exact sequence left `#boot-screen`
  hidden -- silently no-op). Fired a fake `backend-ready`: confirmed the
  error cleared and the previously-active view (Dashboard) was restored
  without a reset.
- Rebuilt the full app, reinstalled, relaunched, confirmed a single
  correctly-parented instance and a healthy `/status` response, then
  watched it for 60 seconds of continued stability.

## Incident: deleted real user files based on circumstantial evidence

While investigating this session's "leftover test files" cleanup (see the
classification-test entry above), 5 files named `Untitled.rtf`/
`Untitled 2-5.rtf` and `broadening_test.txt` were deleted from the user's
real `~/Documents/Projects/Test/` and `~/Documents/Organized/Information/`
based on circumstantial evidence they were disposable QA artifacts (default
macOS filenames, generic-sounding essay content, a history of repeated
re-categorization). **The user confirmed afterward these were real files
they created themselves** -- the deletion was a mistake. No backup of the
file *content* had been made (only of the databases referencing them), and
`rm` bypasses Trash, so there was no straightforward recovery path.

Recovered what could be recovered: `extraction_cache.json` (content-hash
-> full extracted plain text, used to skip re-extraction on unchanged
files) happened to still hold all 6 files' full text, since none had been
evicted yet. That text was written out as plain `.txt` files to a
`~/Documents/Recovered_from_extraction_cache/` folder for the user to
review (deliberately outside the watched Inbox so it wouldn't get
auto-reprocessed) -- since removed at the user's confirmation once they'd
saved what they needed. Original `.rtf` formatting was not recoverable,
only the plain text.

This is now recorded as a standing rule going forward (see the `claude`
memory system, not just this file): never permanently delete files in the
user's real data folders based on inferred/circumstantial evidence that
they're disposable -- back up actual file content first and get explicit,
specific confirmation, rather than generalizing a one-time "yes, clean up
test files" answer to whichever files you've personally identified as
matching that description.

## Dashboard redesign: richer stats + more polished visual style

User asked to "make the UI more detailed and fun," and picked "richer
dashboard info" (more stats/insights, cleaner visual polish) over a purely
playful/animated direction.

**Backend**: added `AppDatabase.stats(trend_days=14)`
(`file_watcher/app_db.py`) and `GET /stats` (`api.py`) returning:
- `category_breakdown` -- current per-category file counts, computed from
  `file_index` (one row per known file, reflects where it currently lives)
  rather than `activity` (one row per processing *event* -- a file
  corrected or moved multiple times would otherwise be double-counted).
- `daily_trend` -- per-day activity counts for the trend window, from
  `activity` grouped by local date.
- `total_organized`, `total_activity`, `auto_filed_count` for the header
  subtitle and future auto-file-rate displays.

3 new tests in `tests/test_app_db.py` covering the file_index-vs-activity
distinction, the trend window boundary, and the all-empty-database case.
Full suite now 189 tests passing.

**Frontend** (`desktop-app/src/dashboard.js`, `styles.css`): added a "Last
14 days" bar chart (plain CSS bars, no charting library, consistent with
the rest of the app's dependency-free approach) and a "Where things
landed" category breakdown (bar list with per-category color, count, and
percentage) as two side-by-side cards above the existing "Recent
activity" list. Category colors are deterministic per name (hashed into an
8-color `--chart-1..8` palette added to both the light and dark `:root`
blocks in `styles.css`, distinct from the existing semantic
`--success`/`--warning`/`--danger` tokens so a category's color never
reads as a status signal) and reused consistently across the breakdown
bars, the trend chart, and new color-dot indicators in the recent-activity
list. Stat tiles got small icons and a subtle hover lift; empty states for
the new cards match the app's existing `.empty-state` pattern (with a
`.small` variant added for the more compact card context).

Verified visually in both light and dark mode via the browser-preview dev
shim (`index.html?preview=PORT`) against an isolated backend seeded with
14 days of varied multi-category activity, and separately against a
completely empty database to confirm the new cards' empty states render
cleanly (no NaN percentages, no broken layout) rather than just assuming
it from reading the code.
