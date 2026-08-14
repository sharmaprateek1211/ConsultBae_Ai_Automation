import json
import os
import re
import sqlite3
import subprocess
import tempfile
import uuid
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template_string, request, send_from_directory, url_for
from werkzeug.utils import secure_filename

BASE = Path(__file__).parent
DB = BASE / "consultbae.db"
UPLOADS = BASE / "uploads"
UPLOADS.mkdir(exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
ALLOWED = {".wav", ".mp3", ".m4a", ".ogg", ".webm", ".flac", ".aac"}

def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn

def norm_phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits[-10:] if len(digits) >= 10 else digits

def norm_name(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())

def get_or_create_person(name, phone):
    conn = db()
    pn = norm_phone(phone)
    nn = norm_name(name)
    row = conn.execute(
        "SELECT * FROM persons WHERE phone_norm=? OR name_norm=? ORDER BY id LIMIT 1",
        (pn, nn)
    ).fetchone()

    if row:
        conn.close()
        return row["id"]

    cur = conn.execute("""
        INSERT INTO persons (full_name,name_norm,phone,phone_norm,city,city_norm,
                             skills_json,sources_json,alternate_phones_json)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (name.strip(), nn, phone.strip(), pn, "", "", "[]",
          json.dumps(["audio_app"]), "[]"))
    conn.commit()
    person_id = cur.lastrowid
    conn.close()
    return person_id

def ffprobe_metadata(path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=sample_rate,bit_rate",
        "-of", "json", str(path)
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    audio_stream = next((s for s in streams if s.get("sample_rate")), streams[0] if streams else {})
    duration = float(data.get("format", {}).get("duration") or 0)
    sample_rate = float(audio_stream.get("sample_rate") or 0)
    bitrate = float(audio_stream.get("bit_rate") or 0) / 1000 if audio_stream.get("bit_rate") else 0
    return duration, sample_rate / 1000, bitrate

def loudness_db(path):
    cmd = ["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    text = result.stderr
    match = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", text)
    return float(match.group(1)) if match else None

INDEX = """
<!doctype html>
<html>
<head>
<title>ConsultBae Audio Collector</title>
<style>
body{font-family:Arial,sans-serif;max-width:1000px;margin:40px auto;padding:0 18px;background:#f7f7f7}
.card{background:white;padding:22px;margin:16px 0;border-radius:12px;box-shadow:0 2px 10px #ddd}
input,button{padding:10px;margin:6px 0;width:100%;box-sizing:border-box}
button{cursor:pointer;background:#111;color:white;border:0;border-radius:6px}
table{width:100%;border-collapse:collapse;background:white}
td,th{padding:9px;border-bottom:1px solid #ddd;text-align:left}
a{color:#111}
</style>
</head>
<body>
<h1>ConsultBae Audio Collection</h1>
<div class="card">
<form method="post" enctype="multipart/form-data">
<label>Name</label><input name="name" required>
<label>Phone</label><input name="phone" required>
<label>Audio file</label><input type="file" name="audio" accept="audio/*" required>
<button type="submit">Submit recording</button>
</form>
<p><small>Accepted: WAV, MP3, M4A, OGG, WebM, FLAC, AAC. Max 100 MB.</small></p>
</div>
<div class="card">
<h2>Submissions</h2>
<table>
<tr><th>Person</th><th>Audio</th><th>Duration</th><th>Sample rate</th><th>Bitrate</th><th>Loudness</th></tr>
{% for r in rows %}
<tr>
<td>{{r.full_name}}<br><small>{{r.phone}}</small></td>
<td><audio controls src="{{url_for('audio_file', filename=r.file_name)}}"></audio></td>
<td>{{"%.2f"|format(r.duration_seconds or 0)}} s</td>
<td>{{"%.2f"|format(r.sample_rate_khz or 0)}} kHz</td>
<td>{{"%.1f"|format(r.bitrate_kbps or 0)}} kbps</td>
<td>{{"%.1f"|format(r.loudness_db) if r.loudness_db is not none else "N/A"}} dB</td>
</tr>
{% endfor %}
</table>
</div>
</body>
</html>
"""

@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        audio = request.files.get("audio")

        if not name or not phone or not audio or not audio.filename:
            return "Name, phone and audio are required.", 400

        ext = Path(audio.filename).suffix.lower()
        if ext not in ALLOWED:
            return f"Unsupported audio type: {ext}", 400

        person_id = get_or_create_person(name, phone)
        safe = secure_filename(audio.filename)
        filename = f"{uuid.uuid4().hex}_{safe}"
        target = UPLOADS / filename
        audio.save(target)

        try:
            duration, sample_khz, bitrate = ffprobe_metadata(target)
            loudness = loudness_db(target)
        except FileNotFoundError:
            target.unlink(missing_ok=True)
            return "ffmpeg/ffprobe is not installed or not on PATH. Install FFmpeg and retry.", 500
        except Exception as exc:
            target.unlink(missing_ok=True)
            return f"Could not analyze audio: {exc}", 500

        conn = db()
        conn.execute("""
            INSERT INTO audio_submissions
            (person_id,file_name,file_path,duration_seconds,sample_rate_khz,bitrate_kbps,loudness_db)
            VALUES (?,?,?,?,?,?,?)
        """, (person_id, filename, str(target), duration, sample_khz, bitrate, loudness))
        conn.commit()
        conn.close()
        return redirect(url_for("index"))

    conn = db()
    rows = conn.execute("""
        SELECT a.*, p.full_name, p.phone
        FROM audio_submissions a JOIN persons p ON p.id=a.person_id
        ORDER BY a.id DESC
    """).fetchall()
    conn.close()
    return render_template_string(INDEX, rows=rows)

@app.route("/audio/<path:filename>")
def audio_file(filename):
    return send_from_directory(UPLOADS, filename)

@app.post("/api/check-duplicate")
def check_duplicate():
    """Endpoint used by n8n. Send JSON: {name,email,phone}."""
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email") or "").strip().lower()
    phone = norm_phone(payload.get("phone"))
    name = norm_name(payload.get("name"))

    conn = db()
    row = conn.execute("""
        SELECT id, full_name, email, phone, city
        FROM persons
        WHERE (? <> '' AND email_norm = ?)
           OR (? <> '' AND phone_norm = ?)
           OR (? <> '' AND name_norm = ?)
        ORDER BY id LIMIT 1
    """, (email, email, phone, phone, name, name)).fetchone()
    conn.close()

    if row:
        return jsonify({"duplicate": True, "person": dict(row)})
    return jsonify({"duplicate": False})

@app.get("/health")
def health():
    return {"status": "ok"}

if __name__ == "__main__":
    if not DB.exists():
        print("consultbae.db not found. Run: python ingest.py")
        raise SystemExit(1)
    app.run(host="0.0.0.0", port=5001, debug=True)
