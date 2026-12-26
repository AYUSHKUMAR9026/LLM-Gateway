# Third-party licenses

Regenerate from the repository root with
`uv run --directory backend --frozen python -m scripts.third_party_licenses`.
Both lockfiles include transitive, development, optional and platform-specific packages.
Python declarations come from matching installed metadata or PyPI version metadata.
Node declarations come from the npm lockfile. Review flagged entries and license files
before redistribution. Container OS packages are tracked separately in the release SBOM.

The optional embedding model is Apache-2.0.
[sentence-transformers/all-MiniLM-L6-v2 model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)

## Python

| Package | Locked version | Declared license | Review |
| --- | --- | --- | --- |
| `alembic` | `1.20.1` | MIT |  |
| `annotated-doc` | `0.0.7` | MIT |  |
| `annotated-types` | `0.8.0` | MIT |  |
| `anyio` | `4.16.0` | MIT |  |
| `argon2-cffi` | `25.1.0` | MIT |  |
| `argon2-cffi-bindings` | `26.2.0` | MIT |  |
| `async-timeout` | `5.0.1` | Apache 2 |  |
| `asyncpg` | `0.32.0` | Apache-2.0 |  |
| `attrs` | `26.1.0` | MIT |  |
| `certifi` | `2026.11.20` | MPL-2.0 | Copyleft or license choice |
| `cffi` | `2.1.1` | MIT-0 |  |
| `click` | `8.5.1` | BSD-3-Clause |  |
| `cloudpickle` | `3.1.3` | BSD-3-Clause |  |
| `colorama` | `0.4.6` | BSD License |  |
| `coverage` | `7.18.0` | Apache-2.0 |  |
| `cryptography` | `48.0.1` | Apache-2.0 OR BSD-3-Clause |  |
| `distro` | `1.9.0` | Apache Software License |  |
| `fastapi` | `0.165.2` | MIT |  |
| `filelock` | `4.3.3` | MIT |  |
| `fsspec` | `2026.9.0` | BSD-3-Clause |  |
| `greenlet` | `3.5.6` | MIT AND PSF-2.0 |  |
| `h11` | `0.16.0` | MIT |  |
| `hf-xet` | `1.8.2` | Apache-2.0 |  |
| `hiredis` | `3.5.0` | MIT |  |
| `httpcore` | `1.0.9` | BSD-3-Clause |  |
| `httpcore2` | `2.18.1` | BSD-3-Clause |  |
| `httptools` | `0.9.0` | MIT |  |
| `httpx` | `0.29.0` | BSD-3-Clause |  |
| `httpx2` | `2.18.1` | BSD-3-Clause |  |
| `httpx2-jsfetch` | `1.0` | BSD-3-Clause |  |
| `huggingface-hub` | `2.6.0` | Apache-2.0 |  |
| `idna` | `3.21` | BSD-3-Clause |  |
| `iniconfig` | `2.3.1` | MIT |  |
| `jinja2` | `3.1.6` | BSD License |  |
| `jiter` | `0.19.0` | MIT |  |
| `joblib` | `1.6.0` | BSD-3-Clause |  |
| `jsonschema` | `4.26.0` | MIT |  |
| `jsonschema-specifications` | `2025.9.1` | MIT |  |
| `kernels` | `0.19.1` | Apache-2.0 |  |
| `librt` | `0.17.0` | MIT |  |
| `mako` | `1.4.3` | MIT |  |
| `markdown-it-py` | `4.3.0` | MIT License |  |
| `markupsafe` | `3.0.4` | BSD-3-Clause |  |
| `mdurl` | `0.1.2` | MIT License |  |
| `mpmath` | `1.3.0` | BSD |  |
| `mypy` | `1.20.2` | MIT |  |
| `mypy-extensions` | `1.2.0` | MIT |  |
| `narwhals` | `2.31.0` | MIT |  |
| `networkx` | `3.6.1` | BSD-3-Clause |  |
| `networkx` | `3.7` | BSD-3-Clause |  |
| `numpy` | `2.4.6` | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |  |
| `numpy` | `2.5.5` | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |  |
| `openai` | `2.54.0` | Apache-2.0 |  |
| `opentelemetry-api` | `1.46.1` | Apache-2.0 |  |
| `packaging` | `26.4` | Apache-2.0 OR BSD-2-Clause |  |
| `pathspec` | `1.1.1` | Mozilla Public License 2.0 (MPL 2.0) | Copyleft or license choice |
| `pluggy` | `1.7.0` | MIT |  |
| `prometheus-client` | `0.26.0` | Apache-2.0 AND BSD-2-Clause |  |
| `pycparser` | `3.12` | BSD-3-Clause |  |
| `pydantic` | `2.14.4` | MIT |  |
| `pydantic-core` | `2.50.5` | MIT |  |
| `pydantic-settings` | `2.16.4` | MIT |  |
| `pygments` | `2.21.0` | BSD-2-Clause |  |
| `pytest` | `9.2.0` | MIT |  |
| `pytest-asyncio` | `1.5.0` | Apache-2.0 |  |
| `pytest-cov` | `7.1.0` | MIT |  |
| `python-dotenv` | `1.2.4` | BSD-3-Clause |  |
| `pyyaml` | `6.0.4` | MIT |  |
| `redis` | `6.4.0` | MIT |  |
| `referencing` | `0.37.0` | MIT |  |
| `regex` | `2026.12.6` | Apache-2.0 AND CNRI-Python |  |
| `respx` | `0.23.1` | BSD-3-Clause |  |
| `rich` | `15.0.0` | MIT |  |
| `rpds-py` | `2026.9.1` | MIT |  |
| `ruff` | `0.17.6` | MIT |  |
| `safetensors` | `0.8.0` | Apache Software License |  |
| `scikit-learn` | `1.9.1` | BSD-3-Clause |  |
| `scipy` | `1.17.1` | BSD License |  |
| `scipy` | `1.18.1` | BSD License |  |
| `sentence-transformers` | `5.7.0` | Apache-2.0 |  |
| `setuptools` | `84.2.1` | MIT |  |
| `shellingham` | `1.5.4` | ISC License |  |
| `sniffio` | `1.3.1` | MIT OR Apache-2.0 |  |
| `sqlalchemy` | `2.0.59` | MIT |  |
| `starlette` | `1.10.0` | BSD-3-Clause |  |
| `sympy` | `1.14.0` | BSD |  |
| `threadpoolctl` | `3.8.0` | BSD-3-Clause |  |
| `tokenizers` | `0.23.3` | Apache Software License |  |
| `tomlkit` | `0.15.3` | MIT |  |
| `torch` | `2.13.0` | Apache-2.0 AND Apache-2.0 WITH LLVM-exception AND BSD-2-Clause AND BSD-3-Clause AND BSL-1.0 AND MIT |  |
| `torch` | `2.13.0+cpu` | Apache-2.0 AND Apache-2.0 WITH LLVM-exception AND BSD-2-Clause AND BSD-3-Clause AND BSL-1.0 AND MIT (upstream version metadata) |  |
| `tqdm` | `4.70.1` | MPL-2.0 AND MIT | Copyleft or license choice |
| `transformers` | `5.27.0` | Apache 2.0 License |  |
| `truststore` | `0.10.5` | MIT |  |
| `typer` | `0.29.3` | MIT |  |
| `types-pyyaml` | `6.0.12.20261206` | Apache-2.0 |  |
| `typing-extensions` | `4.16.0` | PSF-2.0 |  |
| `typing-inspection` | `0.4.5` | MIT |  |
| `uvicorn` | `0.55.0` | BSD-3-Clause |  |
| `uvloop` | `0.23.0` | MIT License |  |
| `watchfiles` | `1.3.0` | MIT |  |
| `websockets` | `17.4` | BSD-3-Clause |  |

## Node

| Package | Locked version | Declared license | Review |
| --- | --- | --- | --- |
| `@alloc/quick-lru` | `5.3.0` | MIT |  |
| `@axe-core/playwright` | `4.14.1` | MPL-2.0 | Copyleft or license choice |
| `@babel/code-frame` | `7.29.17` | MIT |  |
| `@babel/compat-data` | `7.29.17` | MIT |  |
| `@babel/core` | `7.29.19` | MIT |  |
| `@babel/generator` | `7.29.19` | MIT |  |
| `@babel/helper-compilation-targets` | `7.29.17` | MIT |  |
| `@babel/helper-globals` | `7.29.17` | MIT |  |
| `@babel/helper-module-imports` | `7.29.17` | MIT |  |
| `@babel/helper-module-transforms` | `7.29.17` | MIT |  |
| `@babel/helper-string-parser` | `7.29.17` | MIT |  |
| `@babel/helper-validator-identifier` | `7.29.17` | MIT |  |
| `@babel/helper-validator-option` | `7.29.17` | MIT |  |
| `@babel/helpers` | `7.29.19` | MIT |  |
| `@babel/parser` | `7.29.19` | MIT |  |
| `@babel/runtime` | `7.29.19` | MIT |  |
| `@babel/template` | `7.29.17` | MIT |  |
| `@babel/traverse` | `7.29.18` | MIT |  |
| `@babel/types` | `7.29.18` | MIT |  |
| `@emnapi/core` | `1.11.3` | MIT |  |
| `@emnapi/runtime` | `1.11.3` | MIT |  |
| `@emnapi/wasi-threads` | `1.2.3` | MIT |  |
| `@eslint-community/eslint-utils` | `4.10.1` | MIT |  |
| `@eslint-community/eslint-utils` | `4.9.1` | MIT |  |
| `@eslint-community/regexpp` | `4.12.4` | MIT |  |
| `@eslint/config-array` | `0.21.2` | Apache-2.0 |  |
| `@eslint/config-helpers` | `0.4.2` | Apache-2.0 |  |
| `@eslint/core` | `0.17.0` | Apache-2.0 |  |
| `@eslint/eslintrc` | `3.3.7` | MIT |  |
| `@eslint/js` | `9.39.5` | MIT |  |
| `@eslint/object-schema` | `2.1.7` | Apache-2.0 |  |
| `@eslint/plugin-kit` | `0.4.1` | Apache-2.0 |  |
| `@exodus/bytes` | `1.16.0` | MIT |  |
| `@humanfs/core` | `0.19.2` | Apache-2.0 |  |
| `@humanfs/node` | `0.16.8` | Apache-2.0 |  |
| `@humanfs/types` | `0.15.0` | Apache-2.0 |  |
| `@humanwhocodes/module-importer` | `1.0.1` | Apache-2.0 |  |
| `@humanwhocodes/retry` | `0.4.3` | Apache-2.0 |  |
| `@img/colour` | `1.1.0` | MIT |  |
| `@img/sharp-darwin-arm64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-darwin-x64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-freebsd-wasm32` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-libvips-darwin-arm64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-darwin-x64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linux-arm` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linux-arm64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linux-ppc64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linux-riscv64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linux-s390x` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linux-x64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linuxmusl-arm64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-libvips-linuxmusl-x64` | `1.3.5` | LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-linux-arm` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linux-arm64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linux-ppc64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linux-riscv64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linux-s390x` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linux-x64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linuxmusl-arm64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-linuxmusl-x64` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-wasm32` | `0.35.6` | Apache-2.0 AND LGPL-3.0-or-later AND MIT | Copyleft or license choice |
| `@img/sharp-webcontainers-wasm32` | `0.35.6` | Apache-2.0 |  |
| `@img/sharp-win32-arm64` | `0.35.6` | Apache-2.0 AND LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-win32-ia32` | `0.35.6` | Apache-2.0 AND LGPL-3.0-or-later | Copyleft or license choice |
| `@img/sharp-win32-x64` | `0.35.6` | Apache-2.0 AND LGPL-3.0-or-later | Copyleft or license choice |
| `@isaacs/nonrecursive-glob-match` | `1.1.0` | BlueOak-1.0.0 |  |
| `@jridgewell/gen-mapping` | `0.3.13` | MIT |  |
| `@jridgewell/remapping` | `2.3.5` | MIT |  |
| `@jridgewell/resolve-uri` | `3.1.3` | MIT |  |
| `@jridgewell/sourcemap-codec` | `1.6.0` | MIT |  |
| `@jridgewell/trace-mapping` | `0.3.31` | MIT |  |
| `@napi-rs/wasm-runtime` | `1.2.2` | MIT |  |
| `@next/env` | `16.5.1` | MIT |  |
| `@next/eslint-plugin-next` | `16.5.1` | MIT |  |
| `@next/safe-image-optimization` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-darwin-arm64` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-darwin-x64` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-freebsd-wasm` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-linux-arm64-gnu` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-linux-arm64-musl` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-linux-riscv64-gnu` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-linux-x64-gnu` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-linux-x64-musl` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-webcontainers-wasm` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-win32-arm64-msvc` | `0.0.5` | MIT |  |
| `@next/safe-image-optimization-win32-x64-msvc` | `0.0.5` | MIT |  |
| `@next/swc-darwin-arm64` | `16.5.1` | MIT |  |
| `@next/swc-darwin-x64` | `16.5.1` | MIT |  |
| `@next/swc-linux-arm64-gnu` | `16.5.1` | MIT |  |
| `@next/swc-linux-arm64-musl` | `16.5.1` | MIT |  |
| `@next/swc-linux-x64-gnu` | `16.5.1` | MIT |  |
| `@next/swc-linux-x64-musl` | `16.5.1` | MIT |  |
| `@next/swc-win32-arm64-msvc` | `16.5.1` | MIT |  |
| `@next/swc-win32-x64-msvc` | `16.5.1` | MIT |  |
| `@nodelib/fs.scandir` | `2.1.5` | MIT |  |
| `@nodelib/fs.stat` | `2.0.5` | MIT |  |
| `@nodelib/fs.walk` | `1.2.8` | MIT |  |
| `@nolyfill/is-core-module` | `1.0.39` | MIT |  |
| `@oxc-project/types` | `0.161.0` | MIT |  |
| `@playwright/test` | `1.66.0` | Apache-2.0 |  |
| `@redocly/ajv` | `8.11.2` | MIT |  |
| `@redocly/config` | `0.22.0` | MIT |  |
| `@redocly/openapi-core` | `1.34.25` | MIT |  |
| `@reduxjs/toolkit` | `2.16.0` | MIT |  |
| `@rolldown/binding-android-arm-eabi` | `1.4.0` | MIT |  |
| `@rolldown/binding-android-arm64` | `1.4.0` | MIT |  |
| `@rolldown/binding-darwin-arm64` | `1.4.0` | MIT |  |
| `@rolldown/binding-darwin-x64` | `1.4.0` | MIT |  |
| `@rolldown/binding-freebsd-x64` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-arm-gnueabihf` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-arm64-gnu` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-arm64-musl` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-ppc64-gnu` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-s390x-gnu` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-x64-gnu` | `1.4.0` | MIT |  |
| `@rolldown/binding-linux-x64-musl` | `1.4.0` | MIT |  |
| `@rolldown/binding-openharmony-arm64` | `1.4.0` | MIT |  |
| `@rolldown/binding-wasm32-wasi` | `1.4.0` | MIT |  |
| `@rolldown/binding-win32-arm64-msvc` | `1.4.0` | MIT |  |
| `@rolldown/binding-win32-x64-msvc` | `1.4.0` | MIT |  |
| `@rolldown/pluginutils` | `1.1.2` | MIT |  |
| `@rtsao/scc` | `1.1.0` | MIT |  |
| `@standard-schema/spec` | `1.1.0` | MIT |  |
| `@standard-schema/utils` | `0.3.0` | MIT |  |
| `@swc/helpers` | `0.5.24` | Apache-2.0 |  |
| `@tailwindcss/node` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-android-arm64` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-darwin-arm64` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-darwin-x64` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-freebsd-x64` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-linux-arm-gnueabihf` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-linux-arm64-gnu` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-linux-arm64-musl` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-linux-x64-gnu` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-linux-x64-musl` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-wasm32-wasi` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-win32-arm64-msvc` | `4.3.5` | MIT |  |
| `@tailwindcss/oxide-win32-x64-msvc` | `4.3.5` | MIT |  |
| `@tailwindcss/postcss` | `4.3.5` | MIT |  |
| `@testing-library/dom` | `10.4.2` | MIT |  |
| `@testing-library/react` | `16.3.3` | MIT |  |
| `@testing-library/user-event` | `14.6.15` | MIT |  |
| `@tybys/wasm-util` | `0.10.3` | MIT |  |
| `@types/aria-query` | `5.0.4` | MIT |  |
| `@types/chai` | `5.2.3` | MIT |  |
| `@types/d3-array` | `3.2.2` | MIT |  |
| `@types/d3-color` | `3.1.3` | MIT |  |
| `@types/d3-ease` | `3.0.2` | MIT |  |
| `@types/d3-interpolate` | `3.0.4` | MIT |  |
| `@types/d3-path` | `3.1.1` | MIT |  |
| `@types/d3-scale` | `4.0.9` | MIT |  |
| `@types/d3-shape` | `3.2.0` | MIT |  |
| `@types/d3-time` | `3.0.4` | MIT |  |
| `@types/d3-timer` | `3.0.2` | MIT |  |
| `@types/deep-eql` | `4.0.2` | MIT |  |
| `@types/estree` | `1.0.11` | MIT |  |
| `@types/json-schema` | `7.0.15` | MIT |  |
| `@types/json5` | `0.0.29` | MIT |  |
| `@types/node` | `26.6.12` | MIT |  |
| `@types/react` | `19.3.3` | MIT |  |
| `@types/react-dom` | `19.3.0` | MIT |  |
| `@types/use-sync-external-store` | `0.0.6` | MIT |  |
| `@typescript-eslint/eslint-plugin` | `8.75.0` | MIT |  |
| `@typescript-eslint/parser` | `8.75.0` | MIT |  |
| `@typescript-eslint/project-service` | `8.75.0` | MIT |  |
| `@typescript-eslint/scope-manager` | `8.75.0` | MIT |  |
| `@typescript-eslint/tsconfig-utils` | `8.75.0` | MIT |  |
| `@typescript-eslint/type-utils` | `8.75.0` | MIT |  |
| `@typescript-eslint/types` | `8.75.0` | MIT |  |
| `@typescript-eslint/typescript-estree` | `8.75.0` | MIT |  |
| `@typescript-eslint/utils` | `8.75.0` | MIT |  |
| `@typescript-eslint/visitor-keys` | `8.75.0` | MIT |  |
| `@unrs/resolver-binding-android-arm-eabi` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-android-arm64` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-darwin-arm64` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-darwin-x64` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-freebsd-x64` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-arm-gnueabihf` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-arm-musleabihf` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-arm64-gnu` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-arm64-musl` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-loong64-gnu` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-loong64-musl` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-ppc64-gnu` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-riscv64-gnu` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-riscv64-musl` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-s390x-gnu` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-x64-gnu` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-linux-x64-musl` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-openharmony-arm64` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-win32-arm64-msvc` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-win32-ia32-msvc` | `1.13.0` | MIT |  |
| `@unrs/resolver-binding-win32-x64-msvc` | `1.13.0` | MIT |  |
| `@vitest/mocker` | `5.1.2` | MIT |  |
| `@vitest/spy` | `5.1.2` | MIT |  |
| `acorn` | `8.19.2` | MIT |  |
| `acorn-jsx` | `5.3.2` | MIT |  |
| `agent-base` | `7.1.4` | MIT |  |
| `ajv` | `6.15.0` | MIT |  |
| `ansi-colors` | `4.1.3` | MIT |  |
| `ansi-regex` | `5.0.1` | MIT |  |
| `ansi-styles` | `4.3.0` | MIT |  |
| `ansi-styles` | `5.2.0` | MIT |  |
| `argparse` | `2.0.1` | Python-2.0 |  |
| `aria-query` | `5.3.0` | Apache-2.0 |  |
| `aria-query` | `5.3.2` | Apache-2.0 |  |
| `array-buffer-byte-length` | `1.0.2` | MIT |  |
| `array-includes` | `3.2.1` | MIT |  |
| `array.prototype.findlast` | `1.2.5` | MIT |  |
| `array.prototype.findlastindex` | `1.2.6` | MIT |  |
| `array.prototype.flat` | `1.3.3` | MIT |  |
| `array.prototype.flatmap` | `1.3.3` | MIT |  |
| `array.prototype.tosorted` | `1.1.4` | MIT |  |
| `arraybuffer.prototype.slice` | `1.0.4` | MIT |  |
| `assertion-error` | `2.0.1` | MIT |  |
| `ast-types-flow` | `0.0.8` | MIT |  |
| `async-function` | `1.0.0` | MIT |  |
| `available-typed-arrays` | `1.0.7` | MIT |  |
| `axe-core` | `4.14.1` | MPL-2.0 | Copyleft or license choice |
| `axobject-query` | `4.1.0` | Apache-2.0 |  |
| `balanced-match` | `1.0.2` | MIT |  |
| `balanced-match` | `4.0.4` | MIT |  |
| `baseline-browser-mapping` | `2.11.44` | Apache-2.0 |  |
| `bcp-47` | `3.0.1` | MIT |  |
| `bcp-47-match` | `3.0.0` | MIT |  |
| `brace-expansion` | `1.1.22` | MIT |  |
| `brace-expansion` | `2.1.8` | MIT |  |
| `brace-expansion` | `5.1.4` | MIT |  |
| `braces` | `3.0.3` | MIT |  |
| `browserslist` | `4.29.6` | MIT |  |
| `call-bind` | `1.0.9` | MIT |  |
| `call-bind-apply-helpers` | `1.0.2` | MIT |  |
| `call-bound` | `1.0.4` | MIT |  |
| `callsites` | `3.1.0` | MIT |  |
| `caniuse-lite` | `1.0.30001833` | CC-BY-4.0 |  |
| `chai` | `6.3.0` | MIT |  |
| `chalk` | `4.1.2` | MIT |  |
| `change-case` | `5.4.4` | MIT |  |
| `character-entities` | `2.0.2` | MIT |  |
| `client-only` | `0.0.1` | MIT |  |
| `color-convert` | `2.0.1` | MIT |  |
| `color-name` | `1.1.4` | MIT |  |
| `colorette` | `1.4.0` | MIT |  |
| `concat-map` | `0.0.1` | MIT |  |
| `convert-source-map` | `2.0.0` | MIT |  |
| `cross-spawn` | `7.1.2` | MIT |  |
| `csstype` | `3.2.4` | MIT |  |
| `d3-array` | `3.2.5` | ISC |  |
| `d3-color` | `3.1.1` | ISC |  |
| `d3-ease` | `3.0.2` | BSD-3-Clause |  |
| `d3-format` | `3.1.3` | ISC |  |
| `d3-interpolate` | `3.0.2` | ISC |  |
| `d3-path` | `3.1.1` | ISC |  |
| `d3-scale` | `4.0.3` | ISC |  |
| `d3-shape` | `3.2.1` | ISC |  |
| `d3-time` | `3.1.1` | ISC |  |
| `d3-time-format` | `4.1.1` | ISC |  |
| `d3-timer` | `3.0.2` | ISC |  |
| `damerau-levenshtein` | `1.0.8` | BSD-2-Clause |  |
| `data-urls` | `8.0.0` | MIT |  |
| `data-view-buffer` | `1.0.2` | MIT |  |
| `data-view-byte-length` | `1.0.2` | MIT |  |
| `data-view-byte-offset` | `1.0.1` | MIT |  |
| `debug` | `3.2.7` | MIT |  |
| `debug` | `4.4.3` | MIT |  |
| `decimal.js` | `10.6.0` | MIT |  |
| `decimal.js-light` | `2.5.1` | MIT |  |
| `deep-is` | `0.1.4` | MIT |  |
| `define-data-property` | `1.1.4` | MIT |  |
| `define-properties` | `1.2.1` | MIT |  |
| `dequal` | `2.0.3` | MIT |  |
| `detect-libc` | `2.1.2` | Apache-2.0 |  |
| `doctrine` | `2.1.0` | Apache-2.0 |  |
| `dom-accessibility-api` | `0.5.16` | MIT |  |
| `dunder-proto` | `1.0.1` | MIT |  |
| `electron-to-chromium` | `1.5.506` | ISC |  |
| `emoji-regex` | `9.2.2` | MIT |  |
| `enhanced-resolve` | `5.27.2` | MIT |  |
| `entities` | `9.0.0` | BSD-2-Clause |  |
| `es-abstract` | `1.24.2` | MIT |  |
| `es-abstract-get` | `1.0.0` | MIT |  |
| `es-define-property` | `1.0.1` | MIT |  |
| `es-errors` | `1.3.0` | MIT |  |
| `es-iterator-helpers` | `1.4.0` | MIT |  |
| `es-module-lexer` | `2.3.2` | MIT |  |
| `es-object-atoms` | `1.1.2` | MIT |  |
| `es-set-tostringtag` | `2.1.0` | MIT |  |
| `es-shim-unscopables` | `1.1.0` | MIT |  |
| `es-to-primitive` | `1.3.4` | MIT |  |
| `es-toolkit` | `1.54.0` | MIT |  |
| `escalade` | `3.2.0` | MIT |  |
| `escape-string-regexp` | `4.0.0` | MIT |  |
| `eslint` | `9.39.5` | MIT |  |
| `eslint-config-next` | `16.5.1` | MIT |  |
| `eslint-import-resolver-node` | `0.3.10` | MIT |  |
| `eslint-import-resolver-typescript` | `3.10.1` | ISC |  |
| `eslint-module-utils` | `2.14.0` | MIT |  |
| `eslint-plugin-import` | `2.32.0` | MIT |  |
| `eslint-plugin-jsx-a11y` | `6.10.2` | MIT |  |
| `eslint-plugin-react` | `7.37.5` | MIT |  |
| `eslint-plugin-react-hooks` | `7.1.1` | MIT |  |
| `eslint-scope` | `8.4.0` | BSD-2-Clause |  |
| `eslint-visitor-keys` | `3.4.3` | Apache-2.0 |  |
| `eslint-visitor-keys` | `4.2.1` | Apache-2.0 |  |
| `eslint-visitor-keys` | `5.0.1` | Apache-2.0 |  |
| `espree` | `10.4.0` | BSD-2-Clause |  |
| `esquery` | `1.7.0` | BSD-3-Clause |  |
| `esrecurse` | `4.3.0` | BSD-2-Clause |  |
| `estraverse` | `5.3.0` | BSD-2-Clause |  |
| `estree-walker` | `3.0.3` | MIT |  |
| `esutils` | `2.0.3` | BSD-2-Clause |  |
| `eventemitter3` | `5.0.4` | MIT |  |
| `expect-type` | `1.4.0` | Apache-2.0 |  |
| `fast-deep-equal` | `3.1.3` | MIT |  |
| `fast-glob` | `3.3.1` | MIT |  |
| `fast-json-stable-stringify` | `2.1.0` | MIT |  |
| `fast-levenshtein` | `2.0.6` | MIT |  |
| `fastq` | `1.20.3` | ISC |  |
| `fdir` | `6.5.0` | MIT |  |
| `file-entry-cache` | `8.0.0` | MIT |  |
| `fill-range` | `7.1.1` | MIT |  |
| `find-up` | `5.0.0` | MIT |  |
| `flat-cache` | `4.0.1` | MIT |  |
| `flatted` | `3.6.1` | ISC |  |
| `for-each` | `0.3.5` | MIT |  |
| `fsevents` | `2.3.3` | MIT |  |
| `function-bind` | `1.1.2` | MIT |  |
| `function.prototype.name` | `1.2.0` | MIT |  |
| `functions-have-names` | `1.2.3` | MIT |  |
| `generator-function` | `2.0.1` | MIT |  |
| `gensync` | `1.0.0-beta.2` | MIT |  |
| `get-intrinsic` | `1.3.0` | MIT |  |
| `get-proto` | `1.0.1` | MIT |  |
| `get-symbol-description` | `1.1.0` | MIT |  |
| `get-tsconfig` | `4.14.7` | MIT |  |
| `glob-parent` | `5.1.2` | ISC |  |
| `glob-parent` | `6.0.2` | ISC |  |
| `globals` | `14.0.0` | MIT |  |
| `globals` | `16.4.0` | MIT |  |
| `globalthis` | `1.0.4` | MIT |  |
| `gopd` | `1.2.0` | MIT |  |
| `graceful-fs` | `4.2.12` | BlueOak-1.0.0 |  |
| `has-bigints` | `1.1.0` | MIT |  |
| `has-flag` | `4.0.0` | MIT |  |
| `has-property-descriptors` | `1.0.2` | MIT |  |
| `has-proto` | `1.2.0` | MIT |  |
| `has-symbols` | `1.1.0` | MIT |  |
| `has-tostringtag` | `1.0.2` | MIT |  |
| `hasown` | `2.0.4` | MIT |  |
| `hermes-estree` | `0.25.1` | MIT |  |
| `hermes-parser` | `0.25.1` | MIT |  |
| `html-encoding-sniffer` | `7.0.0` | MIT |  |
| `https-proxy-agent` | `7.0.6` | MIT |  |
| `ignore` | `5.3.2` | MIT |  |
| `ignore` | `7.0.17` | MIT |  |
| `immer` | `11.2.14` | MIT |  |
| `import-fresh` | `3.3.1` | MIT |  |
| `imurmurhash` | `0.1.4` | MIT |  |
| `index-to-position` | `1.2.0` | MIT |  |
| `internal-slot` | `1.1.0` | MIT |  |
| `internmap` | `2.0.3` | ISC |  |
| `is-alphabetical` | `2.0.1` | MIT |  |
| `is-alphanumerical` | `2.0.1` | MIT |  |
| `is-array-buffer` | `3.0.5` | MIT |  |
| `is-async-function` | `2.1.1` | MIT |  |
| `is-bigint` | `1.1.0` | MIT |  |
| `is-boolean-object` | `1.2.2` | MIT |  |
| `is-bun-module` | `2.0.0` | MIT |  |
| `is-callable` | `1.2.7` | MIT |  |
| `is-core-module` | `2.18.0` | MIT |  |
| `is-data-view` | `1.0.2` | MIT |  |
| `is-date-object` | `1.1.0` | MIT |  |
| `is-decimal` | `2.0.1` | MIT |  |
| `is-document.all` | `1.0.0` | MIT |  |
| `is-extglob` | `2.1.1` | MIT |  |
| `is-finalizationregistry` | `1.1.1` | MIT |  |
| `is-generator-function` | `1.1.2` | MIT |  |
| `is-glob` | `4.0.3` | MIT |  |
| `is-map` | `2.0.3` | MIT |  |
| `is-negative-zero` | `2.0.3` | MIT |  |
| `is-number` | `7.0.0` | MIT |  |
| `is-number-object` | `1.1.1` | MIT |  |
| `is-potential-custom-element-name` | `1.0.1` | MIT |  |
| `is-regex` | `1.2.1` | MIT |  |
| `is-set` | `2.0.3` | MIT |  |
| `is-shared-array-buffer` | `1.0.4` | MIT |  |
| `is-string` | `1.1.1` | MIT |  |
| `is-symbol` | `1.1.1` | MIT |  |
| `is-typed-array` | `1.1.15` | MIT |  |
| `is-weakmap` | `2.0.2` | MIT |  |
| `is-weakref` | `1.1.1` | MIT |  |
| `is-weakset` | `2.0.4` | MIT |  |
| `isarray` | `2.0.5` | MIT |  |
| `isexe` | `2.0.0` | ISC |  |
| `iterator.prototype` | `1.1.5` | MIT |  |
| `jiti` | `2.7.0` | MIT |  |
| `js-levenshtein` | `1.1.6` | MIT |  |
| `js-tokens` | `4.0.0` | MIT |  |
| `js-yaml` | `4.3.3` | MIT |  |
| `jsdom` | `31.3.0` | MIT |  |
| `jsesc` | `3.1.0` | MIT |  |
| `json-buffer` | `3.0.1` | MIT |  |
| `json-schema-traverse` | `0.4.1` | MIT |  |
| `json-schema-traverse` | `1.0.0` | MIT |  |
| `json-stable-stringify-without-jsonify` | `1.0.1` | MIT |  |
| `json5` | `1.0.2` | MIT |  |
| `json5` | `2.2.3` | MIT |  |
| `jsx-ast-utils` | `3.3.5` | MIT |  |
| `keyv` | `4.5.4` | MIT |  |
| `language-subtag-registry` | `0.3.23` | CC0-1.0 |  |
| `language-tags` | `1.0.9` | MIT |  |
| `levn` | `0.4.1` | MIT |  |
| `lightningcss` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-android-arm64` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-darwin-arm64` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-darwin-x64` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-freebsd-x64` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-linux-arm-gnueabihf` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-linux-arm64-gnu` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-linux-arm64-musl` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-linux-x64-gnu` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-linux-x64-musl` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-win32-arm64-msvc` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `lightningcss-win32-x64-msvc` | `1.33.0` | MPL-2.0 | Copyleft or license choice |
| `locate-path` | `6.0.0` | MIT |  |
| `lodash.merge` | `4.6.2` | MIT |  |
| `loose-envify` | `1.4.0` | MIT |  |
| `lru-cache` | `11.6.0` | BlueOak-1.0.0 |  |
| `lru-cache` | `5.1.1` | ISC |  |
| `lucide-react` | `1.91.0` | ISC |  |
| `lz-string` | `1.5.0` | MIT |  |
| `magic-string` | `1.4.5` | MIT |  |
| `math-intrinsics` | `1.1.0` | MIT |  |
| `merge2` | `1.4.1` | MIT |  |
| `micromatch` | `4.0.8` | MIT |  |
| `minimatch` | `11.0.13` | BlueOak-1.0.0 |  |
| `minimatch` | `3.1.5` | ISC |  |
| `minimatch` | `5.1.9` | ISC |  |
| `minimist` | `1.2.8` | MIT |  |
| `ms` | `2.1.3` | MIT |  |
| `nanoid` | `3.3.20` | MIT |  |
| `napi-postinstall` | `0.3.8` | MIT |  |
| `napi-windows-process-start-time` | `0.1.0` | MIT |  |
| `natural-compare` | `1.4.0` | MIT |  |
| `next` | `16.5.1` | MIT |  |
| `node-exports-info` | `1.6.2` | MIT |  |
| `node-releases` | `2.0.69` | MIT |  |
| `object-assign` | `4.1.1` | MIT |  |
| `object-inspect` | `1.14.0` | MIT |  |
| `object-keys` | `1.1.1` | MIT |  |
| `object.assign` | `4.1.7` | MIT |  |
| `object.entries` | `1.1.9` | MIT |  |
| `object.fromentries` | `2.0.8` | MIT |  |
| `object.groupby` | `1.0.3` | MIT |  |
| `object.values` | `1.2.1` | MIT |  |
| `obug` | `3.0.0` | MIT |  |
| `openapi-fetch` | `0.17.0` | MIT |  |
| `openapi-typescript` | `7.13.0` | MIT |  |
| `openapi-typescript-helpers` | `0.1.0` | MIT |  |
| `optionator` | `0.9.4` | MIT |  |
| `own-keys` | `1.0.2` | MIT |  |
| `p-limit` | `3.1.0` | MIT |  |
| `p-locate` | `5.0.0` | MIT |  |
| `parent-module` | `1.0.1` | MIT |  |
| `parse-json` | `8.3.0` | MIT |  |
| `parse5` | `8.1.1` | MIT |  |
| `parse5-parser-stream` | `8.1.1` | MIT |  |
| `path-exists` | `4.0.0` | MIT |  |
| `path-key` | `3.1.1` | MIT |  |
| `path-parse` | `1.0.7` | MIT |  |
| `picocolors` | `1.1.1` | ISC |  |
| `picomatch` | `2.3.2` | MIT |  |
| `picomatch` | `4.0.7` | MIT |  |
| `playwright` | `1.66.0` | Apache-2.0 |  |
| `playwright-core` | `1.66.0` | Apache-2.0 |  |
| `pluralize` | `8.0.0` | MIT |  |
| `possible-typed-array-names` | `1.1.0` | MIT |  |
| `postcss` | `8.5.23` | MIT |  |
| `postcss` | `8.5.35` | MIT |  |
| `prelude-ls` | `1.2.1` | MIT |  |
| `pretty-format` | `27.5.1` | MIT |  |
| `prop-types` | `15.8.1` | MIT |  |
| `punycode` | `2.3.1` | MIT |  |
| `queue-microtask` | `1.2.3` | MIT |  |
| `react` | `19.3.1` | MIT |  |
| `react-dom` | `19.3.1` | MIT |  |
| `react-is` | `16.13.1` | MIT |  |
| `react-is` | `17.0.2` | MIT |  |
| `react-is` | `19.3.1` | MIT |  |
| `react-redux` | `9.3.1` | MIT |  |
| `recharts` | `3.11.3` | MIT |  |
| `redux` | `5.0.1` | MIT |  |
| `redux-thunk` | `3.1.0` | MIT |  |
| `reflect.getprototypeof` | `1.0.10` | MIT |  |
| `regexp.prototype.flags` | `1.5.4` | MIT |  |
| `require-from-string` | `2.0.2` | MIT |  |
| `reselect` | `5.2.0` | MIT |  |
| `resolve` | `2.0.0-next.7` | MIT |  |
| `resolve-from` | `4.0.0` | MIT |  |
| `resolve-pkg-maps` | `1.0.0` | MIT |  |
| `reusify` | `1.1.0` | MIT |  |
| `rolldown` | `1.4.0` | MIT |  |
| `run-parallel` | `1.2.0` | MIT |  |
| `safe-array-concat` | `1.1.4` | MIT |  |
| `safe-push-apply` | `1.0.0` | MIT |  |
| `safe-regex-test` | `1.1.0` | MIT |  |
| `saxes` | `6.0.0` | ISC |  |
| `scheduler` | `0.28.0` | MIT |  |
| `semver` | `6.3.2` | ISC |  |
| `semver` | `7.8.6` | ISC |  |
| `server-only` | `0.0.1` | MIT |  |
| `set-function-length` | `1.2.2` | MIT |  |
| `set-function-name` | `2.0.2` | MIT |  |
| `set-proto` | `1.0.0` | MIT |  |
| `sharp` | `0.35.6` | Apache-2.0 |  |
| `shebang-command` | `2.0.0` | MIT |  |
| `shebang-regex` | `3.0.0` | MIT |  |
| `side-channel` | `1.1.1` | MIT |  |
| `side-channel-list` | `1.0.1` | MIT |  |
| `side-channel-map` | `1.0.1` | MIT |  |
| `side-channel-weakmap` | `1.0.2` | MIT |  |
| `source-map-js` | `1.3.0` | BSD-3-Clause |  |
| `stable-hash` | `0.0.5` | MIT |  |
| `std-env` | `4.3.0` | MIT |  |
| `stop-iteration-iterator` | `1.1.0` | MIT |  |
| `string.prototype.includes` | `2.0.1` | MIT |  |
| `string.prototype.matchall` | `4.1.0` | MIT |  |
| `string.prototype.repeat` | `1.0.0` | MIT |  |
| `string.prototype.trim` | `1.2.11` | MIT |  |
| `string.prototype.trimend` | `1.0.10` | MIT |  |
| `string.prototype.trimstart` | `1.0.8` | MIT |  |
| `strip-bom` | `3.0.0` | MIT |  |
| `strip-json-comments` | `3.1.1` | MIT |  |
| `styled-jsx` | `5.1.6` | MIT |  |
| `supports-color` | `10.2.2` | MIT |  |
| `supports-color` | `7.2.0` | MIT |  |
| `supports-preserve-symlinks-flag` | `1.0.0` | MIT |  |
| `tailwindcss` | `4.3.5` | MIT |  |
| `tapable` | `2.3.6` | MIT |  |
| `tiny-invariant` | `1.3.3` | MIT |  |
| `tinybench` | `6.2.5` | MIT |  |
| `tinyexec` | `1.5.1` | MIT |  |
| `tinyglobby` | `0.2.17` | MIT |  |
| `tldts` | `7.6.8` | MIT |  |
| `tldts-core` | `7.6.8` | MIT |  |
| `to-regex-range` | `5.0.1` | MIT |  |
| `tough-cookie` | `6.1.1` | BSD-3-Clause |  |
| `tr46` | `7.0.0` | MIT |  |
| `ts-api-utils` | `2.5.0` | MIT |  |
| `tsconfig-paths` | `3.15.0` | MIT |  |
| `tslib` | `2.8.1` | 0BSD |  |
| `tslib` | `2.9.1` | 0BSD |  |
| `type-check` | `0.4.0` | MIT |  |
| `type-fest` | `4.41.0` | (MIT OR CC0-1.0) |  |
| `typed-array-buffer` | `1.0.3` | MIT |  |
| `typed-array-byte-length` | `1.0.3` | MIT |  |
| `typed-array-byte-offset` | `1.0.5` | MIT |  |
| `typed-array-length` | `1.0.8` | MIT |  |
| `typescript` | `5.9.3` | Apache-2.0 |  |
| `typescript-eslint` | `8.75.0` | MIT |  |
| `unbox-primitive` | `1.1.0` | MIT |  |
| `undici` | `8.14.1` | MIT |  |
| `undici-types` | `8.9.0` | MIT |  |
| `unrs-resolver` | `1.13.0` | MIT |  |
| `update-browserslist-db` | `1.4.0` | MIT |  |
| `uri-js` | `4.4.1` | BSD-2-Clause |  |
| `uri-js-replace` | `1.0.3` | MIT |  |
| `use-sync-external-store` | `1.7.0` | MIT |  |
| `victory-vendor` | `38.2.0` | MIT AND ISC AND BSD-3-Clause |  |
| `vite` | `8.4.3` | MIT |  |
| `vitest` | `5.1.2` | MIT |  |
| `w3c-xmlserializer` | `6.0.0` | MIT |  |
| `webidl-conversions` | `8.0.1` | BSD-2-Clause |  |
| `whatwg-mimetype` | `5.0.0` | MIT |  |
| `whatwg-url` | `17.3.2` | MIT |  |
| `which` | `2.0.2` | ISC |  |
| `which-boxed-primitive` | `1.1.1` | MIT |  |
| `which-builtin-type` | `1.2.1` | MIT |  |
| `which-collection` | `1.0.2` | MIT |  |
| `which-typed-array` | `1.1.24` | MIT |  |
| `why-is-node-running` | `3.2.1` | MIT |  |
| `word-wrap` | `1.2.5` | MIT |  |
| `xml-name-validator` | `5.0.0` | Apache-2.0 |  |
| `xmlchars` | `2.2.0` | MIT |  |
| `yallist` | `3.1.1` | ISC |  |
| `yaml` | `2.9.1` | ISC |  |
| `yaml-ast-parser` | `0.0.43` | Apache-2.0 |  |
| `yargs-parser` | `21.1.1` | ISC |  |
| `yocto-queue` | `0.1.0` | MIT |  |
| `zod` | `4.6.7` | MIT |  |
| `zod-validation-error` | `4.0.2` | MIT |  |
