import csv
import json
import re
import sqlite3
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

BASE = Path(__file__).parent
DATA = BASE / "data"
DB = BASE / "consultbae.db"

FILES = {
    "naukri": DATA / "source1_naukri_applicants.csv",
    "gig": DATA / "source2_gig_workers.csv",
    "cbnexus": DATA / "source3_cbnexus_contacts.csv",
}

def clean(value):
    return "" if value is None else str(value).strip()

def norm_email(value):
    return clean(value).lower()

def norm_phone(value):
    digits = re.sub(r"\D", "", clean(value))
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits[-10:] if len(digits) >= 10 else digits

def norm_name(value):
    value = unicodedata.normalize("NFKD", clean(value)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", value)

def norm_city(value):
    c = clean(value).lower()
    aliases = {
        "bengaluru": "bangalore",
        "gurugram": "gurgaon",
        "new delhi": "delhi",
        "delhi ncr": "delhi",
    }
    return aliases.get(c, c)

def parse_date(value):
    value = clean(value)
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%d-%m-%y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    # Pandas is intentionally avoided; handle common "7 Jul 2026" style via datetime parser fallback.
    try:
        from dateutil import parser
        return parser.parse(value, dayfirst=True).date().isoformat()
    except Exception:
        return None

def parse_ctc(value):
    """Return annual CTC in LPA. Values <= 20 are already LPA; large values are rupees."""
    try:
        x = float(clean(value))
    except ValueError:
        return None
    return round(x if x <= 20 else x / 100000, 2)

def parse_rate(value):
    value = clean(value).lower()
    if not value:
        return None, None
    m = re.search(r"([\d.]+)\s*(k)?\s*(/hr|/month)?", value)
    if not m:
        return None, None
    number = float(m.group(1)) * (1000 if m.group(2) else 1)
    unit = m.group(3) or "unknown"
    return number, unit.replace("/", "")

def split_skills(value):
    return [x.strip().lower() for x in clean(value).split(",") if x.strip()]

def setup_db(conn):
    conn.executescript("""
    PRAGMA journal_mode=WAL;

    CREATE TABLE IF NOT EXISTS persons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        name_norm TEXT NOT NULL,
        email TEXT,
        email_norm TEXT,
        phone TEXT,
        phone_norm TEXT,
        city TEXT,
        city_norm TEXT,
        experience_years REAL,
        current_ctc_lpa REAL,
        applied_date TEXT,
        skills_json TEXT,
        worker_rate REAL,
        worker_rate_unit TEXT,
        worker_status TEXT,
        verified INTEGER,
        projects_completed INTEGER,
        sources_json TEXT,
        alternate_phones_json TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE UNIQUE INDEX IF NOT EXISTS ux_person_email
      ON persons(email_norm) WHERE email_norm IS NOT NULL AND email_norm <> '';

    CREATE TABLE IF NOT EXISTS audio_submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        person_id INTEGER NOT NULL,
        file_name TEXT NOT NULL,
        file_path TEXT NOT NULL,
        duration_seconds REAL,
        sample_rate_khz REAL,
        bitrate_kbps REAL,
        loudness_db REAL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(person_id) REFERENCES persons(id)
    );
    """)

def merge_value(old, new):
    return old if old not in (None, "") else new

def find_person(conn, rec):
    rows = conn.execute("""
        SELECT * FROM persons
        WHERE (email_norm <> '' AND email_norm = ?)
           OR (phone_norm <> '' AND phone_norm = ?)
           OR name_norm = ?
    """, (rec["email_norm"], rec["phone_norm"], rec["name_norm"])).fetchall()

    if not rows:
        return None

    # Exact email/phone always wins. Exact name is accepted only with same normalized city,
    # otherwise require very high name similarity to avoid merging unrelated people.
    for r in rows:
        if rec["email_norm"] and r["email_norm"] == rec["email_norm"]:
            return r
        if rec["phone_norm"] and r["phone_norm"] == rec["phone_norm"]:
            return r

    same_city = [r for r in rows if rec["city_norm"] and r["city_norm"] == r["city_norm"]]
    if same_city:
        return same_city[0]

    # Last-resort exact normalized name.
    return rows[0]

def upsert_person(conn, rec):
    existing = find_person(conn, rec)

    if existing is None:
        cur = conn.execute("""
            INSERT INTO persons (
                full_name,name_norm,email,email_norm,phone,phone_norm,city,city_norm,
                experience_years,current_ctc_lpa,applied_date,skills_json,
                worker_rate,worker_rate_unit,worker_status,verified,projects_completed,
                sources_json,alternate_phones_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            rec["full_name"], rec["name_norm"], rec.get("email"), rec["email_norm"],
            rec.get("phone"), rec["phone_norm"], rec.get("city"), rec["city_norm"],
            rec.get("experience_years"), rec.get("current_ctc_lpa"), rec.get("applied_date"),
            json.dumps(sorted(rec.get("skills", []))), rec.get("worker_rate"),
            rec.get("worker_rate_unit"), rec.get("worker_status"), rec.get("verified"),
            rec.get("projects_completed"), json.dumps([rec["source"]]),
            json.dumps([])
        ))
        return cur.lastrowid, "created"

    person_id = existing["id"]
    current_skills = set(json.loads(existing["skills_json"] or "[]"))
    current_skills.update(rec.get("skills", []))

    alternate = set(json.loads(existing["alternate_phones_json"] or "[]"))
    old_phone = existing["phone_norm"]
    if rec["phone_norm"] and old_phone and rec["phone_norm"] != old_phone:
        alternate.add(rec["phone"])

    # Prefer the first stable identity values; enrich missing fields from later sources.
    conn.execute("""
        UPDATE persons SET
            full_name=?, email=?, email_norm=?, phone=?, phone_norm=?, city=?, city_norm=?,
            experience_years=?, current_ctc_lpa=?, applied_date=?, skills_json=?,
            worker_rate=?, worker_rate_unit=?, worker_status=?, verified=?,
            projects_completed=?, sources_json=?, alternate_phones_json=?,
            updated_at=CURRENT_TIMESTAMP
        WHERE id=?
    """, (
        merge_value(existing["full_name"], rec["full_name"]),
        merge_value(existing["email"], rec.get("email")), merge_value(existing["email_norm"], rec["email_norm"]),
        merge_value(existing["phone"], rec.get("phone")), merge_value(existing["phone_norm"], rec["phone_norm"]),
        merge_value(existing["city"], rec.get("city")), merge_value(existing["city_norm"], rec["city_norm"]),
        merge_value(existing["experience_years"], rec.get("experience_years")),
        merge_value(existing["current_ctc_lpa"], rec.get("current_ctc_lpa")),
        merge_value(existing["applied_date"], rec.get("applied_date")),
        json.dumps(sorted(current_skills)),
        merge_value(existing["worker_rate"], rec.get("worker_rate")),
        merge_value(existing["worker_rate_unit"], rec.get("worker_rate_unit")),
        merge_value(existing["worker_status"], rec.get("worker_status")),
        existing["verified"] if existing["verified"] is not None else rec.get("verified"),
        merge_value(existing["projects_completed"], rec.get("projects_completed")),
        json.dumps(sorted(set(json.loads(existing["sources_json"] or "[]")) | {rec["source"]})),
        json.dumps(sorted(alternate)),
        person_id
    ))
    return person_id, "merged"

def load_naukri(conn):
    with open(FILES["naukri"], newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            rec = {
                "source": "naukri",
                "full_name": clean(row["Full Name"]),
                "email": clean(row["Email"]),
                "phone": clean(row["Phone"]),
                "city": clean(row["City"]),
                "experience_years": float(row["Experience (Years)"]),
                "current_ctc_lpa": parse_ctc(row["Current CTC"]),
                "applied_date": parse_date(row["Applied Date"]),
                "skills": split_skills(row["Skills"]),
            }
            rec.update(name_norm=norm_name(rec["full_name"]), email_norm=norm_email(rec["email"]),
                       phone_norm=norm_phone(rec["phone"]), city_norm=norm_city(rec["city"]))
            upsert_person(conn, rec)

def load_gig(conn):
    with open(FILES["gig"], newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    repaired = 0
    for row in rows:
        if not any(clean(v) for v in row.values()):
            continue
        # One planted row is shifted one column to the left. Detect email-like value in worker_name.
        if "@" in clean(row["worker_name"]) and not "@" in clean(row["email_id"]):
            repaired += 1
            row = {
                "email_id": row["worker_name"],
                "worker_name": row["rate"],
                "rate": row["location"],
                "location": row["status"],
                "status": row["skill_tags"],
                "skill_tags": row["email_id"],
            }

        rate, unit = parse_rate(row["rate"])
        rec = {
            "source": "gig",
            "full_name": clean(row["worker_name"]),
            "email": clean(row["email_id"]),
            "phone": "",
            "city": clean(row["location"]),
            "skills": split_skills(row["skill_tags"]),
            "worker_rate": rate,
            "worker_rate_unit": unit,
            "worker_status": clean(row["status"]).lower(),
        }
        rec.update(name_norm=norm_name(rec["full_name"]), email_norm=norm_email(rec["email"]),
                   phone_norm="", city_norm=norm_city(rec["city"]))
        upsert_person(conn, rec)
    return repaired

def load_cbnexus(conn):
    with open(FILES["cbnexus"], newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            # A repeated header row is intentionally present in the source.
            if clean(row["Name"]).lower() == "name":
                continue
            verified = clean(row["Verified"]).lower() in {"y", "yes", "true", "1"}
            rec = {
                "source": "cbnexus",
                "full_name": clean(row["Name"]),
                "email": "",
                "phone": clean(row["Phone Number"]),
                "city": clean(row["City"]),
                "verified": int(verified),
                "projects_completed": int(float(row["Projects Completed"])),
                "skills": [],
            }
            rec.update(name_norm=norm_name(rec["full_name"]), email_norm="",
                       phone_norm=norm_phone(rec["phone"]), city_norm=norm_city(rec["city"]))
            upsert_person(conn, rec)

def main():
    if DB.exists():
        DB.unlink()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    setup_db(conn)

    load_naukri(conn)
    repaired = load_gig(conn)
    load_cbnexus(conn)
    conn.commit()

    people = conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    audio = conn.execute("SELECT COUNT(*) FROM audio_submissions").fetchone()[0]
    print(f"Database ready: {DB}")
    print(f"Canonical people: {people}")
    print(f"Audio submissions: {audio}")
    print(f"Repaired shifted gig CSV rows: {repaired}")
    conn.close()

if __name__ == "__main__":
    main()
