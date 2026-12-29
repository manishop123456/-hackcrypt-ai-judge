# Hosted portal: Vercel, Supabase and the local worker

The local portal on SQLite stays the default. Nothing in this guide changes it until step 5. All commands run in PowerShell from the project folder.

```powershell
$py = ".\.venv\Scripts\python.exe"
```

## How it fits together

| Part | Runs where | Does |
|---|---|---|
| Website | Vercel, Dublin | Sign-in, reviews, scoring, moderation, ranking, sheet sync |
| Database | Supabase PostgreSQL, Ireland | All records, in the private `judge` schema |
| Files | Supabase Storage | Private buckets `presentations` and `previews` |
| Worker | The committee's computer | LibreOffice conversion, Ollama, Gemini |
| Schedule | Supabase Cron | Calls the sync address every five minutes |

If the worker is off, the website still works. Queued files wait, and buttons that need the worker say it is offline.

## 1. Correct the two database addresses

In Supabase choose **Connect** and copy these into `.env`. Percent-encode special characters in the password.

| Setting | Supabase name | Port |
|---|---|---|
| `DATABASE_URL` | Transaction pooler | 6543 |
| `MIGRATION_DATABASE_URL` | Session pooler | 5432 |

```powershell
& $py -m cloud.check
```

All three lines must say `OK`. The command never prints a password.

## 2. Create the tables and buckets

Both commands can be repeated safely.

```powershell
& $py -m cloud.schema --apply
& $py -m cloud.check --create-buckets --write-test
```

## 3. Deploy the website

Create the production settings. The file stays in `data/`, which Git and Vercel ignore. Passwords in it are hashed, and the Gemini key is left out.

```powershell
& $py -m cloud.vercel_env
vercel login
vercel link
```

In Vercel open **Settings > Environment Variables**, choose **Import .env**, select `data\vercel-production.env`, and tick **Production** only. Keep a private copy of `CRON_SECRET` for step 6, then delete the file.

```powershell
vercel deploy --prod
```

Always deploy with this command from the project folder. Do not connect the GitHub repository to Vercel: the evaluation prompts and calibration answers in `private/` are not in the repository, and the site refuses to start without them.

| Setting | Purpose |
|---|---|
| `JUDGE_BACKEND` | `postgres`. Without it Vercel refuses to start |
| `DATABASE_URL` | Transaction pooler address |
| `SUPABASE_URL`, `SUPABASE_SECRET_KEY` | Private file storage |
| `SESSION_SECRET` | Must equal the local value. Duplicate checks depend on it, and the site refuses a different one |
| `ACCOUNTS_JSON` | The four existing accounts, as hashes |
| `CRON_SECRET` | Protects the sync address |
| `GOOGLE_SHEET_ID` | Response sheet. Leave it out until step 5, so the hosted site cannot read real submissions |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | For a sheet shared only with a service account. Paste the whole key file |
| `ALLOW_GEMINI` | `0` |

Never set `MIGRATION_DATABASE_URL`, `GEMINI_API_KEY` or `JUDGE_ROLE` on Vercel.

## 4. Try it while it is empty

Open `https://<your-site>.vercel.app/hackcrypt/evaluation/` and sign in with each account. Do not import anything yet. The first copy is refused once the hosted portal holds submissions of its own.

## 5. Move the records

Do this only after the organisers approve storing participant data in Supabase's Ireland region.

1. List what would move. These commands change nothing.
   ```powershell
   & $py -m cloud.copydb --source data\judge.sqlite3
   & $py -m cloud.copyfiles --source data\judge.sqlite3
   ```
2. Upload the files while the local portal keeps running. Add `--apply --confirm <phrase>`; the command shows the phrase when it is missing.
3. Stop the local portal. If both run, they collect different work and cannot be merged.
4. Run the file command once more, then `cloud.copydb` with `--apply --confirm <phrase>`. It copies in one transaction and compares every row. Either everything arrives or nothing changes.
5. Add `GOOGLE_SHEET_ID` to the production settings in Vercel and run `vercel deploy --prod` again.
6. Everyone signs in again. Sign-in sessions are not copied.

## 6. Start the worker and the five-minute sync

```powershell
& $py -m cloud.worker
```

Leave the window open. Only one worker can run. After a crash or lost connection, start it again and it resumes unfinished jobs.

Open `cloud/cron.sql`, paste it into the Supabase SQL editor, replace the two `<...>` values and run it. This can be done early, because the schedule is created switched off. After the records have moved:

1. In **System control**, turn on automatic sync.
2. In the Supabase SQL editor run:
   ```sql
   SELECT cron.alter_job((SELECT jobid FROM cron.job WHERE jobname = 'hackcrypt-sync'), active := true);
   ```

**System control** should show a scheduled sync within ten minutes.

## Going back to the local portal

1. Stop the schedule with the **Pause** command at the end of `cloud/cron.sql`.
2. `& $py -m cloud.copydb --export data\hosted-export.sqlite3`
3. Stop the worker. Keep the old `data\judge.sqlite3` under another name, put the export in its place, and start the local portal.

Marks, decisions and history return complete. Presentations first processed by the hosted portal are not on this computer; download them from the hosted portal and upload them locally if you need their slides.

## Before every push to GitHub

```powershell
& $py -m cloud.audit
```

It checks all tracked files and the whole history for settings, team names, Drive links, contact details and private file types.

## Running the tests on PostgreSQL

Use a throwaway local server only. The tests refuse any other address.

```powershell
$env:JUDGE_TEST_DATABASE = "postgresql://postgres:<password>@127.0.0.1:5432/postgres"
& $py -m pytest tests
```
