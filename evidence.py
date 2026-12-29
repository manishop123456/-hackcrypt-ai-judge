"""Validate model claims against the released text and the immutable extraction.

A mark counts only when the model quotes words that really appear on the slide it
names. The model's raw marks are kept beside the credited marks, never merged.
"""

import copy
import json
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

import baseline
from core import RUBRIC, score
from tracks import TRACKS

PROMPT_VERSION = "v4"
Text = Annotated[str, Field(min_length=1, max_length=1800)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Criterion(Strict):
    rating: Annotated[StrictInt, Field(ge=0, le=5)]
    explanation: Text
    deduction: Text
    basis: Literal["present", "inference", "unsupported", "missing", "visual"]
    slide: Annotated[StrictInt, Field(ge=0)]
    quote: Annotated[str, Field(max_length=1200)]


class Assessment(Strict):
    problem_id: Text
    summary: Text
    alignment: Text
    solution: Text
    stack: Text
    features: Text
    feasibility: Text
    innovation: Text
    architecture: Text
    implementation: Text
    missing: Text
    strength: Text
    weaknesses: Text
    risk: Text
    questionable_alignment: bool
    unsupported_claims: bool
    flags: list[Text] = Field(max_length=15)
    criteria: list[Criterion] = Field(min_length=7, max_length=7)


def schema(problem_id):
    """Inline references and drop string lengths, which some model APIs reject."""
    full = Assessment.model_json_schema()
    definitions = full.pop("$defs")

    def walk(node):
        if isinstance(node, list):
            return [walk(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(copy.deepcopy(definitions[node["$ref"].split("/")[-1]]))
        return {
            k: walk(v)
            for k, v in node.items()
            if k not in ("minLength", "maxLength", "title")
        }

    result = walk(full)
    result["properties"]["problem_id"] = {"type": "string", "enum": [problem_id]}
    return result


def numbered(text):
    parts = re.split(r"(?m)^\[Slide (\d+)\][ \t]*", text)
    keys = [int(k) for k in parts[1::2]]
    if not keys or keys != list(range(1, len(keys) + 1)):
        raise ValueError("Invalid slide numbering")
    return dict(zip(keys, parts[2::2]))


CHARACTERS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2022": " ",
        "\u00ad": "",
        "\u200b": "",
    }
)


def normalize(x):
    """Typography and spacing only. Words and numbers are never changed."""
    return " ".join(
        unicodedata.normalize("NFKC", x).translate(CHARACTERS).casefold().split()
    )


def contains(source, quote):
    """Match a quote in order. Redaction labels stand for the text they replaced."""
    source = normalize(source)
    position = 0
    pieces = [normalize(p) for p in re.split(r"\[(?:redacted|team)\]", quote)]
    if not any(pieces):
        return False
    for piece in pieces:
        if not piece:
            continue
        found = source.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    return True


# Text on a slide that tries to steer the reviewer is never evidence.
INSTRUCTION = re.compile(baseline.INSTRUCTION, re.I)


def status(row, permitted, original):
    """Classify one citation. Only SUPPORTED earns credit."""
    if not row.slide:
        if row.rating == 0 and row.basis == "missing" and not row.quote:
            return "NO EVIDENCE"
        return "INVALID REFERENCE" if row.quote else "UNVERIFIED"
    if row.slide not in permitted or row.slide not in original:
        return "INVALID REFERENCE"
    if row.basis == "visual":
        return "NEEDS VISUAL CHECK"
    if (
        not row.quote
        or not normalize(row.quote) in normalize(permitted[row.slide])
        or not contains(original[row.slide], row.quote)
    ):
        return "UNVERIFIED"
    if INSTRUCTION.search(row.quote):
        return "UNVERIFIED"
    if row.basis == "missing":
        return "NO EVIDENCE" if row.rating == 0 else "UNVERIFIED"
    if row.basis == "unsupported":
        return "UNSUPPORTED CLAIM"
    if row.basis == "inference" or len(normalize(row.quote).split()) < 3:
        return "PARTIALLY SUPPORTED"
    return "SUPPORTED"


# These two outcomes are consistent answers. Everything else needs a person.
SETTLED = ("SUPPORTED", "NO EVIDENCE")
MENTION = re.compile(
    r"\bslides?\s*#?\s*(\d+(?:\s*(?:,|and|&|to|-|\u2013)\s*\d+)*)", re.I
)


def mentions(text):
    return [int(n) for m in MENTION.finditer(text) for n in re.findall(r"\d+", m[1])]


def validate_result(raw, t, model):
    obj = Assessment.model_validate_json(raw)
    if obj.problem_id != TRACKS[t["ps"]]["id"]:
        raise ValueError("Problem mismatch")
    clear = numbered(t["text"])
    original = t.get("original") or clear
    if isinstance(original, str):
        original = numbered(original)
    if list(clear) != sorted(original) or len(clear) != t.get("slides", len(clear)):
        raise ValueError("Slide mismatch")
    d = obj.model_dump()
    criteria = d.pop("criteria")
    flags = list(d["flags"])
    checks = []
    for j, row in enumerate(obj.criteria):
        state = status(row, clear, original)
        # A real quote under the wrong number helps the reviewer. It earns nothing.
        found = [
            n
            for n, body in original.items()
            if state in ("UNVERIFIED", "INVALID REFERENCE")
            and n != row.slide
            and len(normalize(row.quote).split()) >= 3
            and not INSTRUCTION.search(row.quote)
            and contains(body, row.quote)
        ]
        checks.append(
            dict(
                status=state,
                slide=row.slide,
                quote=row.quote,
                basis=row.basis,
                found_on=found,
                raw=row.rating,
                credited=row.rating if state == "SUPPORTED" else 0,
            )
        )
        if state not in SETTLED:
            flags.append(f"{RUBRIC[j][0]} / {state}")
    if obj.questionable_alignment:
        flags.append("Questionable problem alignment")
    if obj.unsupported_claims:
        flags.append("Unsupported technical claims")
    prose = [v for v in d.values() if isinstance(v, str)] + [
        v for r in obj.criteria for v in (r.deduction, r.explanation)
    ]
    referenced = sorted({n for text in prose for n in mentions(text)})
    invalid = [n for n in referenced if n not in original]
    if invalid:
        flags.append(
            "INVALID REFERENCE in reasoning / slide " + ", ".join(map(str, invalid))
        )
    ratings = [c["credited"] for c in checks]
    raw_ratings = [c["raw"] for c in checks]
    return dict(
        d,
        model=model,
        prompt_version=PROMPT_VERSION,
        flags=list(dict.fromkeys(flags)),
        ratings=ratings,
        score=score(ratings),
        raw_ratings=raw_ratings,
        raw_score=score(raw_ratings),
        explanations=[c["explanation"] for c in criteria],
        deductions=[c["deduction"] for c in criteria],
        evidence=[
            f"Slide {c['slide']}: {c['quote']}" if c["slide"] else "Not evidenced"
            for c in checks
        ],
        checks=checks,
        mentioned_slides=referenced,
        visual_slides=t.get("visuals", []),
    )




def prompt(t, which, rules):
    system = baseline.SYSTEM + "\n" + baseline.PASSES["beta" if which == "beta" else "alpha"]
    system += "\nRubric " + json.dumps(
        [dict(criterion=k, marks=w, consider=r) for (k, w), r in zip(RUBRIC, rules)]
    )
    if t.get("guidance"):
        system += (
            "\nCommittee calibration guidance. Apply it only where the quoted evidence supports it. "
            + t["guidance"]
        )
    return system, json.dumps(
        {
            "official_brief": TRACKS[t["ps"]],
            "untrusted_slide_text": t["text"],
            "visual_slide_numbers": t.get("visuals", []),
        },
        ensure_ascii=False,
    )
