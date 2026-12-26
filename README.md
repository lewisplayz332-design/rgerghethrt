# Lewis Host

Runs Python, JavaScript/TypeScript and shell projects (for example Discord bots).
Each project gets its own dependencies: imports are scanned and installed with pip (uv) or npm.

## Settings

| Variable | Purpose |
| --- | --- |
| `APP_PASSWORD` | Required. Signs you in. |
| `SECRET_KEY` | Signs the session cookie. |
| `DATA_DIR` | Where projects are stored (mount a volume here). |
