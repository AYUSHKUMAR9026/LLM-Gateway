import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.export_openapi import main, rendered_schema


def test_committed_schema_and_dashboard_contracts() -> None:
    from scripts.export_openapi import SCHEMA

    generated = rendered_schema()
    assert SCHEMA.read_text(encoding="utf-8") == generated
    schema = json.loads(generated)
    for endpoint in ("overview", "savings", "timeseries", "distribution", "requests", "audit"):
        operation = schema["paths"][f"/admin/{endpoint}"]["get"]
        assert operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert operation["responses"]["401"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorEnvelope"
        }
    browser = schema["paths"]["/admin/requests"]["get"]
    parameters = {p["name"] for p in browser["parameters"]}
    assert "cursor" in parameters and "offset" not in parameters
    for name in ("RequestView", "RequestDetail"):
        fields = schema["components"]["schemas"][name]["properties"]
        assert "request_body" not in fields and "response_body" not in fields


def test_schema_cli_checks_drift_and_creates_file(tmp_path: Path) -> None:
    output = tmp_path / "generated.json"
    with patch("scripts.export_openapi.SCHEMA", output):
        with patch("sys.argv", ["export", "--check"]), pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 1
        with patch("sys.argv", ["export"]):
            main()
        with patch("sys.argv", ["export", "--check"]):
            main()
        output.write_text("{}", encoding="utf-8")
        with patch("sys.argv", ["export", "--check"]), pytest.raises(SystemExit):
            main()
