"""从 gameperf.advice 生成 docs/PLAYBOOK.md。

建议库的唯一事实源是 analyzer/gameperf/advice.py —— 文档由它生成，
避免"改了代码忘改文档"导致给出的建议和规则对不上。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analyzer"))

from gameperf import advice  # noqa: E402

HEADER = """# 调试建议库（Playbook）

> 本文件由 tools/export_playbook.py 从 analyzer/gameperf/advice.py 生成，不要手改。
> 改动请改代码后重新生成：python tools/export_playbook.py

每条建议标注**收益（impact）**与**成本（effort）**，用来决定先做哪条；
报告中每条 Finding 会自动附带其所属规则的整组建议。
"""


def render() -> str:
    cat = advice.catalog()
    seen: set[str] = set()
    out = [HEADER, "## 目录\n"]
    for rule, items in cat.items():
        titles = "、".join(a["title"] for a in items)
        out.append(f"- {rule} — {titles}")
    out.append("")
    for rule, items in cat.items():
        out.append(f"## {rule}\n")
        for a in items:
            if a["key"] in seen:
                continue
            seen.add(a["key"])
            out.append(f"### {a['title']}\n")
            out.append(f"**收益** {a['impact']} · **成本** {a['effort']}\n")
            out.append(f"为什么：{a['why']}\n")
            out.append("做法：\n")
            out.extend(f"- {act}" for act in a["actions"])
            out.append("")
            if a.get("code"):
                out.append("```csharp")
                out.append(a["code"])
                out.append("```")
                out.append("")
    return "\n".join(out) + "\n"


def main() -> int:
    target = ROOT / "docs" / "PLAYBOOK.md"
    text = render()
    target.write_text(text, encoding="utf-8")
    print(f"已生成 {target}（{len(text.splitlines())} 行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
