# Private deployment

## Run one instance

The existing Windows installation uses Python in .venv, SQLite at data/judge.sqlite3 and private files in data. Keep the whole directory local to one host. The scheduler and request synchronization assume **one Uvicorn worker**. Avoid reload mode, concurrent servers, shared network drives and stateless hosting.

From the project directory, after stopping the previous server, run

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1
```

The portal uses [the evaluation route](http://127.0.0.1:8000/hackcrypt/evaluation/). On a future restart use Ctrl+C in a foreground server terminal. For a background instance identify the process first with `Get-NetTCPConnection -LocalPort 8000 -State Listen` and check the executable and working application before stopping that specific server. Allow an active conversion or generation request to finish first.

To share the portal with evaluators on the same trusted network, stop the local server and run share.py. It serves HTTPS on this computer's private address only. Follow the readiness report (private). Only one server can use the data folder at a time. A second one refuses to start.

For access from other networks use a private VPN or trusted access gateway with TLS. Never forward a router port to this portal. Preserve /hackcrypt/evaluation/ and the cookie path. Set ENVIRONMENT=production and COOKIE_SECURE=1 behind HTTPS. Forward only trusted proxy headers. Restrict request sizes, set proxy timeouts above 120 seconds and limit login traffic at the edge. Keep loopback inaccessible from outside the host. Use a restricted service account, encrypted disk and private backup destination. Assign access individually.

## Preflight

- Verify all four accounts, evaluator restrictions and CSRF using a test installation. Confirm the role of admin as E1.
- Inspect System control for access status, storage, counts and schedule. Review invalid rows and changed versions. Validate every problem description against committee materials.
- Keep converters patched. Isolate file processing as described in the security report (private). Test an untrusted-format sample in isolation before enabling real bulk intake. Check available disk space for original files, extracted text, PNG pages and PDF previews.
- Monitor jobs, failures, cooldown and usage. Interrupted durable jobs are requeued on startup. An in-flight provider request may have consumed quota even when a response was lost. A failed manual request needs a retry.

## Backup and recovery

1. Use the private SQLite backup download before a major change and before locking results. The download omits active sessions. It contains sensitive registration metadata, password hashes, extracted material and evaluations.
2. Pause the AI queue, disable scheduled sync, let file jobs finish and stop the server for a complete filesystem snapshot. Copy the entire data directory and separately protect .env and external service account files. Never distribute these with the application.
3. To restore, preserve the current installation first. Restore a matched database and version directories to a separate private location. Point JUDGE_DATA_DIR at that location with the original signing secret. Keep outbound network access disabled, ALLOW_GEMINI=0 and a single worker during recovery. Verify SQLite integrity, source counts, versions and locked results before switching hosts.
4. The application offers no unlock or destructive reset. Correcting a locked decision requires a documented committee decision and restoration of an authorized pre-lock backup. Retain the original snapshot and audit record.

V4 migration uses SQLite user_version 4 and writes a pre-v4-migration backup first. See the V4 report (private) for the V3 rollback steps. See Container deployment (private) for Docker options. Startup backs up an existing populated database, adds the missing schema and imports legacy responses and reviews. Repeated startup preserves history. Return to V1 only with a separately restored V1 database and matching source backup.
