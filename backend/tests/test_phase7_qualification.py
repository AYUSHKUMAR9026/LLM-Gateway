import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.qualify_phase7_scheduling import main
from scripts.report_phase7 import validate_mixed


def test_qualification_resolves_paths_before_changing_subprocess_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["qualify", "--phase61", "p61", "--phase51", "p51", "--output", "reports"],
    )
    with patch("scripts.qualify_phase7_scheduling.subprocess.run") as run:
        main()
    assert run.call_count == 7
    for call in run.call_args_list:
        command = call.args[0]
        output = Path(command[command.index("--output") + 1])
        assert output.is_absolute() and output.parent == tmp_path / "reports"
        assert output.parent.is_dir()
        assert command[command.index("--baseline") + 1] == str(tmp_path / "p51")
        assert Path(call.kwargs["cwd"]).is_absolute()
        assert call.kwargs["check"] is True


def test_report_refuses_partial_duplicate_or_truncated_mixed_evidence() -> None:
    runs: list[dict[str, Any]] = [
        {"delay_ms": delay, "concurrency": concurrency, "mode": mode, "samples": [None] * 80}
        for delay in (500, 1500)
        for concurrency in (5, 20)
        for mode in ("off", "exact", "semantic", "semantic_shadow")
    ]
    validate_mixed(runs)
    with pytest.raises(ValueError, match="16 distinct"):
        validate_mixed(runs[:14])
    with pytest.raises(ValueError, match="16 distinct"):
        validate_mixed(runs[:-1] + [runs[0]])
    runs[-1]["samples"].pop()
    with pytest.raises(ValueError, match="80 samples"):
        validate_mixed(runs)
