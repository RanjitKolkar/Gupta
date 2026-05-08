"""
Enhanced extraction - captures all fields including numerical amounts
Displays results in structured JSON format for verification
"""

import pdfplumber
import sqlite3
import json
from datetime import datetime
from pathlib import Path
import pandas as pd
import re

class DelegationExtractorV2:
    def __init__(self, pdf_path, db_path="delegation_powers.db"):
        self.pdf_path = pdf_path
        self.db_path = db_path
        self.conn = None
        self.current_date = "2025-05-16"
        self.all_extracted_data = []  # Store for verification
        self.setup_database()

    def setup_database(self):
        """Create database schema"""
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        cursor = self.conn.cursor()

        # Drop existing tables for fresh extraction
        cursor.execute("DROP TABLE IF EXISTS authority_limits")
        cursor.execute("DROP TABLE IF EXISTS delegations")
        cursor.execute("DROP TABLE IF EXISTS schedules")
        cursor.execute("DROP TABLE IF EXISTS amendments")
        cursor.execute("DROP TABLE IF EXISTS duplicates")
        cursor.execute("DROP TABLE IF EXISTS utilization")

        # Schedules table
        cursor.execute('''
            CREATE TABLE schedules (
                schedule_id TEXT PRIMARY KEY,
                schedule_name TEXT NOT NULL,
                schedule_number TEXT,
                effective_date DATE,
                amendment_date DATE,
                version TEXT,
                description TEXT
            )
        ''')

        # Delegations table (main items)
        cursor.execute('''
            CREATE TABLE delegations (
                delegation_id TEXT PRIMARY KEY,
                schedule_id TEXT NOT NULL,
                sr_no TEXT NOT NULL,
                item_service TEXT NOT NULL,
                description TEXT,
                is_amended BOOLEAN DEFAULT 0,
                amendment_details TEXT,
                raw_row_data TEXT,
                FOREIGN KEY (schedule_id) REFERENCES schedules(schedule_id)
            )
        ''')

        # Authority Limits table
        cursor.execute('''
            CREATE TABLE authority_limits (
                limit_id TEXT PRIMARY KEY,
                delegation_id TEXT NOT NULL,
                authority_type TEXT NOT NULL,
                power_level TEXT,
                amount_limit TEXT,
                amount_numeric REAL,
                currency TEXT,
                extent_of_delegation TEXT,
                remarks TEXT,
                FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
            )
        ''')

        # Utilization tracking table
        cursor.execute('''
            CREATE TABLE utilization (
                usage_id TEXT PRIMARY KEY,
                delegation_id TEXT NOT NULL,
                authority_type TEXT,
                amount_used REAL,
                date_used DATE,
                description TEXT,
                created_by TEXT,
                FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
            )
        ''')

        # Amendments log table
        cursor.execute('''
            CREATE TABLE amendments (
                amendment_id TEXT PRIMARY KEY,
                delegation_id TEXT NOT NULL,
                change_type TEXT,
                old_value TEXT,
                new_value TEXT,
                effective_date DATE,
                reason TEXT,
                FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
            )
        ''')

        # Duplicate tracking table
        cursor.execute('''
            CREATE TABLE duplicates (
                duplicate_id TEXT PRIMARY KEY,
                primary_delegation_id TEXT,
                duplicate_delegation_id TEXT,
                reason TEXT,
                FOREIGN KEY (primary_delegation_id) REFERENCES delegations(delegation_id),
                FOREIGN KEY (duplicate_delegation_id) REFERENCES delegations(delegation_id)
            )
        ''')

        self.conn.commit()

    def extract_amount(self, text):
        """Extract numerical amount from text like 'Up to Rs 2 Lacs' """
        if not text:
            return None, None

        # Pattern: number followed by Lacs, Rs, or amount
        patterns = [
            (r'Rs[\.\s]*(\d+(?:[\s,]*\d+)*)\s*(?:Lac|lakh|L)?', 'Rs'),
            (r'₹[\s]*(\d+(?:[\s,]*\d+)*)', '₹'),
            (r'(\d+)\s*(?:Lac|Lakh|L)(?:s)?', 'Lac'),
        ]

        for pattern, currency in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                amount_str = match.group(1).replace(',', '').replace(' ', '')
                try:
                    amount = float(amount_str)
                    # Convert Lacs to regular numbers
                    if currency == 'Lac':
                        amount = amount * 100000
                    return amount, currency
                except:
                    pass

        return None, None

    def parse_row(self, row_data, headers):
        """Parse a single row and extract all fields"""
        parsed = {}
        for i, header in enumerate(headers):
            if i < len(row_data):
                parsed[header] = (row_data[i] or '').strip()
            else:
                parsed[header] = ''
        return parsed

    def extract_tables_from_pdf(self):
        """Extract all tables from PDF with detailed tracking"""
        all_tables = []
        current_schedule = None
        page_count = 0

        print("\n[INFO] Reading PDF...")
        with pdfplumber.open(self.pdf_path) as pdf:
            total_pages = len(pdf.pages)
            print(f"Total pages: {total_pages}")

            for page_num, page in enumerate(pdf.pages, 1):
                text = page.extract_text() or ''

                # Detect schedule headers
                schedule_match = re.search(r'Schedule\s*[-–]\s*([IVX]+|[A-Z]+|\d+\s*\([A-Z]\)|\d+)', text)
                if schedule_match:
                    current_schedule = schedule_match.group(1).strip()

                # Extract tables
                tables = page.extract_tables()
                if tables:
                    for table_idx, table in enumerate(tables):
                        all_tables.append({
                            'page': page_num,
                            'schedule': current_schedule,
                            'table_idx': table_idx,
                            'table_data': table,
                            'page_text': text[:500]  # First 500 chars for context
                        })

                if page_num % 10 == 0:
                    print(f"  [OK] Processed {page_num}/{total_pages} pages")

        print(f"[RESULT] Total tables found: {len(all_tables)}")
        return all_tables

    def process_table(self, table_data, schedule_id, schedule_name, page_num):
        """Process extracted table data and insert into DB"""
        if not table_data or len(table_data) < 2:
            return 0

        headers = [h.strip() if h else 'EMPTY' for h in table_data[0]]
        inserted_count = 0

        for row_idx, row in enumerate(table_data[1:], 1):
            try:
                row_data = self.parse_row(row, headers)

                sr_no = row_data.get('Sr. No', '') or row_data.get('Sr.No', '') or row_data.get('Sr No', '')
                if not sr_no or sr_no == 'EMPTY' or sr_no == '':
                    continue

                item_service = row_data.get('Item/Services', '') or row_data.get('Item / Services', '') or ''

                # Create unique delegation ID
                delegation_id = f"{schedule_id}_{sr_no.replace(' ', '_')}_{page_num}_{row_idx}"

                # Store raw row data as JSON
                raw_row_json = json.dumps(row_data)

                # Insert delegation
                cursor = self.conn.cursor()
                cursor.execute('''
                    INSERT OR REPLACE INTO delegations
                    (delegation_id, schedule_id, sr_no, item_service, raw_row_data)
                    VALUES (?, ?, ?, ?, ?)
                ''', (delegation_id, schedule_id, sr_no, item_service, raw_row_json))

                # Process authority columns and capture amounts
                authority_columns = [col for col in headers if col not in ['Sr. No', 'Sr.No', 'Sr No', 'Item/Services', 'Item / Services', 'Remarks/Conditions', 'Remarks', 'Insertion Deletion Substitution', 'EMPTY']]

                for auth_col in authority_columns:
                    authority_value = row_data.get(auth_col, '')
                    if authority_value:
                        limit_id = f"{delegation_id}_{auth_col.replace(' ', '_')}"

                        # Extract amount if present
                        amount, currency = self.extract_amount(authority_value)

                        cursor.execute('''
                            INSERT OR REPLACE INTO authority_limits
                            (limit_id, delegation_id, authority_type, extent_of_delegation, amount_numeric, currency)
                            VALUES (?, ?, ?, ?, ?, ?)
                        ''', (limit_id, delegation_id, auth_col, authority_value, amount, currency))

                        inserted_count += 1

                self.conn.commit()

                # Store for verification
                self.all_extracted_data.append({
                    'schedule': schedule_id,
                    'schedule_name': schedule_name,
                    'page': page_num,
                    'sr_no': sr_no,
                    'item_service': item_service,
                    'row_data': row_data,
                    'delegation_id': delegation_id
                })

            except Exception as e:
                print(f"⚠️ Error processing row {row_idx}: {str(e)}")
                continue

        return inserted_count

    def process_all_tables(self, tables):
        """Process all extracted tables"""
        total_inserted = 0
        schedules_processed = {}

        for table_info in tables:
            schedule_id = f"SCH_{table_info['schedule']}" if table_info['schedule'] else "UNKNOWN"
            schedule_name = table_info['schedule'] if table_info['schedule'] else "Unknown Schedule"

            # Insert schedule if not exists
            if schedule_id not in schedules_processed:
                cursor = self.conn.cursor()
                cursor.execute('''
                    INSERT OR IGNORE INTO schedules
                    (schedule_id, schedule_name, effective_date, amendment_date)
                    VALUES (?, ?, ?, ?)
                ''', (schedule_id, schedule_name, None, self.current_date))
                self.conn.commit()
                schedules_processed[schedule_id] = True

            # Process table
            inserted = self.process_table(
                table_info['table_data'],
                schedule_id,
                schedule_name,
                table_info['page']
            )
            total_inserted += inserted

        print(f"[RESULT] Total authority limits extracted: {total_inserted}")
        return total_inserted

    def verify_extraction(self):
        """Verify extracted data - show sample with numbers"""
        cursor = self.conn.cursor()

        print("\n" + "="*100)
        print("[DATA VERIFICATION] EXTRACTED DATA WITH NUMERICAL AMOUNTS")
        print("="*100)

        # Show schedules
        cursor.execute("SELECT DISTINCT schedule_id, schedule_name FROM schedules ORDER BY schedule_id")
        schedules = cursor.fetchall()
        print(f"\n[OK] Schedules extracted: {len(schedules)}")
        for sched in schedules:
            cursor.execute("SELECT COUNT(*) FROM delegations WHERE schedule_id = ?", (sched['schedule_id'],))
            count = cursor.fetchone()[0]
            print(f"  -> {sched['schedule_id']}: {sched['schedule_name']} ({count} items)")

        # Show sample items with numbers
        print("\n" + "-"*100)
        print("SAMPLE EXTRACTED ITEMS (with numerical amounts)")
        print("-"*100)

        cursor.execute('''
            SELECT d.schedule_id, d.sr_no, d.item_service, COUNT(al.limit_id) as authority_count
            FROM delegations d
            LEFT JOIN authority_limits al ON d.delegation_id = al.delegation_id
            GROUP BY d.delegation_id
            LIMIT 15
        ''')

        samples = cursor.fetchall()
        for i, item in enumerate(samples, 1):
            print(f"\n[{i}] {item['schedule_id']} | Sr. No: {item['sr_no']}")
            print(f"    Item: {item['item_service']}")
            print(f"    Authority Limits: {item['authority_count']}")

            # Show authority limits with amounts
            cursor.execute('''
                SELECT authority_type, extent_of_delegation, amount_numeric, currency
                FROM authority_limits
                WHERE delegation_id = (SELECT delegation_id FROM delegations WHERE schedule_id = ? AND sr_no = ? LIMIT 1)
            ''', (item['schedule_id'], item['sr_no']))

            limits = cursor.fetchall()
            for limit in limits:
                print(f"      -> {limit['authority_type']}")
                print(f"         Extent: {limit['extent_of_delegation']}")
                if limit['amount_numeric']:
                    print(f"         Amount: {limit['amount_numeric']} {limit['currency']}")

        # Show numerical data statistics
        print("\n" + "-"*100)
        print("NUMERICAL DATA STATISTICS")
        print("-"*100)

        cursor.execute('''
            SELECT COUNT(*) as total_with_amounts,
                   COUNT(DISTINCT currency) as currency_types,
                   MIN(amount_numeric) as min_amount,
                   MAX(amount_numeric) as max_amount
            FROM authority_limits
            WHERE amount_numeric IS NOT NULL
        ''')
        stats = cursor.fetchone()
        print(f"Authority Limits with Amounts: {stats['total_with_amounts']}")
        print(f"Currency Types: {stats['currency_types']}")
        if stats['min_amount']:
            print(f"Amount Range: {stats['min_amount']:,.0f} - {stats['max_amount']:,.0f}")

        # Show currency breakdown
        cursor.execute('''
            SELECT currency, COUNT(*) as count FROM authority_limits
            WHERE amount_numeric IS NOT NULL
            GROUP BY currency
        ''')
        currencies = cursor.fetchall()
        print(f"\nCurrency Breakdown:")
        for curr in currencies:
            print(f"  -> {curr['currency']}: {curr['count']} entries")

        return len(schedules)

    def export_verification_json(self):
        """Export sample data as JSON for inspection"""
        output_file = "extracted_data_verification.json"
        with open(output_file, 'w') as f:
            json.dump(self.all_extracted_data[:50], f, indent=2)  # First 50 items
        print(f"\n[OK] Sample data exported to: {output_file}")

    def close(self):
        """Close database connection"""
        if self.conn:
            self.conn.close()


if __name__ == "__main__":
    pdf_path = r"d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf"

    print("\n[START] STARTING ENHANCED EXTRACTION\n")
    extractor = DelegationExtractorV2(pdf_path)

    # Extract tables
    tables = extractor.extract_tables_from_pdf()

    # Process all tables
    print("\n[PROCESSING] Processing tables...")
    total_inserted = extractor.process_all_tables(tables)

    # Verify extraction
    schedule_count = extractor.verify_extraction()

    # Export sample data
    extractor.export_verification_json()

    # Final summary
    print("\n" + "="*100)
    print("[SUCCESS] EXTRACTION COMPLETE")
    print("="*100)
    print(f"Database: delegation_powers.db")
    print(f"Schedules: {schedule_count}")
    print(f"Authority Limits with amounts: Check verification output above")

    extractor.close()
