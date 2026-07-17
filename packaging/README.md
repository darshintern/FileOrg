# Packaging the desktop app

The desktop app (`desktop-app/`, a Tauri shell) wraps the Python pipeline
(`api.py` + `file_watcher/`) as a bundled backend so end users never need
Python installed.

## Dev workflow

```bash
cd desktop-app
cargo tauri dev
```

This runs against `desktop-app/src-tauri/binaries/api-<target-triple>`, a
small script that execs `python api.py` from the repo's `.venv` directly —
no freezing needed, fast iteration.

## Production build

```bash
./packaging/build_backend.sh   # freezes the backend, wires it into the Tauri bundle
cd desktop-app
cargo tauri build
```

`build_backend.sh`:
1. Runs PyInstaller (`packaging/api.spec`) in **onedir** mode, not onefile.
   Onefile self-extracts its ~200MB archive to a temp directory on *every*
   launch — that took ~85s before the embedding model even started
   loading. Onedir unpacks once at build time, so launches only pay the
   real model-load cost (roughly 10-40s depending on machine, well inside
   the "working within 2 minutes of first launch" target).
2. Copies the frozen `packaging/dist/api/` folder into
   `desktop-app/src-tauri/resources/backend/`.
3. Generates a production sidecar script at
   `desktop-app/src-tauri/binaries/api-<target-triple>` that simply execs
   the real binary via a path relative to itself
   (`Contents/MacOS/ -> ../Resources/backend/api`). This is what lets a
   folder-based build satisfy Tauri's sidecar mechanism, which otherwise
   only supports a single file: Tauri only ever sees "run the sidecar
   named `api`"; what that sidecar internally execs is transparent to it,
   and the relative path is stable regardless of where the user installs
   the app, since both files live inside the same `.app` bundle.
4. Backs up the dev sidecar script first (`.api-dev-backup-<triple>`).
   Run `./packaging/restore_dev_backend.sh` afterward to go back to
   `cargo tauri dev` against live source.

This produces `FileOrganizer.app` and `FileOrganizer_x.x.x_<arch>.dmg` under
`desktop-app/src-tauri/target/release/bundle/`.

## Windows

`tauri.conf.json`'s `bundle.targets` is currently `["app", "dmg"]`
(macOS-only, since that's the only OS available in this dev environment —
Tauri's Windows installer targets (`nsis`/`msi`) need to be built on a
Windows machine or CI runner). To produce a Windows build:

1. Set `bundle.targets` to include `"nsis"` and/or `"msi"`.
2. Rebuild the frozen backend *on Windows* (PyInstaller freezes for the
   host platform only) — `packaging/api.spec` and `build_backend.sh` work
   as-is on Windows via Git Bash/WSL, just re-run them there.
3. `cargo tauri build` on that Windows machine.

## Gotcha already hit and fixed: `multiprocessing.freeze_support()`

`api.py`'s `if __name__ == "__main__":` block calls
`multiprocessing.freeze_support()` before `main()`. Without it, every
`ProcessPoolExecutor` worker the extraction service spawns re-executes the
*entire frozen app* from scratch (new FastAPI server, new port, the works)
instead of running as a lightweight worker — caught by actually running the
frozen build end-to-end, not just unit tests, since this only manifests
once `ProcessPoolExecutor` tries to spawn inside a frozen executable.
