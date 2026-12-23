# Contributing

Use Docker Compose with the Linux engine, uv, Python 3.12, and the Node and npm versions pinned in [dashboard/package.json](dashboard/package.json). From the repository root, run `uv sync --directory backend --frozen --python 3.12` and `npm --prefix dashboard ci`.

Run `make lint typecheck` and `make test-docker`. The full backend run needs the Compose test services. Run the dashboard's `lint`, `typecheck`, `test`, `check:api` and `build` scripts with `npm --prefix dashboard run <script>`. Use the [mock demo](docs/demo-guide.md) for manual checks. Keep credentials, private request content and raw local output out of commits and issue reports.

Use an imperative commit subject and keep each commit focused. In a pull request, describe the behavior change, validation commands and any new operational limitation. Report vulnerabilities through the [security policy](SECURITY.md).
