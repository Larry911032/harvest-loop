"""客服評測：python scripts/evaluate_support.py [support_dev|support_exam] [--verbose]

最在意的是「答錯」：把不相干的文章丟給店家，比老實說不知道更糟。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harvestloop.support import CONFIDENT, built_in, search  # noqa: E402


def run(name: str) -> tuple[dict, list[str]]:
    count = {"題數": 0, "答對": 0, "該轉真人也有轉": 0, "會答卻轉真人": 0, "答錯": 0}
    notes = []
    for line in (ROOT / f"data/eval/{name}.jsonl").read_text("utf-8").splitlines():
        case = json.loads(line)
        ranked = search(case["ask"], list(built_in()))
        score, best = ranked[0] if ranked else (0, None)
        got = best.title if best and score >= CONFIDENT else ""
        count["題數"] += 1
        key = "答對" if got and got == case["want"] else "該轉真人也有轉" if not got and not case["want"] else \
            "會答卻轉真人" if not got else "答錯"
        count[key] += 1
        if key in ("會答卻轉真人", "答錯"):
            notes.append(f"{key} {score:.2f}｜{case['ask']} → {best.title if best else '無'}（應為 {case['want'] or '轉真人'}）")
    return count, notes


if __name__ == "__main__":
    names = [a for a in sys.argv[1:] if not a.startswith("-")] or ["support_exam"]
    counted, problems = run(names[0])
    print(f"[{names[0]}] " + "　".join(f"{k} {v}" for k, v in counted.items()))
    if "--verbose" in sys.argv:
        print("\n".join(problems))
