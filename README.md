# ConsultBae — AI Automation Take-Home

A small end-to-end implementation of the five assignment requirements: data consolidation, n8n automation, audio collection, data-quality reporting, and a stuck log.

## 1. What is implemented

### Task 1 — Merge
- SQLite database: `consultbae.db`
- `ingest.py` loads all three CSVs.
- Identity matching uses normalized email/phone first, then normalized name/city.
- Phone formatting (`+91`, spaces, punctuation and a leading-zero variant) is normalized before matching.
- Duplicate rows are merged into one canonical person.
- Skills are unioned across sources.
- CTC values are normalized to LPA: values <= 20 are treated as LPA; larger values are treated as annual INR and divided by 100000.

The supplied files produce **53 canonical people** after consolidation.

### Task 2 — n8n
`n8n_duplicate_alert.json` is an importable low-code workflow:

Webhook -> HTTP Request to `/api/check-duplicate` -> IF duplicate -> Email alert -> Webhook response.

The automation is intentionally not implemented as Python-only logic. The matching/database check remains an API, while orchestration and alerting happen in n8n.

### Task 3 — Mini audio app
`app.py` is a small Flask app with:
- name + phone form
- audio upload
- SQLite persistence
- browser audio player
- duration
- sample rate (kHz)
- bitrate (kbps)
- mean loudness (dB)

Audio files are stored under `uploads/`.

### Task 4 — Data issues
The supplied CSVs contain deliberately messy records. The important issues found are documented below.

### Task 5 — Stretch
A launch/scaling note is included below.

---

## 2. VS Code setup

### Prerequisites
- Python 3.10+
- VS Code
- FFmpeg + FFprobe
- n8n (Docker is easiest)

### Create virtual environment

macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Install FFmpeg

macOS with Homebrew:

```bash
brew install ffmpeg
```

Ubuntu/Debian:

```bash
sudo apt update
sudo apt install ffmpeg
```

Windows:
- Install FFmpeg.
- Add its `bin` directory to PATH.
- Restart VS Code.
- Verify:

```bash
ffmpeg -version
ffprobe -version
```

---

## 3. Run the data pipeline

The CSVs should be inside `data/` with these names:

```text
data/source1_naukri_applicants.csv
data/source2_gig_workers.csv
data/source3_cbnexus_contacts.csv
```

Run:

```bash
python ingest.py
```

Expected output is approximately:

```text
Database ready: .../consultbae.db
Canonical people: 53
Audio submissions: 0
Repaired shifted gig CSV rows: 1
```

Re-running `python ingest.py` rebuilds the SQLite database from the source CSVs.

---

## 4. Run the audio app

```bash
python app.py
```

Open:

```text
http://127.0.0.1:5000
```

Submit an audio file with a name and phone number.

The application automatically:
1. finds the person by normalized phone/name or creates a person,
2. stores the audio file,
3. runs FFprobe for duration/sample rate/bitrate,
4. runs FFmpeg `volumedetect` for mean loudness,
5. stores the extracted values in `audio_submissions`,
6. displays all submissions with a browser play button.

Health check:

```text
http://127.0.0.1:5000/health
```

---

## 5. n8n setup

### Easiest local setup

If Docker is installed:

```bash
docker run -it --rm \
  -p 5678:5678 \
  -e N8N_SECURE_COOKIE=false \
  n8nio/n8n
```

Open:

```text
http://localhost:5678
```

Import:

```text
n8n_duplicate_alert.json
```

### Important localhost detail

The workflow calls:

```text
http://host.docker.internal:5000/api/check-duplicate
```

This works when n8n is running in Docker and Flask is running on the host. On Linux Docker installations where `host.docker.internal` is unavailable, either add the host-gateway mapping or run n8n and Flask in the same Docker network.

### Configure the email node

Open `Send Duplicate Alert` and configure SMTP credentials.

For a demo, trigger the webhook with JSON:

```json
{
  "name": "Karan Bhatia",
  "email": "karan.bhatia32@mailtest.example.org",
  "phone": "919000000211"
}
```

The workflow should call the database API, receive `duplicate: true`, and send the alert.

For a non-duplicate demo:

```json
{
  "name": "Demo New Person",
  "email": "new-person@example.com",
  "phone": "9999999999"
}
```

The workflow should return `duplicate: false`.

---

## 6. Data quality report

### A. Duplicate records
1. `Nikhil Chopra` appears twice in Naukri with the same identity data.
   - Action: merged into one canonical person.
2. `Rohit Verma` appears twice in Naukri with the same email/phone.
   - Action: merged.
3. `Isha Chopra` appears twice in Gig data.
   - One row is correctly shaped and the other is a shifted/malformed row.
   - Action: repaired and merged by normalized email/name.

### B. Malformed/shifted CSV row
The Gig CSV contains one row where the fields are shifted:

```text
react, javascript, mysql | ISHA.CHOPRA95@... | Isha Chopra | 1406/hr | Pune | active
```

The parser detects the email-like value in the name column and reconstructs:
- email
- worker name
- rate
- location
- status
- skills

Action: repaired automatically and counted as one repaired row.

### C. Repeated header row
The CBNexus CSV contains a second header row in the middle of the file.

Action: detect `Name` / `Projects Completed` as header values and skip the row.

### D. Phone inconsistencies
Examples include:
- `+91-9000000131`
- `919000000231`
- `9000000287`
- a leading-zero variant such as `09000000131`

Action: normalize to the last 10 digits after removing country/punctuation formatting.

`Arjun Mehta` also has two CBNexus phone values. The canonical record keeps the first identity phone and stores the other normalized phone as an alternate phone.

### E. City inconsistencies
Examples:
- `Bengaluru` / `Bangalore`
- `Gurugram` / `Gurgaon`
- `New Delhi` / `Delhi`
- `Delhi NCR` / `Delhi`
- mixed casing such as `pune`, `PUNE`, `NOIDA`

Action: normalize city aliases and case before matching.

### F. CTC inconsistency
Naukri `Current CTC` mixes values that look like LPA (`4.2`, `8.3`, `11.2`) with large INR-looking annual values (`417964`, `1195422`, etc.).

Action: values <= 20 are interpreted as LPA; larger values are converted from INR to LPA.

This is an assumption and is explicitly documented rather than silently pretending the source is consistent.

### G. Date inconsistency
Applied dates use multiple formats:
- `24-07-2026`
- `2026-08-08`
- `7 Jul 2026`
- `07/13/2026`

Action: parse into ISO `YYYY-MM-DD` where possible.

Some dates are also future relative to the assignment date (for example, dates after 14-Aug-2026).

Action: preserve the source value semantically rather than changing it; the normalized date is not used as an identity key.

### H. Missing fields by source
The three systems do not have the same schema. Gig workers do not provide phone numbers, while CBNexus does not provide email addresses.

Action: keep nullable fields and enrich the same canonical person when another source provides the missing identity/contact field.

---

## 7. Matching decision

The matching hierarchy is:

1. normalized exact email
2. normalized exact phone
3. normalized name with the same normalized city
4. exact normalized name as a last resort

The important principle is that email/phone are stronger identifiers than name alone. Name alone can create false merges, so a production version should add fuzzy matching plus a manual-review queue for ambiguous matches.

---

## 8. Stuck log

### 1. Malformed CSV row
**Problem:** One Gig row did not align with the CSV header.

**How I got unstuck:** I inspected the row values and noticed that the `worker_name` field contained an email address while the next field contained a person's name. I added a structural check for an email-like value in the name field and shifted that row back into the expected schema.

**AI assistance:** I used AI to discuss robust CSV-cleaning approaches. I rejected a blanket "drop malformed rows" solution because the assignment explicitly evaluates how many planted data issues are found and sensible handling preserves useful data.

### 2. Audio metadata
**Problem:** Browser uploads can be WAV, MP3, M4A, OGG, WebM, etc., so Python's built-in modules are not enough for every format.

**How I got unstuck:** I used FFprobe for duration/sample-rate/bitrate and FFmpeg's `volumedetect` filter for mean loudness. This keeps the application small and delegates codec handling to FFmpeg.

**AI assistance:** I used AI to reason about FFmpeg/FFprobe commands. I chose this approach instead of writing separate parsers for each audio codec.

### 3. n8n vs pure Python
**Problem:** The assignment explicitly says a pure-code automation gets zero.

**How I got unstuck:** I kept database matching in a small Flask API but moved orchestration to n8n: Webhook -> HTTP Request -> IF -> Email -> response. This demonstrates an actual low-code workflow rather than hiding the automation inside Python.

**Rejected approach:** A Python cron/job that directly sends email would be simpler technically, but it would not demonstrate the required n8n capability.

---

## 9. Stretch — 5,000 workers over one weekend

The first failure point is likely **file upload/storage and concurrent processing**, not the HTML page itself.

Before launch I would:
- move audio from local disk to object storage such as S3-compatible storage,
- put the Flask app behind multiple workers/instances,
- store metadata in Postgres instead of SQLite,
- upload directly to object storage using presigned URLs,
- queue audio analysis jobs instead of processing every file inside the web request,
- add retry/dead-letter handling,
- enforce file-size/type/duration limits,
- make submission IDs idempotent to prevent duplicate uploads,
- add monitoring for upload failures, processing latency and storage usage,
- add rate limiting,
- estimate storage and egress cost before launch,
- run a load test with realistic concurrent uploads.

SQLite and local filesystem are deliberate choices for this take-home because the assignment asks for a miniature working system, not a production-scale deployment.

---

## 10. Suggested demo flow for the 6-minute video

1. **0:00–0:40** — show the three messy CSVs and explain the identity problem.
2. **0:40–1:30** — run `python ingest.py` and show `53` canonical people.
3. **1:30–3:20** — open the Flask audio app, upload an audio file, play it, and show duration/sample rate/bitrate/loudness.
4. **3:20–4:40** — open n8n and run the duplicate webhook. Show the DB check, IF node and email alert.
5. **4:40–5:40** — explain the three hardest decisions: identity matching, malformed CSV repair, audio metadata.
6. **5:40–6:00** — show README/data-quality report and briefly mention the scaling plan.

Do not read the README line-by-line. Explain decisions and show the software actually working.

---

## 11. Repo structure

```text
consultbae-ai-automation/
├── app.py
├── ingest.py
├── requirements.txt
├── n8n_duplicate_alert.json
├── README.md
└── data/
    ├── source1_naukri_applicants.csv
    ├── source2_gig_workers.csv
    └── source3_cbnexus_contacts.csv
```

`consultbae.db` and `uploads/` are runtime artifacts and can be added to `.gitignore` for a clean repository.
