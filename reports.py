import csv
import io
import json

from fastapi import HTTPException

import judging
from core import RUBRIC, all_rows, setting


def generate(c, kind):
    rows = judging.items(c)
    records = {t["id"]: t for t in all_rows(c)}
    if kind in ("final", "waitlist") and setting(c, "frozen") != "1":
        raise HTTPException(409, "Lock results before export")
    if kind == "audit":
        data = [dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id")]
    elif kind == "workload":
        data = judging.workload(rows)
    elif kind == "final":
        data = [dict(r) for r in c.execute("SELECT * FROM final ORDER BY rank")]
    elif kind in ("rankings", "waitlist"):
        data = judging.ranking(c)["rows"][100 if kind == "waitlist" else 0 :]
    elif kind == "submissions":
        data = [
            dict(r)
            for r in c.execute(
                "SELECT r.team,t.name,r.version,r.submitted,r.received,r.file_id,t.ps as current_ps,t.owner,t.eligibility,t.late,t.superseded_by FROM responses r JOIN teams t ON t.id=r.team ORDER BY r.rowid"
            )
        ]
    elif kind == "resolutions":
        data = [dict(r) for r in c.execute("SELECT * FROM resolutions ORDER BY id")]
    elif kind in ("ai", "human", "criteria"):
        data = []
        for r in c.execute("SELECT * FROM evaluations ORDER BY id"):
            if kind == "ai" and r["kind"] not in ("alpha", "beta"):
                continue
            if kind == "human" and r["kind"] not in ("human", "second"):
                continue
            d = dict(r)
            v = json.loads(d.pop("result"))
            d.update(
                {
                    label: rating * w / 5
                    for (label, w), rating in zip(RUBRIC, v["ratings"])
                }
            )
            d.update(v)
            data.append(d)
    elif kind in ("complete", "verified", "moderation", "failures"):
        data = []
        for r in rows:
            t = records[r["id"]]
            if (
                kind == "moderation"
                and not r["flags"]
                or kind == "failures"
                and not r["failed"]
                or kind == "verified"
                and r["status"] != "VERIFIED"
            ):
                continue
            data.append(
                dict(
                    r,
                    **{
                        k: t[k]
                        for k in (
                            "human_note",
                            "second_note",
                            "alpha",
                            "beta",
                            "problem",
                            "ai_error",
                            "eligibility_note",
                            "second",
                        )
                    },
                    primary=t["human"],
                    moderation=[
                        dict(x)
                        for x in c.execute(
                            "SELECT actor,kind,reason FROM flags WHERE team=?",
                            (r["id"],),
                        )
                    ],
                )
            )
    else:
        raise HTTPException(404, "Unknown report")
    out = io.StringIO()
    keys = list(dict.fromkeys(k for row in data for k in row)) or ["Team", "Status"]
    w = csv.DictWriter(out, fieldnames=keys)
    w.writeheader()

    def safe(x):
        if isinstance(x, (list, dict)):
            return json.dumps(x, ensure_ascii=False)
        return (
            "'" + x
            if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@"))
            else x
        )

    for row in data:
        w.writerow({k: safe(v) for k, v in row.items()})
    return out.getvalue().encode("utf-8-sig")


def final_workbook(c):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    if setting(c, "frozen") != "1":
        raise HTTPException(409, "Lock results before export")
    book = Workbook()
    sheet = book.active
    sheet.title = "Verified shortlist"
    sheet.append(["Rank", "Team ID", "Team name", "Problem statement", "Score / 100"])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="AD1336")
    for r in c.execute("SELECT * FROM final ORDER BY rank"):
        sheet.append(
            [
                r["rank"],
                f"HC-{r['team']:03d}",
                ILLEGAL_CHARACTERS_RE.sub("", r["name"]),
                r["ps"],
                r["score"],
            ]
        )
        for col in (2, 3, 4):
            sheet.cell(sheet.max_row, col).data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for col, width in enumerate((10, 14, 44, 24, 16), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
