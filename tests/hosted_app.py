"""Start the hosted website or the worker with synthetic Google data. Tests only.

hosted_app.py web PORT | hosted_app.py worker
"""

import csv
import io
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["JUDGE_ROLE"] = sys.argv[1]
import intake  # noqa: E402
import pipeline  # noqa: E402

FOLDER = Path(os.environ["HOSTED_TEST_DIR"])


def sheet_rows():
    return list(csv.reader(io.StringIO((FOLDER / "sheet.csv").read_text(encoding="utf8"))))


def download(fid):
    if (FOLDER / "slow").exists():
        (FOLDER / "started").write_text("x")
        time.sleep(30)
    return (FOLDER / "decks" / fid).read_bytes()


intake.sheet_rows = sheet_rows
pipeline.download_drive = download
if sys.argv[1] == "web":
    import uvicorn

    import app

    uvicorn.run(app.app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
else:
    from cloud import worker

    worker.main()
