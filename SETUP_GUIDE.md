# Setup guide

## Existing installation

Keep the original .env and data directory. A restart invalidates V1 cookies. Use the existing admin, e2, e3 and e4 passwords. The .env file remains the account source. Never paste its contents into support messages.

With one server stopped, install dependencies and start from the project directory.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1
```

For a **new site only**, use Python 3.11 or newer, create the environment with `py -m venv .venv`, install requirements, then run `.\.venv\Scripts\python.exe setup.py` once. Store the four generated passwords privately. Setup refuses to replace an existing .env.

## Response source

System control → Test access checks the actual headers and counts rows. Sync now imports them. Review the history and inspect the private source if invalid rows appear. GOOGLE_SHEET_ID in .env selects the sheet.

- **Public read-only** — leave GOOGLE_APPLICATION_CREDENTIALS empty. Set GOOGLE_SHEET_ID and, for a non-default tab, GOOGLE_SHEET_GID. The app requests CSV and retrieves individual Drive file IDs. A login page, warning page or download denial stops the operation. Folder page access alone does not guarantee access to every file.
- **Service account** — use an approved Google Cloud project with Sheets and Drive APIs enabled. Store its JSON outside this project with permissions limited to the service user. Share the Sheet and upload folder or files with the service account email as Viewer. Set GOOGLE_APPLICATION_CREDENTIALS to the absolute JSON path and GOOGLE_SHEET_RANGE to the actual tab and columns, for example `'Form Responses 1!A:Z'`. Restart. This mode requests spreadsheets.readonly for the sheet and drive.readonly for file downloads. It never retries anonymously on denial.
- **Offline** — use System control → Import sheet with UTF-8 CSV or the first active XLSX worksheet. Import individual files from Submission database. The timestamp, team name, PS and Drive link fields are required. Header matching ignores case, punctuation and column order. Phone and leader values are discarded. Email is keyed for matching. Only validated GitHub repository URLs are retained.

Sync intervals are 5, 10, 15 or 30 minutes. This installation has five-minute sync and automatic processing enabled. Use the two System control switches to change either setting. The schedule runs while the server is up and until results are locked. After intake closes, new responses are recorded as late. The sync timer runs separately from the serial job queue. A new Drive ID on a matched team creates a version. For edits to the contents behind the same ID use **Check Drive revisions**. Review changed and ambiguous identities manually. Changes to name and email together may need reconciliation. Removed source rows remain local.

## Documents

This Windows installation has LibreOffice 26.8.4 extracted under .venv/LibreOffice. On other Windows hosts download the installer from [The Document Foundation](https://www.libreoffice.org/download/), verify the published checksum, run setup with Impress and Calc, then restart the portal. On Debian or Ubuntu install libreoffice-impress and libreoffice-calc using the system package manager. Use current LibreOffice with Impress installed for original-layout PPTX rendering and binary PPT conversion. Set SOFFICE_PATH to its absolute executable if it is outside the standard path. Without conversion, PPTX still has notes, tables and a text-only PDF preview. Upload the corresponding PDF before human review for authoritative visuals. Native PDF is rendered directly. Check slide order and count manually.

## Optional local AI

Local evaluation uses [Ollama](https://ollama.com) on the same computer. Slide text does not leave it, so Gemini release and quota do not apply.

1. Install Ollama and pull a model that fits this computer's memory.
2. Under **AI judgement engine**, choose **Discover local models**, then **Use this model**.
3. Select **Local Ollama evaluation**, save, and choose **Run local test**.
4. Run the five calibration samples and compare them with the committee reference before using it on teams.

OLLAMA_URL defaults to http://127.0.0.1:11434 and must stay on this computer. Cloud-hosted Ollama models are not listed. Local mode is not available inside the supplied container.

## Optional Gemini

Set GEMINI_API_KEY and GEMINI_MODEL only on the server. Discovery lists generation-capable models. Confirm billing is disabled and the selected model is free for the project before saving it. Changing the key invalidates confirmation. Run the synthetic test under AI judgement engine. Keep ALLOW_GEMINI=0 unless the organizer separately authorizes participant processing. Follow the privacy checklist (private).

The dashboard stores model and limit overrides in SQLite. Initial .env values provide defaults. Use the UI to change saved limits or model. Use a single free project and check its own provider console before starting any batch.
