"""
Advanced extraction using text parsing to handle complex PDF tables
"""

import pdfplumber
import sqlite3
import json
import re
from pathlib import Path

class AdvancedExtractor:
    def __init__(self, pdf_path, db_path="delegation_powers.db"):
        self.pdf_path = pdf_path
        self.db_path = db_path
        self.conn = None
        self.setup_database()

    def setup_database(self):
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        cursor = self.conn.cursor()

        # Drop and recreate
        for table in ['authority_limits', 'delegations', 'schedules']:
            cursor.execute(f"DROP TABLE IF EXISTS {table}")

        cursor.execute('''CREATE TABLE schedules (
            schedule_id TEXT PRIMARY KEY,
            schedule_name TEXT,
            schedule_number TEXT,
            page_start INT,
            page_end INT
        )''')

        cursor.execute('''CREATE TABLE delegations (
            delegation_id TEXT PRIMARY KEY,
            schedule_id TEXT,
            sr_no TEXT,
            item_service TEXT,
            raw_text TEXT,
            FOREIGN KEY (schedule_id) REFERENCES schedules(schedule_id)
        )''')

        cursor.execute('''CREATE TABLE authority_limits (
            limit_id TEXT PRIMARY KEY,
            delegation_id TEXT,
            authority_type TEXT,
            delegation_detail TEXT,
            amount_text TEXT,
            amount_numeric REAL,
            FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
        )''')

        self.conn.commit()

    def extract_text_tables(self):
        """Extract tables using text parsing"""
        all_data = []
        current_schedule = None
        schedule_start_page = None

        print("\n[EXTRACTION] Analyzing PDF text structure...")
        with pdfplumber.open(self.pdf_path) as pdf:
            for page_idx, page in enumerate(pdf.pages, 1):
                text = page.extract_text()
                if not text:
                    continue

                # Check for schedule header
                schedule_match = re.search(r'Schedule\s*[-–]\s*([IVX]+|[A-Z]+|\d+(?:\s*\([A-Z]\))?)', text)
                if schedule_match:
                    if current_schedule:
                        all_data[-1]['page_end'] = page_idx - 1
                    current_schedule = schedule_match.group(1).strip()
                    schedule_start_page = page_idx
                    all_data.append({
                        'type': 'schedule_header',
                        'schedule': current_schedule,
                        'page': page_idx,
                        'page_start': page_idx,
                        'page_end': page_idx
                    })

                # Extract table data using pdfplumber's table detection
                try:
                    tables = page.extract_tables()
                    if tables:
                        for table_idx, table in enumerate(tables):
                            if table and len(table) > 1:
                                all_data.append({
                                    'type': 'table',
                                    'schedule': current_schedule,
                                    'page': page_idx,
                                    'table_data': table
                                })
                except:
                    pass

                if page_idx % 10 == 0:
                    print(f"  [PROGRESS] Scanned {page_idx}/54 pages")

        return all_data

    def parse_table(self, table_data):
        """Parse a single table"""
        if not table_data or len(table_data) < 2:
            return []

        # Get headers (first row)
        headers = [str(h).strip() if h else 'UNKNOWN' for h in table_data[0]]

        # Clean up headers
        headers = [h for h in headers if h not in ['UNKNOWN', '', None]]

        rows = []
        for row_idx, row in enumerate(table_data[1:]):
            row_data = {}
            for col_idx, header in enumerate(headers):
                if col_idx < len(row):
                    cell_value = str(row[col_idx]).strip() if row[col_idx] else ''
                    row_data[header] = cell_value

            # Check if row has Sr. No (identifier)
            sr_no = None
            for key in ['Sr. No', 'Sr.No', 'Sr No', 'Sr No.']:
                if key in row_data and row_data[key]:
                    sr_no = row_data[key]
                    break

            if sr_no:
                rows.append({'sr_no': sr_no, 'data': row_data, 'headers': headers})

        return rows

    def extract_amount(self, text):
        """Extract numerical value from amount text"""
        if not text:
            return None

        # Match patterns like "Up to ₹ 2 Lacs", "Rs 25000", "₹5 Lakh"
        patterns = [
            (r'(\d+(?:[,\s]\d+)*)\s*(?:Lac|Lakh|L)(?:s)?', 100000),  # Lacs/Lakhs
            (r'Rs[\s\.]*(\d+(?:[,\s]\d+)*)', 1),
            (r'₹[\s]*(\d+(?:[,\s]\d+)*)', 1),
        ]

        for pattern, multiplier in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                amount_str = match.group(1).replace(',', '').replace(' ', '')
                try:
                    amount = float(amount_str) * multiplier
                    return amount
                except:
                    pass
        return None

    def process_data(self, all_data):
        """Process extracted data"""
        cursor = self.conn.cursor()
        schedules_added = {}
        item_count = 0
        limit_count = 0

        for item in all_data:
            if item['type'] == 'schedule_header':
                schedule_id = f"SCH_{item['schedule']}"
                if schedule_id not in schedules_added:
                    cursor.execute('''
                        INSERT OR REPLACE INTO schedules
                        (schedule_id, schedule_name, schedule_number, page_start, page_end)
                        VALUES (?, ?, ?, ?, ?)
                    ''', (schedule_id, f"Schedule {item['schedule']}", item['schedule'],
                          item['page_start'], item['page_end']))
                    schedules_added[schedule_id] = True

            elif item['type'] == 'table' and item['schedule']:
                schedule_id = f"SCH_{item['schedule']}"

                # Parse table
                rows = self.parse_table(item['table_data'])

                for row_info in rows:
                    sr_no = row_info['sr_no']
                    row_data = row_info['data']
                    headers = row_info['headers']

                    # Get item/service description
                    item_service = row_data.get('Item/Services', '') or row_data.get('Item / Services', '') or ''

                    # Create delegation
                    delegation_id = f"{schedule_id}_{sr_no.replace(' ', '_')}_{item['page']}"

                    cursor.execute('''
                        INSERT OR REPLACE INTO delegations
                        (delegation_id, schedule_id, sr_no, item_service)
                        VALUES (?, ?, ?, ?)
                    ''', (delegation_id, schedule_id, sr_no, item_service))
                    item_count += 1

                    # Extract authority columns
                    skip_cols = {'Sr. No', 'Sr.No', 'Sr No', 'Item/Services', 'Item / Services',
                                'Remarks', 'Remarks/Conditions', 'Insertion', 'Deletion', 'Substitution'}

                    for header in headers:
                        if header not in skip_cols and header not in row_data:
                            continue

                        cell_value = row_data.get(header, '')
                        if cell_value and header not in skip_cols:
                            limit_id = f"{delegation_id}_{header.replace(' ', '_')}"
                            amount = self.extract_amount(cell_value)

                            cursor.execute('''
                                INSERT OR REPLACE INTO authority_limits
                                (limit_id, delegation_id, authority_type, delegation_detail,
                                 amount_text, amount_numeric)
                                VALUES (?, ?, ?, ?, ?, ?)
                            ''', (limit_id, delegation_id, header, cell_value, cell_value, amount))
                            limit_count += 1

        self.conn.commit()
        return schedules_added, item_count, limit_count

    def display_results(self):
        """Display extracted data"""
        cursor = self.conn.cursor()

        print("\n" + "="*120)
        print("[RESULTS] DATA EXTRACTION SUMMARY")
        print("="*120)

        # Schedules
        cursor.execute("SELECT COUNT(*) as cnt FROM schedules")
        schedule_count = cursor.fetchone()['cnt']
        print(f"\n[1] SCHEDULES: {schedule_count} schedules found")

        cursor.execute("SELECT schedule_id, schedule_number, page_start, page_end FROM schedules ORDER BY page_start")
        for sched in cursor.fetchall():
            cursor.execute("SELECT COUNT(*) as cnt FROM delegations WHERE schedule_id = ?", (sched['schedule_id'],))
            item_cnt = cursor.fetchone()['cnt']
            print(f"    -> {sched['schedule_id']:15} | Schedule {sched['schedule_number']:10} | Pages {sched['page_start']:2}-{sched['page_end']:2} | {item_cnt:3} items")

        # Delegations
        cursor.execute("SELECT COUNT(*) as cnt FROM delegations")
        delegation_count = cursor.fetchone()['cnt']
        print(f"\n[2] DELEGATIONS (Items): {delegation_count} total items")

        # Authority Limits
        cursor.execute("SELECT COUNT(*) as cnt FROM authority_limits")
        limit_count = cursor.fetchone()['cnt']
        print(f"\n[3] AUTHORITY LIMITS: {limit_count} total limit entries")

        # Amounts extracted
        cursor.execute("""
            SELECT COUNT(*) as cnt,
                   COUNT(CASE WHEN amount_numeric IS NOT NULL THEN 1 END) as with_amounts
            FROM authority_limits
        """)
        result = cursor.fetchone()
        print(f"\n[4] NUMERICAL AMOUNTS:")
        print(f"    -> Total entries: {result['cnt']}")
        print(f"    -> Entries with extracted amounts: {result['with_amounts']}")

        cursor.execute("""
            SELECT amount_numeric FROM authority_limits
            WHERE amount_numeric IS NOT NULL
            ORDER BY amount_numeric ASC LIMIT 1
        """)
        min_amt = cursor.fetchone()
        if min_amt:
            cursor.execute("""
                SELECT amount_numeric FROM authority_limits
                WHERE amount_numeric IS NOT NULL
                ORDER BY amount_numeric DESC LIMIT 1
            """)
            max_amt = cursor.fetchone()
            print(f"    -> Amount Range: {min_amt['amount_numeric']:,.0f} - {max_amt['amount_numeric']:,.0f}")

        # Sample data
        print("\n" + "-"*120)
        print("[SAMPLE DATA] Showing first 10 items with details:")
        print("-"*120)

        cursor.execute("""
            SELECT d.delegation_id, d.schedule_id, d.sr_no, d.item_service, COUNT(al.limit_id) as limit_cnt
            FROM delegations d
            LEFT JOIN authority_limits al ON d.delegation_id = al.delegation_id
            GROUP BY d.delegation_id
            LIMIT 10
        """)

        for idx, row in enumerate(cursor.fetchall(), 1):
            print(f"\n[ITEM {idx}] {row['schedule_id']} | Sr. No: {row['sr_no']}")
            print(f"         Item: {row['item_service']}")
            print(f"         Authority Levels: {row['limit_cnt']}")

            # Show details
            cursor.execute("""
                SELECT authority_type, delegation_detail, amount_numeric
                FROM authority_limits
                WHERE delegation_id = ?
                LIMIT 5
            """, (row['delegation_id'],))

            for limit in cursor.fetchall():
                print(f"           >> {limit['authority_type']:25} | {limit['delegation_detail'][:40]:40}", end="")
                if limit['amount_numeric']:
                    print(f" | Amount: {limit['amount_numeric']:,.0f}", end="")
                print()

        print("\n" + "="*120)


if __name__ == "__main__":
    print("\n[START] ADVANCED PDF EXTRACTION")
    extractor = AdvancedExtractor(r"d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf")

    print("\n[STEP 1] Extracting data...")
    all_data = extractor.extract_text_tables()
    print(f"[OK] Found {len(all_data)} data items (schedules + tables)")

    print("\n[STEP 2] Processing data...")
    schedules, items, limits = extractor.process_data(all_data)
    print(f"[OK] Processed: {len(schedules)} schedules, {items} items, {limits} limits")

    print("\n[STEP 3] Displaying results...")
    extractor.display_results()

    extractor.conn.close()
    print("\n[SUCCESS] Database saved: delegation_powers.db")
