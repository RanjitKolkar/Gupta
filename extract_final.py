"""
Final extractor: handles rotated scanned PDF, extracts all schedule tables
with full field capture including numerical amounts
"""

import sqlite3, re, json, sys
import numpy as np
from pathlib import Path
from pdf2image import convert_from_path
import pytesseract
from PIL import Image, ImageFilter, ImageEnhance

PDF_PATH = r"d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf"
DB_PATH  = r"d:\GIT\Gupta\delegation_powers.db"

# ─── Authority column keywords seen in the schedules ───────────────────────
AUTHORITY_KEYWORDS = [
    "Vice Chancellor",
    "Campus Director",
    "Executive Registrar",
    "Dean",
    "Head of Centre",
    "Head of CoE",
    "Librarian",
    "Director",
    "Joint Registrar",
    "Deputy Registrar",
    "Officer",
]

# ─── Database ───────────────────────────────────────────────────────────────

def setup_db(conn):
    c = conn.cursor()
    c.executescript("""
        DROP TABLE IF EXISTS authority_limits;
        DROP TABLE IF EXISTS delegations;
        DROP TABLE IF EXISTS schedules;

        CREATE TABLE schedules (
            schedule_id   TEXT PRIMARY KEY,
            schedule_number TEXT,
            schedule_title  TEXT,
            page_detected   INTEGER
        );

        CREATE TABLE delegations (
            delegation_id  TEXT PRIMARY KEY,
            schedule_id    TEXT,
            sr_no          TEXT,
            item_service   TEXT,
            FOREIGN KEY (schedule_id) REFERENCES schedules(schedule_id)
        );

        CREATE TABLE authority_limits (
            limit_id          TEXT PRIMARY KEY,
            delegation_id     TEXT,
            authority_type    TEXT,
            delegation_detail TEXT,
            amount_text       TEXT,
            amount_numeric    REAL,
            amount_unit       TEXT,
            FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
        );
    """)
    conn.commit()

# ─── OCR helpers ────────────────────────────────────────────────────────────

def best_rotation(pil_img):
    """Return image rotated to readable orientation (tries 0 and 180)."""
    best, best_rot = 0, 0
    gray = pil_img.convert("L")
    for angle in (0, 90, 180, 270):
        rotated = gray.rotate(angle, expand=True)
        txt = pytesseract.image_to_string(rotated, config="--psm 6")
        # Score by useful keywords
        score = sum(txt.count(k) for k in ["Schedule", "Sr", "Vice", "Campus", "Power", "Rs", "Lakh"])
        if score > best:
            best, best_rot = score, angle
    return best_rot

def ocr_page(pil_img, angle):
    """OCR a page at a given rotation angle."""
    gray    = pil_img.convert("L")
    rotated = gray.rotate(angle, expand=True)
    # Slight sharpen improves OCR on scanned docs
    rotated = rotated.filter(ImageFilter.SHARPEN)
    return pytesseract.image_to_string(rotated, config="--psm 6 --oem 3")

def tsv_page(pil_img, angle):
    """Return word-level bounding boxes (tsv) for spatial table reconstruction."""
    gray    = pil_img.convert("L")
    rotated = gray.rotate(angle, expand=True)
    rotated = rotated.filter(ImageFilter.SHARPEN)
    return pytesseract.image_to_data(rotated, config="--psm 6 --oem 3",
                                     output_type=pytesseract.Output.DICT)

# ─── Schedule detection ──────────────────────────────────────────────────────

SCHED_PAT = re.compile(
    r'Schedule\s*[-\u2013\u2014]\s*([IVX]+(?:\s*\([A-Z]\))?|[A-Z]+\s*\([A-Z]\)|[A-Z]+|\d+(?:\s*\([A-Z]\))?)',
    re.IGNORECASE
)

def detect_schedule(text):
    m = SCHED_PAT.search(text)
    if m:
        return m.group(1).strip()
    return None

# ─── Amount parsing ──────────────────────────────────────────────────────────

AMT_PAT = re.compile(
    r'(?:Rs\.?|INR|₹)\s*([\d,]+(?:\.\d+)?)\s*(Lac|Lakh|Crore|Thousand)?'
    r'|(\d+(?:\.\d+)?)\s*(Lac|Lakh|Crore)\b',
    re.IGNORECASE
)
UNIT_MULT = {"lakh": 100_000, "lac": 100_000, "crore": 10_000_000,
             "thousand": 1_000, "": 1, None: 1}

def parse_amount(text):
    """Return (amount_numeric, amount_text, unit) or (None, text, None)."""
    if not text:
        return None, text, None
    m = AMT_PAT.search(text)
    if not m:
        return None, text, None
    val_str = (m.group(1) or m.group(3) or "0").replace(",", "")
    unit    = (m.group(2) or m.group(4) or "").lower().strip()
    mult    = UNIT_MULT.get(unit, 1)
    try:
        val = float(val_str) * mult
        return val, text.strip(), unit or "Rs"
    except ValueError:
        return None, text.strip(), None

# ─── Table reconstruction from TSV ──────────────────────────────────────────

def reconstruct_table_rows(tsv):
    """
    Group words by row (using top coordinate) then column (left coordinate).
    Returns list of {"row_top": int, "cols": [(left, word), ...]}
    """
    rows_dict = {}
    for i, word in enumerate(tsv["text"]):
        if int(tsv["conf"][i]) < 20 or not word.strip():
            continue
        top  = int(tsv["top"][i])
        left = int(tsv["left"][i])
        # Snap row to nearest 10px bucket
        row_bucket = (top // 10) * 10
        rows_dict.setdefault(row_bucket, []).append((left, word))
    # Sort each row by left position
    rows = []
    for top in sorted(rows_dict):
        row_words = sorted(rows_dict[top], key=lambda x: x[0])
        rows.append({"row_top": top, "words": row_words})
    return rows

def words_to_line(words):
    return " ".join(w for _, w in words)

# ─── Main parsing logic ───────────────────────────────────────────────────────

def parse_schedule_block(lines, schedule_id, page_num, conn):
    """
    Very best-effort parser.
    Lines = list of text lines from the OCR'd page.
    Looks for patterns:
        Sr No | Item/Service | ViceChancellor | Campus Director | ... | Remarks
    Returns count of rows inserted.
    """
    cursor = conn.cursor()
    inserted = 0

    # Find column header row
    header_idx = None
    header_lower_keywords = {"sr", "item", "service", "vice", "campus", "director",
                              "registrar", "dean", "librarian", "extent", "authority"}

    for i, line in enumerate(lines):
        lower = line.lower()
        hits = sum(1 for kw in header_lower_keywords if kw in lower)
        if hits >= 2:
            header_idx = i
            break

    # Identify authority columns from header
    authority_cols = []
    if header_idx is not None:
        header_line = lines[header_idx]
        for kw in AUTHORITY_KEYWORDS:
            if kw.lower() in header_line.lower():
                authority_cols.append(kw)

    # Parse rows that start with a serial number
    SR_START = re.compile(r'^\s*(\d+(?:\([a-zA-Z]\))?[A-Za-z]?)\s+(.*)')

    current_sr   = None
    current_item = []

    def flush(sr, item_lines, auth_fields):
        nonlocal inserted
        if not sr:
            return
        item_text = " ".join(item_lines).strip()
        if not item_text:
            return
        d_id = f"{schedule_id}_{sr.replace(' ','_').replace('/','_')}_{page_num}"
        cursor.execute(
            "INSERT OR REPLACE INTO delegations (delegation_id, schedule_id, sr_no, item_service) VALUES (?,?,?,?)",
            (d_id, schedule_id, sr, item_text)
        )
        # Insert authority limits
        for auth_type, detail in auth_fields:
            numeric, amt_text, unit = parse_amount(detail)
            lim_id = f"{d_id}_{auth_type.replace(' ','_')[:20]}"
            cursor.execute(
                "INSERT OR REPLACE INTO authority_limits "
                "(limit_id, delegation_id, authority_type, delegation_detail, amount_text, amount_numeric, amount_unit) "
                "VALUES (?,?,?,?,?,?,?)",
                (lim_id, d_id, auth_type, detail, amt_text, numeric, unit)
            )
        conn.commit()
        inserted += 1

    auth_fields_current = []

    for i, line in enumerate(lines):
        m = SR_START.match(line)
        if m:
            flush(current_sr, current_item, auth_fields_current)
            current_sr    = m.group(1)
            current_item  = [m.group(2).strip()] if m.group(2).strip() else []
            # Try to pull authority values from same line (tab/multi-space split)
            auth_fields_current = []
            parts = re.split(r'\s{3,}', line)
            if len(parts) > 2:
                for col_idx, part in enumerate(parts[2:]):
                    auth_label = authority_cols[col_idx] if col_idx < len(authority_cols) else f"Authority_{col_idx+1}"
                    auth_fields_current.append((auth_label, part.strip()))
        else:
            if current_sr is not None:
                # Continuation line — accumulate item text or authority values
                parts = re.split(r'\s{3,}', line.strip())
                if len(parts) > 1:
                    for col_idx, part in enumerate(parts[1:]):
                        auth_label = authority_cols[col_idx] if col_idx < len(authority_cols) else f"Authority_{col_idx+1}"
                        auth_fields_current.append((auth_label, part.strip()))
                elif line.strip():
                    current_item.append(line.strip())

    flush(current_sr, current_item, auth_fields_current)
    return inserted

# ─── Full pipeline ────────────────────────────────────────────────────────────

def run():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    setup_db(conn)

    MAX_PAGES = 10  # Set to None to process all pages
    print("[STEP 1] Converting PDF to images (300 dpi)...")
    images = convert_from_path(PDF_PATH, dpi=300, last_page=MAX_PAGES) if MAX_PAGES else convert_from_path(PDF_PATH, dpi=300)
    print(f"         {len(images)} pages loaded (capped at {MAX_PAGES or 'all'}).")

    # Detect rotation from first table page (page 4 known to be 180)
    print("[STEP 2] Detecting page orientation (sample pages 3-6)...")
    rotation_cache = {}
    for probe_idx in [3, 4, 5]:
        angle = best_rotation(images[probe_idx])
        rotation_cache[probe_idx] = angle
        print(f"         Page {probe_idx+1}: rotation = {angle} deg")
    dominant_angle = max(set(rotation_cache.values()), key=list(rotation_cache.values()).count)
    print(f"         Using {dominant_angle} degrees for all pages.")

    cursor = conn.cursor()
    schedules_seen = {}
    current_schedule_id = None
    total_items = 0
    total_limits = 0

    total_pages = len(images)
    print(f"\n[STEP 3] OCR + parse {total_pages} pages...")
    for page_idx, pil_img in enumerate(images, 1):
        sys.stdout.write(f"  Page {page_idx:2}/{total_pages} ... ")
        sys.stdout.flush()

        try:
            text = ocr_page(pil_img, dominant_angle)
        except Exception as e:
            print(f"OCR error: {e}")
            continue

        # Detect schedule
        sched_num = detect_schedule(text)
        if sched_num:
            s_id = f"SCH_{sched_num.replace(' ','_').replace('(','').replace(')','')}"
            if s_id not in schedules_seen:
                cursor.execute(
                    "INSERT OR IGNORE INTO schedules (schedule_id, schedule_number, schedule_title, page_detected) VALUES (?,?,?,?)",
                    (s_id, sched_num, f"Schedule {sched_num}", page_idx)
                )
                conn.commit()
                schedules_seen[s_id] = True
            current_schedule_id = s_id

        if current_schedule_id:
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            n = parse_schedule_block(lines, current_schedule_id, page_idx, conn)
            total_items += n
            cursor.execute("SELECT COUNT(*) as cnt FROM authority_limits")
            total_limits = cursor.fetchone()["cnt"]
            print(f"sched={current_schedule_id:18} items_this_page={n:3}")
        else:
            print("(no schedule detected)")

    print(f"\n[DONE] Schedules: {len(schedules_seen)} | Items: {total_items} | Limits: {total_limits}")
    return conn

# ─── Verification display ─────────────────────────────────────────────────────

def display_verification(conn):
    c = conn.cursor()
    SEP = "=" * 130

    print(f"\n{SEP}")
    print("  STRUCTURED DATA VERIFICATION  — All Schedules, All Fields, All Amounts")
    print(SEP)

    # 1. Schedule summary
    c.execute("SELECT schedule_id, schedule_number, schedule_title, page_detected FROM schedules ORDER BY page_detected")
    schedules = c.fetchall()
    print(f"\n{'SCHEDULE':30} {'NUMBER':12} {'PAGE':5} {'ITEMS':6}")
    print("-" * 60)
    for s in schedules:
        c.execute("SELECT COUNT(*) as n FROM delegations WHERE schedule_id=?", (s["schedule_id"],))
        n = c.fetchone()["n"]
        print(f"{s['schedule_id']:30} {s['schedule_number']:12} {s['page_detected']:5} {n:6}")

    # 2. Full detail per schedule
    for s in schedules:
        print(f"\n{'─'*130}")
        print(f"  SCHEDULE: {s['schedule_title']}  (ID={s['schedule_id']}, first seen p.{s['page_detected']})")
        print(f"{'─'*130}")
        print(f"  {'SR_NO':<10} {'ITEM / SERVICE':<50} {'AUTHORITY TYPE':<28} {'AMOUNT (Rs)':<15} {'DELEGATION DETAIL'}")
        print(f"  {'-'*9} {'-'*49} {'-'*27} {'-'*14} {'-'*40}")

        c.execute(
            "SELECT delegation_id, sr_no, item_service FROM delegations WHERE schedule_id=? ORDER BY sr_no",
            (s["schedule_id"],)
        )
        items = c.fetchall()
        for item in items:
            c.execute(
                "SELECT authority_type, delegation_detail, amount_numeric, amount_unit "
                "FROM authority_limits WHERE delegation_id=? ORDER BY limit_id",
                (item["delegation_id"],)
            )
            limits = c.fetchall()
            first = True
            if limits:
                for lim in limits:
                    amt_str = f"{lim['amount_numeric']:>15,.0f} {lim['amount_unit'] or '':5}" if lim["amount_numeric"] else f"{'—':>15}      "
                    item_col = item["item_service"][:49] if first else ""
                    sr_col   = item["sr_no"] if first else ""
                    print(f"  {sr_col:<10} {item_col:<50} {(lim['authority_type'] or ''):<28} {amt_str} {(lim['delegation_detail'] or '')[:55]}")
                    first = False
            else:
                print(f"  {item['sr_no']:<10} {item['item_service'][:49]:<50} {'—':<28} {'—':>15}       —")

    # 3. Amounts summary
    print(f"\n{SEP}")
    print("  NUMERICAL AMOUNTS SUMMARY")
    print(f"{'─'*80}")
    c.execute("""
        SELECT authority_type, COUNT(*) as n,
               SUM(CASE WHEN amount_numeric IS NOT NULL THEN 1 ELSE 0 END) as with_amt,
               MIN(amount_numeric) as min_amt,
               MAX(amount_numeric) as max_amt
        FROM authority_limits
        GROUP BY authority_type
        ORDER BY n DESC
        LIMIT 20
    """)
    print(f"  {'AUTHORITY TYPE':<30} {'ENTRIES':>8} {'WITH AMT':>9} {'MIN (Rs)':>18} {'MAX (Rs)':>18}")
    print(f"  {'-'*29} {'-'*8} {'-'*9} {'-'*18} {'-'*18}")
    for r in c.fetchall():
        mn = f"{r['min_amt']:>18,.0f}" if r["min_amt"] else f"{'—':>18}"
        mx = f"{r['max_amt']:>18,.0f}" if r["max_amt"] else f"{'—':>18}"
        print(f"  {r['authority_type']:<30} {r['n']:>8} {r['with_amt']:>9} {mn} {mx}")

    c.execute("SELECT COUNT(*) as n FROM authority_limits WHERE amount_numeric IS NOT NULL")
    cnt = c.fetchone()["n"]
    c.execute("SELECT COUNT(*) as n FROM authority_limits")
    tot = c.fetchone()["n"]
    print(f"\n  Total limits: {tot} | With numeric amount: {cnt}")
    print(SEP)


if __name__ == "__main__":
    import sys, io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    conn = run()
    display_verification(conn)
    conn.close()
    print("\n[SAVED] delegation_powers.db")
