#!/usr/bin/env python
"""从仓库根目录直接运行分析器（免安装、免设 PYTHONPATH）。

    python perf.py analyze captures/xxx.jsonl -o out
    python perf.py demo -o out
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "analyzer"))

from gameperf.cli import main  # noqa: E402

raise SystemExit(main())
