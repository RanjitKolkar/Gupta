"""
Extract and structure Delegation of Financial and Administrative Powers PDF
Handles multiple schedules, versions, and amendments
"""

import pdfplumber
import sqlite3
import json
from datetime import datetime
from pathlib import Path
import pandas as pd
import re

class DelegationExtractor:
    def __init__(self, pdf_path, db_path="delegation_powers.db"):
        self.pdf_path = pdf_path
        self.db_path = db_path
        self.conn = None
        self.current_date = "2025-05-16"  # From document
        self.setup_database()

    def setup_database(self):
        """Create database schema"""
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        cursor = self.conn.cursor()

        # Schedules table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS schedules (
                schedule_id TEXT PRIMARY KEY,
                schedule_name TEXT NOT NULL,
                effective_date DATE,
                amendment_date DATE,
                version TEXT,
                description TEXT
            )
        ''')

        # Delegations table (main items)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS delegations (
                delegation_id TEXT PRIMARY KEY,
                schedule_id TEXT NOT NULL,
                sr_no TEXT NOT NULL,
                item_service TEXT NOT NULL,
                description TEXT,
                is_amended BOOLEAN DEFAULT 0,
                amendment_details TEXT,
                FOREIGN KEY (schedule_id) REFERENCES schedules(schedule_id)
            )
        ''')

        # Authority Limits table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS authority_limits (
                limit_id TEXT PRIMARY KEY,
                delegation_id TEXT NOT NULL,
                authority_type TEXT NOT NULL,
                power_level TEXT,
                amount_limit TEXT,
                extent_of_delegation TEXT,
                remarks TEXT,
                FOREIGN KEY (delegation_id) REFERENCES delegations(delegation_id)
            )
        ''')

        # Utilization tracking table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS utilization (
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
            CREATE TABLE IF NOT EXISTS amendments (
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
            CREATE TABLE IF NOT EXISTS duplicates (
                duplicate_id TEXT PRIMARY KEY,
                primary_delegation_id TEXT,
                duplicate_delegation_id TEXT,
                reason TEXT,
                FOREIGN KEY (primary_delegation_id) REFERENCES delegations(delegation_id),
                FOREIGN KEY (duplicate_delegation_id) REFERENCES delegations(delegation_id)
            )
        ''')

        self.conn.commit()

    def extract_tables_from_pdf(self):
        """Extract all tables from PDF"""
        all_tables = []
        schedule_info = {}

        with pdfplumber.open(self.pdf_path) as pdf:
            for page_num, page in enumerate(pdf.pages, 1):
                # Check for schedule headers
                text = page.extract_text()

                # Find schedule info
                schedule_match = re.search(r'Schedule\s*[-–]\s*([A-Z]+|[IVX]+|[0-9]+)', text)
                if schedule_match:
                    current_schedule = schedule_match.group(1)

                # Extract tables
                tables = page.extract_tables()
                if tables:
                    for table_idx, table in enumerate(tables):
                        all_tables.append({
                            'page': page_num,
                            'schedule': current_schedule if 'current_schedule' in locals() else 'Unknown',
                            'table_data': table
                        })

        return all_tables

    def process_table(self, table_data, schedule_id):
        """Process extracted table data and insert into DB"""
        if not table_data or len(table_data) < 2:
            return

        # First row is header
        headers = [h.strip() if h else '' for h in table_data[0]]

        # Process data rows
        for row_idx, row in enumerate(table_data[1:], 1):
            row_data = {headers[i]: (row[i].strip() if row[i] else '') for i in range(len(headers))}

            sr_no = row_data.get('Sr. No', '')
            if not sr_no:
                continue

            # Create unique delegation ID
            delegation_id = f"{schedule_id}_{sr_no}_{row_idx}"

            # Insert delegation
            cursor = self.conn.cursor()
            is_amended = 1 if any('yellow' in str(row) for row in row) else 0

            cursor.execute('''
                INSERT OR REPLACE INTO delegations
                (delegation_id, schedule_id, sr_no, item_service, is_amended)
                VALUES (?, ?, ?, ?, ?)
            ''', (delegation_id, schedule_id, sr_no, row_data.get('Item/Services', ''), is_amended))

            # Insert authority limits
            authority_columns = [col for col in headers if col not in ['Sr. No', 'Item/Services', 'Remarks']]
            for auth_col in authority_columns:
                authority_value = row_data.get(auth_col, '')
                if authority_value:
                    limit_id = f"{delegation_id}_{auth_col}"
                    cursor.execute('''
                        INSERT OR REPLACE INTO authority_limits
                        (limit_id, delegation_id, authority_type, extent_of_delegation)
                        VALUES (?, ?, ?, ?)
                    ''', (limit_id, delegation_id, auth_col, authority_value))

            self.conn.commit()

    def detect_duplicates(self):
        """Detect duplicate entries across schedules"""
        cursor = self.conn.cursor()

        # Find delegations with same Sr. No in different schedules
        cursor.execute('''
            SELECT d1.delegation_id, d2.delegation_id, d1.schedule_id, d2.schedule_id, d1.sr_no
            FROM delegations d1, delegations d2
            WHERE d1.schedule_id != d2.schedule_id
            AND d1.sr_no = d2.sr_no
            AND d1.item_service = d2.item_service
            AND d1.delegation_id < d2.delegation_id
        ''')

        duplicates = cursor.fetchall()
        for dup in duplicates:
            dup_id = f"dup_{dup[0]}_{dup[1]}"
            cursor.execute('''
                INSERT INTO duplicates (duplicate_id, primary_delegation_id, duplicate_delegation_id, reason)
                VALUES (?, ?, ?, ?)
            ''', (dup_id, dup[0], dup[1], f"Same Sr. No ({dup[4]}) in different schedules: {dup[2]} vs {dup[3]}"))

        self.conn.commit()
        return len(duplicates)

    def get_summary(self):
        """Get summary statistics"""
        cursor = self.conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM schedules")
        schedule_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM delegations")
        delegation_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM duplicates")
        duplicate_count = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM delegations WHERE is_amended = 1")
        amended_count = cursor.fetchone()[0]

        return {
            'total_schedules': schedule_count,
            'total_delegations': delegation_count,
            'total_duplicates': duplicate_count,
            'amended_items': amended_count
        }

    def close(self):
        """Close database connection"""
        if self.conn:
            self.conn.close()


if __name__ == "__main__":
    pdf_path = r"d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf"

    extractor = DelegationExtractor(pdf_path)

    print("Extracting tables from PDF...")
    tables = extractor.extract_tables_from_pdf()
    print(f"Found {len(tables)} tables")

    # Process tables
    print("Processing and storing in database...")
    for table_info in tables:
        schedule_id = f"SCH_{table_info['schedule']}"
        extractor.process_table(table_info['table_data'], schedule_id)

    # Detect duplicates
    print("Detecting duplicates...")
    dup_count = extractor.detect_duplicates()
    print(f"Found {dup_count} potential duplicates")

    # Summary
    summary = extractor.get_summary()
    print("\n=== SUMMARY ===")
    for key, value in summary.items():
        print(f"{key}: {value}")

    extractor.close()
    print("\nDatabase created: delegation_powers.db")
