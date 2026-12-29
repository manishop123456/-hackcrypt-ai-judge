"""Committee-only evaluation material: AI prompts, scoring notes and calibration samples.

It is read from private/evaluation.json, which is never committed. The public
evaluation.sample.json has the same shape with neutral text. It is for tests only.
"""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT / "private" / "evaluation.json"


def load():
    path = PRIVATE
    if os.getenv("JUDGE_SAMPLE_EVALUATION") == "1":
        path = ROOT / "evaluation.sample.json"
    elif not path.is_file():
        raise RuntimeError(
            "private/evaluation.json is missing. Copy it from the committee's computer."
        )
    return json.loads(path.read_text(encoding="utf8"))


_data = load()
SYSTEM = _data["system"]
PASSES = _data["passes"]
RULES = _data["rules"]
INSTRUCTION = _data["instruction"]
# Neutral numbers. Evaluators never see the intended quality of a sample.
SAMPLES = {int(n): case for n, case in _data["samples"].items()}
CASES = _data["cases"]
# Archived V3 marks by sample number.
RATINGS = {int(n): marks for n, marks in _data["ratings"].items()}
