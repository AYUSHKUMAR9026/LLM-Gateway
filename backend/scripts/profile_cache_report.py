"""Render an isolated cache worker cProfile capture."""

import io
import pstats
import sys
from pathlib import Path

output = io.StringIO()
pstats.Stats(sys.argv[1], stream=output).sort_stats("tottime").print_stats(40)
pstats.Stats(sys.argv[1], stream=output).sort_stats("cumulative").print_stats(
    "cache|sqlalchemy", 40
)
Path(sys.argv[2]).write_text(output.getvalue())
print(output.getvalue())
