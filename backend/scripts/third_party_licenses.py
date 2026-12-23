"""Generate a dependency license inventory from both complete lockfiles."""

import json
import re
import tomllib
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
COPYLEFT = re.compile(r"(?:^|[^A-Z])(?:A?GPL|LGPL|MPL|EPL|CDDL|EUPL|CC-BY-SA|OSL)", re.I)
SPDX_LIKE = re.compile(r"^[A-Za-z0-9 .+()\-]+$")


def license_label(expression: str | None, classifiers: list[str]) -> str:
    if expression and len(expression) <= 100 and SPDX_LIKE.fullmatch(expression):
        return expression
    labels = sorted(
        {
            classifier.rsplit(" :: ", 1)[-1]
            for classifier in classifiers
            if classifier.startswith("License ::") and " :: " in classifier[11:]
        }
    )
    return " / ".join(labels) or "Unknown"


def python_license(package: tuple[str, str]) -> str:
    name, version = package
    try:
        installed = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        pass
    else:
        if installed.version == version:
            headers = installed.metadata
            licenses = headers.get_all("License-Expression") or headers.get_all("License") or []
            label = license_label(next(iter(licenses), None), headers.get_all("Classifier") or [])
            if label != "Unknown":
                return label
    try:
        upstream = version.partition("+")[0]
        with urlopen(f"https://pypi.org/pypi/{name}/{upstream}/json", timeout=10) as response:
            info = json.load(response)["info"]
    except (URLError, TimeoutError):
        return "Unknown"
    label = license_label(
        info.get("license_expression") or info.get("license"), info["classifiers"]
    )
    if upstream != version and label != "Unknown":
        return f"{label} (upstream version metadata)"
    return label


def table(packages: list[tuple[str, str, str]]) -> list[str]:
    result = [
        "| Package | Locked version | Declared license | Review |",
        "| --- | --- | --- | --- |",
    ]
    for name, version, license_text in sorted(packages):
        expanded = license_text.lower()
        review = ""
        if (
            license_text.lower() in {"unknown", "unlicense?", "unlicensed"}
            or "see license" in expanded
        ):
            review = "Unknown"
        if COPYLEFT.search(license_text) or any(
            token in expanded for token in ("general public license", "mozilla public license")
        ):
            review = "Copyleft or license choice"
        safe_license = license_text.replace("|", "&#124;").replace("\n", " ")
        result.append(f"| `{name}` | `{version}` | {safe_license} | {review} |")
    return result


def main() -> None:
    lock = tomllib.loads((ROOT / "backend/uv.lock").read_text(encoding="utf-8"))
    python = sorted(
        (item["name"], item["version"]) for item in lock["package"] if item["name"] != "llm-gateway"
    )
    with ThreadPoolExecutor(max_workers=12) as executor:
        python_rows = [
            (name, version, license_text)
            for (name, version), license_text in zip(
                python, executor.map(python_license, python), strict=True
            )
        ]
    lock = json.loads((ROOT / "dashboard/package-lock.json").read_text(encoding="utf-8"))
    node_rows = {
        (path.rsplit("node_modules/", 1)[-1], item["version"], item.get("license") or "Unknown")
        for path, item in lock["packages"].items()
        if path and "version" in item
    }
    lines = [
        "# Third-party licenses",
        "",
        "Regenerate from the repository root with",
        "`uv run --directory backend --frozen python -m scripts.third_party_licenses`.",
        "Both lockfiles include transitive, development, optional and platform-specific packages.",
        "Python declarations come from matching installed metadata or PyPI version metadata.",
        "Node declarations come from the npm lockfile. Review flagged entries and license files",
        "before redistribution. Container OS packages are tracked separately in the release SBOM.",
        "",
        "The optional embedding model is Apache-2.0.",
        "[sentence-transformers/all-MiniLM-L6-v2 model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)",
        "",
        "## Python",
        "",
        *table(python_rows),
        "",
        "## Node",
        "",
        *table(list(node_rows)),
        "",
    ]
    (ROOT / "docs/third-party-licenses.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
