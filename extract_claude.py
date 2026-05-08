"""
Claude Vision extractor: sends each PDF page as an image to Claude API
for accurate structured extraction of delegation tables.
"""

import sqlite3, re, json, sys, base64, time, io
import anthropic
from pdf2image import convert_from_path
from PIL import Image

PDF_PATH = r"d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf"
DB_PATH  = r"d:\GIT\Gupta\delegation_powers.db"
MAX_PAGES = None  # Set to an int (e.g. 10) to test on a subset

client = anthropic.Anthropic()

# ── Database ──────────────────────────────────────────────────────────────────

def setup_db(conn):
    conn.executescript("""
        DROP TABLE IF EXISTS authority_limits;
        DROP TABLE IF EXISTS delegations;
        DROP TABLE IF EXISTS schedules;

        CREATE TABLE schedules (
            schedule_id     TEXT PRIMARY KEY,
            schedule_number TEXT,
            schedule_title  TEXT,
            page_detected   INTEGER
        );

        CREATE TABLE delegations (
            delegation_id TEXT PRIMARY KEY,
            schedule_id   TEXT,
            sr_no         TEXT,
            item_service  TEXT,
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

# ── Amount parsing ────────────────────────────────────────────────────────────

AMT_PAT = re.compile(
    r'(?:Rs\.?|INR|₹)\s*([\d,]+(?:\.\d+)?)\s*(Lac|Lakh|Crore|Thousand)?'
    r'|(\d+(?:\.\d+)?)\s*(Lac|Lakh|Crore)\b',
    re.IGNORECASE
)
UNIT_MULT = {"lakh": 100_000, "lac": 100_000, "crore": 10_000_000,
             "thousand": 1_000, "": 1, None: 1}

def parse_amount(text):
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

# ── Image helpers ─────────────────────────────────────────────────────────────

def to_base64_jpeg(pil_img, max_width=2048):
    """Resize if needed and return base64-encoded JPEG."""
    if pil_img.width > max_width:
        ratio = max_width / pil_img.width
        pil_img = pil_img.resize((max_width, int(pil_img.height * ratio)), Image.LANCZOS)
    buf = io.BytesIO()
    pil_img.convert("RGB").save(buf, format="JPEG", quality=92)
    return base64.standard_b64encode(buf.getvalue()).decode("utf-8")

# ── Extraction prompt ─────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You extract structured table data from scanned pages of NFSU's
"Delegation of Financial and Administrative Powers 2025" document.
Always respond with valid JSON only — no prose, no markdown fences."""

USER_PROMPT = """Extract ALL delegation table data from this page.

The tables have columns like:
  Sr.No | Item / Service | Vice Chancellor | Campus Director | Executive Registrar |
  Joint Registrar | Deputy Registrar | Dean | Head of Centre | Head of CoE |
  Librarian | Director | Officer | Remarks

Return EXACTLY this JSON structure (no extra text):
{
  "schedule_name": "I",
  "schedule_title": "Full title of the schedule if visible, else null",
  "rows": [
    {
      "sr_no": "1",
      "item_service": "Full description of the item or service",
      "authority_limits": [
        {"authority_type": "Vice Chancellor",  "delegation_detail": "Full Powers"},
        {"authority_type": "Campus Director",  "delegation_detail": "Up to Rs. 5 Lakhs per occasion"},
        {"authority_type": "Dean",             "delegation_detail": "Up to Rs. 1 Lakh"}
      ]
    }
  ]
}

Rules:
- Include ONLY authority columns that actually appear in this page's table.
- If a cell is blank/dash/nil, omit that authority_limit entry entirely.
- If the page has no table data (cover page, index, etc.), return:
  {"schedule_name": null, "schedule_title": null, "rows": []}
- Capture ALL rows visible — even if the table spans across the page edges.
- For amounts, preserve the full text exactly as written (e.g., "Up to Rs.2.5 Lakh").
"""

# ── Claude API call ───────────────────────────────────────────────────────────

def extract_page(pil_img, page_num):
    """Call Claude Vision and return parsed dict, or None on failure."""
    img_b64 = to_base64_jpeg(pil_img)

    for attempt in range(3):
        try:
            with client.messages.stream(
                model="claude-opus-4-6",
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                messages=[{
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": img_b64,
                            },
                        },
                        {"type": "text", "text": USER_PROMPT},
                    ],
                }],
            ) as stream:
                response = stream.get_final_message()

            text = next((b.text for b in response.content if b.type == "text"), "")

            # Strip any accidental markdown fences
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE)

            return json.loads(text)

        except anthropic.RateLimitError as e:
            wait = int(getattr(e.response, "headers", {}).get("retry-after", "60"))
            print(f"\n  [RATE LIMIT] waiting {wait}s ...", end="")
            time.sleep(wait)
        except json.JSONDecodeError as e:
            print(f"\n  [JSON parse error] page {page_num}: {e}")
            return None
        except Exception as e:
            print(f"\n  [ERROR] page {page_num}: {e}")
            if attempt < 2:
                time.sleep(5)
            else:
                return None

    return None

# ── Save to DB ────────────────────────────────────────────────────────────────

def save_page(data, page_num, conn, schedules_seen):
    if not data or not data.get("rows"):
        return 0

    sched_name  = (data.get("schedule_name") or "").strip()
    sched_title = (data.get("schedule_title") or f"Schedule {sched_name}").strip()

    if sched_name:
        s_id = "SCH_" + re.sub(r"[^A-Za-z0-9]", "_", sched_name).strip("_")
        if s_id not in schedules_seen:
            conn.execute(
                "INSERT OR IGNORE INTO schedules VALUES (?,?,?,?)",
                (s_id, sched_name, sched_title, page_num),
            )
            conn.commit()
            schedules_seen[s_id] = True
    elif schedules_seen:
        s_id = list(schedules_seen.keys())[-1]
    else:
        return 0  # No schedule context yet

    inserted = 0
    for row in data["rows"]:
        sr_no        = str(row.get("sr_no", "")).strip()
        item_service = str(row.get("item_service", "")).strip()
        if not sr_no or not item_service:
            continue

        safe_sr = re.sub(r"[^A-Za-z0-9]", "_", sr_no)
        d_id = f"{s_id}_{safe_sr}_p{page_num}"

        conn.execute(
            "INSERT OR REPLACE INTO delegations VALUES (?,?,?,?)",
            (d_id, s_id, sr_no, item_service),
        )

        for auth in row.get("authority_limits", []):
            auth_type = str(auth.get("authority_type", "")).strip()
            detail    = str(auth.get("delegation_detail", "")).strip()
            if not auth_type or not detail:
                continue
            numeric, amt_text, unit = parse_amount(detail)
            lim_id = f"{d_id}_{re.sub(r'[^A-Za-z0-9]', '_', auth_type)[:20]}"
            conn.execute(
                "INSERT OR REPLACE INTO authority_limits VALUES (?,?,?,?,?,?,?)",
                (lim_id, d_id, auth_type, detail, amt_text, numeric, unit),
            )

        inserted += 1

    conn.commit()
    return inserted

# ── Main ──────────────────────────────────────────────────────────────────────

def run():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    setup_db(conn)

    print("[STEP 1] Converting PDF pages to images (200 dpi)...")
    images = (
        convert_from_path(PDF_PATH, dpi=200, last_page=MAX_PAGES)
        if MAX_PAGES
        else convert_from_path(PDF_PATH, dpi=200)
    )
    total = len(images)
    print(f"         {total} pages loaded.")

    schedules_seen = {}
    total_items    = 0

    print(f"\n[STEP 2] Extracting via Claude Vision ({total} pages)...\n")
    for page_idx, pil_img in enumerate(images, 1):
        print(f"  Page {page_idx:2}/{total} ... ", end="", flush=True)

        data = extract_page(pil_img, page_idx)
        if data is None:
            print("FAILED")
            continue

        n = save_page(data, page_idx, conn, schedules_seen)
        total_items += n

        sched     = data.get("schedule_name") or "—"
        rows_raw  = len(data.get("rows", []))
        print(f"schedule={sched:10} extracted={rows_raw:3} saved={n:3}")

        time.sleep(0.5)  # gentle rate-limit buffer

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM authority_limits")
    total_limits = cur.fetchone()[0]

    print(f"\n[DONE]")
    print(f"  Schedules : {len(schedules_seen)}")
    print(f"  Items     : {total_items}")
    print(f"  Limits    : {total_limits}")
    return conn

# ── Verification display ──────────────────────────────────────────────────────

def display_sample(conn, limit=5):
    c = conn.cursor()
    SEP = "=" * 120

    print(f"\n{SEP}")
    print("  SAMPLE DATA VERIFICATION")
    print(SEP)

    c.execute("SELECT * FROM schedules ORDER BY page_detected")
    schedules = c.fetchall()
    print(f"\n  {'SCHEDULE_ID':25} {'NUMBER':8} {'PAGE':5}  TITLE")
    print("  " + "-" * 80)
    for s in schedules:
        c.execute("SELECT COUNT(*) FROM delegations WHERE schedule_id=?", (s["schedule_id"],))
        n = c.fetchone()[0]
        print(f"  {s['schedule_id']:25} {s['schedule_number']:8} {s['page_detected']:5}  {s['schedule_title']}  [{n} items]")

    print(f"\n  FIRST {limit} DELEGATION ROWS WITH AUTHORITY LIMITS:")
    print("  " + "-" * 100)
    c.execute(
        "SELECT d.delegation_id, d.sr_no, d.item_service, d.schedule_id "
        "FROM delegations d ORDER BY d.delegation_id LIMIT ?",
        (limit,),
    )
    for item in c.fetchall():
        print(f"\n  [{item['schedule_id']}] Sr.{item['sr_no']}  {item['item_service'][:80]}")
        c.execute(
            "SELECT authority_type, delegation_detail, amount_numeric, amount_unit "
            "FROM authority_limits WHERE delegation_id=? ORDER BY limit_id",
            (item["delegation_id"],),
        )
        for lim in c.fetchall():
            amt = f"  => Rs {lim['amount_numeric']:,.0f}" if lim["amount_numeric"] else ""
            print(f"      {lim['authority_type']:30} | {lim['delegation_detail']}{amt}")

    print(f"\n{SEP}")
    print("  AUTHORITY TYPES FOUND")
    print("  " + "-" * 60)
    c.execute(
        "SELECT authority_type, COUNT(*) as n, "
        "SUM(CASE WHEN amount_numeric IS NOT NULL THEN 1 ELSE 0 END) as with_amt, "
        "MAX(amount_numeric) as max_amt "
        "FROM authority_limits GROUP BY authority_type ORDER BY n DESC"
    )
    for r in c.fetchall():
        mx = f"  max=Rs {r['max_amt']:,.0f}" if r["max_amt"] else ""
        print(f"  {r['authority_type']:35} {r['n']:4} entries  ({r['with_amt']} with amounts{mx})")
    print(SEP)


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    conn = run()
    display_sample(conn)
    conn.close()
    print("\n[SAVED] delegation_powers.db")
