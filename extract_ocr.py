"""
OCR-based extraction for scanned PDFs
Uses pdf2image + easyocr to extract structured data
"""

import easyocr
import json
import sqlite3
import re
from pdf2image import convert_from_path
from pathlib import Path

class OCRExtractor:
    def __init__(self, pdf_path, db_path="delegation_powers.db"):
        self.pdf_path = pdf_path
        self.db_path = db_path
        self.conn = None
        self.reader = None
        self.setup_database()
        self.init_ocr()

    def init_ocr(self):
        """Initialize OCR reader"""
        print("[OCR] Initializing OCR engine...")
        self.reader = easyocr.Reader(['en'], gpu=False)
        print("[OCR] Ready")

    def setup_database(self):
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        cursor = self.conn.cursor()

        for table in ['authority_limits', 'delegations', 'schedules']:
            cursor.execute(f"DROP TABLE IF EXISTS {table}")

        cursor.execute('''CREATE TABLE schedules (
            schedule_id TEXT PRIMARY KEY,
            schedule_name TEXT,
            schedule_number TEXT
        )''')

        cursor.execute('''CREATE TABLE delegations (
            delegation_id TEXT PRIMARY KEY,
            schedule_id TEXT,
            sr_no TEXT,
            item_service TEXT,
            FOREIGN KEY (schedule_id) REFERENCES schedules(schedule_id)
        )''')

        cursor.execute('''CREATE TABLE authority_limits (
            limit_id TEXT PRIMARY KEY,
            delegation_id TEXT,
            authority_type TEXT,
            delegation_detail TEXT,
            amount_numeric REAL,
            FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
        )''')

        self.conn.commit()

    def extract_from_pdf(self):
        """Extract text from PDF pages using OCR"""
        print("\n[OCR] Converting PDF to images...")
        images = convert_from_path(self.pdf_path, first_page=1, last_page=54, dpi=200)
        print(f"[OK] Converted {len(images)} pages")

        all_page_text = {}
        print("\n[OCR] Extracting text from pages...")

        for page_idx, image in enumerate(images, 1):
            print(f"  [PAGE {page_idx:2}/54] Extracting...", end=" ", flush=True)

            try:
                # Convert PIL Image to numpy array for easyocr
                import numpy as np
                image_array = np.array(image)
                result = self.reader.readtext(image_array, detail=0)
                text = '\n'.join(result)
                all_page_text[page_idx] = text
                print(f"[OK] {len(text):5} chars")
            except Exception as e:
                print(f"[ERROR] {str(e)[:50]}")
                all_page_text[page_idx] = ""

        return all_page_text

    def extract_amount(self, text):
        """Extract numerical amount"""
        if not text:
            return None

        patterns = [
            (r'(\d+(?:[,\s]\d+)*)\s*(?:Lac|Lakh|L)(?:s)?', 100000),
            (r'Rs[\s\.]*(\d+(?:[,\s]\d+)*)', 1),
            (r'[₹]\s*(\d+(?:[,\s]\d+)*)', 1),
        ]

        for pattern, multiplier in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                try:
                    amount = float(match.group(1).replace(',', '').replace(' ', '')) * multiplier
                    return amount
                except:
                    pass
        return None

    def parse_tables_from_text(self, page_text):
        """Parse table structures from OCR text"""
        lines = page_text.split('\n')
        tables = []
        current_table = []

        for line in lines:
            line = line.strip()
            if not line:
                if current_table:
                    tables.append(current_table)
                    current_table = []
            else:
                # Split by multiple spaces (table columns)
                cells = re.split(r'\s{2,}', line)
                current_table.append(cells)

        if current_table:
            tables.append(current_table)

        return tables

    def process_pages(self, all_page_text):
        """Process extracted text"""
        cursor = self.conn.cursor()
        current_schedule = None
        schedules_added = {}
        item_count = 0
        limit_count = 0

        print("\n[PROCESSING] Analyzing extracted text...")

        all_text = "\n".join(all_page_text.values())

        # Find all schedules
        schedule_pattern = r'Schedule\s*[-–]\s*([IVX]+|[A-Z]+|\d+(?:\s*\([A-Z]\))?)'
        schedules_found = re.finditer(schedule_pattern, all_text)

        for match in schedules_found:
            schedule_name = match.group(1).strip()
            schedule_id = f"SCH_{schedule_name}"

            if schedule_id not in schedules_added:
                cursor.execute('''
                    INSERT OR REPLACE INTO schedules
                    (schedule_id, schedule_name, schedule_number)
                    VALUES (?, ?, ?)
                ''', (schedule_id, f"Schedule {schedule_name}", schedule_name))
                schedules_added[schedule_id] = True

        self.conn.commit()

        # Extract items and limits using pattern matching
        # Pattern: Sr. No followed by item details
        item_pattern = r'(\d+(?:\([a-z]\))?)\s+(.+?)(?=\d+(?:\([a-z]\))?|$)'

        # Find sections with "Sr. No" header
        sections = re.split(r'Sr\.\s*No', all_text)

        for section_idx, section in enumerate(sections[1:]):  # Skip first split before first Sr. No
            lines = section.split('\n')[:100]  # Limit lines per section
            section_text = '\n'.join(lines)

            # Try to extract Sr. No and Item
            items = re.finditer(r'^\s*(\d+(?:\([a-z]\))?)\s+(.{10,100}?)$', section_text, re.MULTILINE)

            for item_match in items:
                sr_no = item_match.group(1).strip()
                item_service = item_match.group(2).strip()

                if sr_no and item_service and len(item_service) > 5:
                    # Create delegation (assign to first schedule for now)
                    schedule_id = list(schedules_added.keys())[0] if schedules_added else "SCH_UNKNOWN"
                    delegation_id = f"{schedule_id}_{sr_no.replace(' ', '_')}"

                    cursor.execute('''
                        INSERT OR IGNORE INTO delegations
                        (delegation_id, schedule_id, sr_no, item_service)
                        VALUES (?, ?, ?, ?)
                    ''', (delegation_id, schedule_id, sr_no, item_service))
                    item_count += 1

                    # Extract amounts from the section
                    amounts = re.findall(r'(?:Up to|Full|Limited)?\s*(?:Rs|₹)?\s*[\d,\s]+(?:Lac|Lakh)?', section_text)
                    for idx, amount_text in enumerate(amounts[:3]):  # Max 3 authorities
                        amount = self.extract_amount(amount_text)
                        limit_id = f"{delegation_id}_auth_{idx}"
                        cursor.execute('''
                            INSERT OR REPLACE INTO authority_limits
                            (limit_id, delegation_id, authority_type, delegation_detail, amount_numeric)
                            VALUES (?, ?, ?, ?, ?)
                        ''', (limit_id, delegation_id, f"Authority_{idx}", amount_text, amount))
                        limit_count += 1

        self.conn.commit()
        print(f"[OK] Processed: {len(schedules_added)} schedules, {item_count} items, {limit_count} limits")
        return len(schedules_added), item_count, limit_count

    def display_results(self):
        """Display results"""
        cursor = self.conn.cursor()

        print("\n" + "="*120)
        print("[RESULTS] DATA EXTRACTION SUMMARY")
        print("="*120)

        cursor.execute("SELECT COUNT(*) as cnt FROM schedules")
        print(f"\n[1] SCHEDULES: {cursor.fetchone()['cnt']}")

        cursor.execute("SELECT COUNT(*) as cnt FROM delegations")
        print(f"[2] DELEGATIONS: {cursor.fetchone()['cnt']}")

        cursor.execute("SELECT COUNT(*) as cnt FROM authority_limits")
        print(f"[3] AUTHORITY LIMITS: {cursor.fetchone()['cnt']}")

        cursor.execute("""
            SELECT COUNT(*) as cnt,
                   COUNT(CASE WHEN amount_numeric IS NOT NULL THEN 1 END) as with_amounts
            FROM authority_limits
        """)
        result = cursor.fetchone()
        print(f"\n[4] NUMERICAL AMOUNTS: {result['with_amounts']}/{result['cnt']} extracted")

        # Sample
        print("\n" + "-"*120)
        print("[SAMPLE] First 5 items:")
        print("-"*120)

        cursor.execute("""
            SELECT * FROM delegations LIMIT 5
        """)

        for row in cursor.fetchall():
            print(f"\nSr. No: {row['sr_no']} | Item: {row['item_service'][:60]}")
            cursor.execute("SELECT * FROM authority_limits WHERE delegation_id = ?", (row['delegation_id'],))
            for limit in cursor.fetchall():
                print(f"  >> {limit['delegation_detail']} | Amount: {limit['amount_numeric']}")

        print("\n" + "="*120)


if __name__ == "__main__":
    print("\n[START] OCR-BASED PDF EXTRACTION")
    extractor = OCRExtractor(r"d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf")

    print("\n[STEP 1] Converting PDF...")
    all_page_text = extractor.extract_from_pdf()

    print("\n[STEP 2] Processing...")
    sched_cnt, item_cnt, limit_cnt = extractor.process_pages(all_page_text)

    extractor.display_results()
    extractor.conn.close()

    print("\n[SUCCESS] Database created: delegation_powers.db")
