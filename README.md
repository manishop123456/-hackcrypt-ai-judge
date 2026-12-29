# HackCrypt AI Judge V4

**AI-POWERED EVALUATION. HUMAN-CONTROLLED DECISIONS.**

DevClub TRCAC · HackCrypt 2.0 · Beyond the Red Line

This private FastAPI application runs on one host with SQLite, four existing committee logins, a durable processing queue and a plain JavaScript review workspace. The administrator also reviews as E1. Intake, eligibility, optional AI, human verification, moderation and locking are separate decisions.

## Start an existing installation

From the project directory in PowerShell, with the previous instance stopped, run

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1
```

Open [the private portal](http://127.0.0.1:8000/hackcrypt/evaluation/). Use the existing credentials. Keep the original signing secret and data directory. Run setup.py only for a fresh installation. V4 creates a private SQLite backup before migrating a populated V3 database. This installation has automatic intake and local processing enabled every five minutes. Review the schedule under System control.

## Committee workflow

1. Use **System control** to test and sync the response sheet or import CSV/XLSX. Reconcile invalid rows and duplicate flags. Set the closing date and time. Set a sync interval and enable automatic file processing if appropriate.
2. In **Submission database**, verify the correct team, version, sector and deck. Mark eligibility with a reason. Use matching PDFs for visual review where needed.
3. Leave participant AI off for sensitive or unapproved work. For cleared material, follow the committee's private evaluation guidelines.
4. Use **Review terminal** for assigned submissions and **Moderation protocol** for second reviews. The administrator can reassign conflicts and record committee priorities.
5. Approve or reject late entries, resolve duplicates, close intake, finish pending reviews, then generate, review, approve and lock **Final shortlist**. Download private reports. Nothing is published.

## Private material

The AI prompts, scoring notes and calibration samples are in `private/evaluation.json`. Internal reports and evaluator guidance are also kept on the committee's computer. None of these are in this repository. The portal does not start without the private file. Tests use the neutral `evaluation.sample.json` instead.

## Hosted version

The same portal can run on Vercel with Supabase, with document processing on a committee computer. The local portal stays the default. See the [hosted setup guide](CLOUD_SETUP_GUIDE.md).

## Maintenance

- [Setup and Google access](SETUP_GUIDE.md)
- [Deployment, backups and recovery](DEPLOYMENT_GUIDE.md)
- [Hosted setup](CLOUD_SETUP_GUIDE.md)
