# Windows updater

The installed Windows launcher is `Start-JARVIS-Local.bat`. Run `Update-JARVIS.bat` to check GitHub Releases and install the latest stable release.

## Release contract

A release must contain:
- `jarvis-windows-bundle.zip`
- `jarvis-windows-bundle.zip.sha256`

The bundle must contain `BUILD_COMMIT`, `BUILD_REF`, the backend source, the built frontend at `frontend/dist/index.html`, and a backend wheel at `release/backend/`.

The updater verifies the SHA-256 checksum, validates archive paths before extraction, checks the release tag against `BUILD_REF`, and refuses incomplete bundles.

## Installation layout

- `current\` is a junction to the active immutable code snapshot under `releases\<commit>`.
- `runtime\venv\` is the persistent Python environment.
- `.env` stays at the installation root.
- Existing Windows autostart is redirected to the stable root launcher, not a version-specific Python path.
- JARVIS user data, database, permissions, and models remain under `%USERPROFILE%\.jarvis` (or the configured `JARVIS_DATA_DIR`).

The updater migrates an existing flat installation into this layout on its first successful update. It keeps prior code snapshots and a pre-update Python environment backup.

## Safety behavior

- Refuses to restart JARVIS while a task is active or approvals are pending.
- Downloads only the latest non-prerelease GitHub Release.
- Verifies the release checksum and bundle layout before stopping JARVIS.
- Backs up the Python environment before installing the release wheel.
- Switches the active code junction only after package installation and `pip check` pass.
- Starts JARVIS and requires `GET /api/health` to return HTTP 200.
- Restores the previous code junction and Python environment if installation or health validation fails.

Use `Update-JARVIS.bat -CheckOnly` to check for an update without installing it. The updater never deletes the user's `.env`, JARVIS database, or model cache.
