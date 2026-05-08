# Delegation of Financial and Administrative Powers - Data Management System

## 📋 Overview
This system extracts and structures financial delegation data from the NFSU (National Forensic Sciences University) PDF document into a queryable database, with a management dashboard for tracking utilization and amendments.

**Document**: Delegation of Financial and Administrative Powers 2025 (Amendment dated 16/5/2025)
**Schedules**: II to XX (19 schedules)
**Total Items**: Extract all delegations across all schedules

---

## 🏗️ System Architecture

### 1. **Data Extraction Layer** (`extract_and_structure.py`)
- Uses `pdfplumber` to extract tables from all 54 pages
- Identifies 19 schedules (II to XX)
- Detects amendments (yellow-highlighted items)
- **Automatically handles**:
  - Duplicate detection (same Sr. No across schedules)
  - Version tracking (multiple versions if present)
  - Amendment tracking with dates
  - Authority level parsing

### 2. **Data Storage** (`delegation_powers.db`)
SQLite database with tables:
- **schedules**: All 19 schedules with metadata
- **delegations**: Individual items/services (Sr. No, Item, Description)
- **authority_limits**: Authority types and their delegation levels (Vice Chancellor, Campus Director, etc.)
- **utilization**: Tracks usage/deductions of delegated amounts
- **amendments**: Tracks all changes with dates
- **duplicates**: Logs duplicate entries found across schedules

### 3. **Management Dashboard** (`streamlit_app.py`)
Interactive web interface with 6 views:
1. **Dashboard**: Summary statistics, charts, recently amended items
2. **All Schedules**: Browse schedules and view authority limits
3. **Duplicates**: See duplicate entries detected
4. **Amendments Tracker**: View what changed in latest version (16/5/2025)
5. **Utilization Tracker**: Log usage, track deductions, view history
6. **Search & Filter**: Find specific items across schedules

---

## 📊 Data Schema

### Core Tables

#### **Schedules**
```
schedule_id (e.g., "SCH_II_A")
schedule_name (e.g., "Powers to Appoint")
effective_date (date)
amendment_date (date)
version (text)
```

#### **Delegations** (Main Items)
```
delegation_id (composite: schedule_id + sr_no)
schedule_id (foreign key)
sr_no (Serial Number - unique within schedule)
item_service (Type of power/service)
description (detailed description)
is_amended (boolean - flags if changed in 16/5/2025)
amendment_details (text - what changed)
```

#### **Authority Limits** (Delegation levels)
```
limit_id (unique identifier)
delegation_id (foreign key)
authority_type (e.g., "Vice Chancellor", "Campus Director", "Dean")
power_level (e.g., "Full", "Limited")
amount_limit (e.g., "₹25,000", "Up to Rs 2 Lacs")
extent_of_delegation (full description)
remarks (special conditions)
```

#### **Utilization** (Track usage)
```
usage_id (unique)
delegation_id (which item was used)
authority_type (who used it)
amount_used (₹)
date_used (when)
description (remarks)
created_by (user)
```

#### **Amendments** (Change history)
```
amendment_id (unique)
delegation_id (which item changed)
change_type (text, amount, authority, etc.)
old_value → new_value
effective_date (16/5/2025)
reason (why changed)
```

#### **Duplicates** (Quality checks)
```
duplicate_id (unique)
primary_delegation_id (original)
duplicate_delegation_id (duplicate)
reason (why it's a duplicate)
```

---

## 🚀 Setup Instructions

### Step 1: Install Dependencies
```bash
pip install -r requirements.txt
```

### Step 2: Extract Data from PDF
```bash
python extract_and_structure.py
```
This will:
- Read all 54 pages of the PDF
- Extract all 19 schedules
- Detect and log duplicates
- Create `delegation_powers.db`

**Output**:
```
Extracting tables from PDF...
Found X tables
Processing and storing in database...
Detecting duplicates...
Found Y potential duplicates

=== SUMMARY ===
total_schedules: 19
total_delegations: XXX
total_duplicates: Y
amended_items: Z

Database created: delegation_powers.db
```

### Step 3: Run the Dashboard
```bash
streamlit run streamlit_app.py
```
Opens at `http://localhost:8501`

---

## 📝 Usage Examples

### View All Items in a Schedule
1. Go to **"📅 All Schedules"**
2. Select "Schedule II (Powers to Appoint)"
3. See all Sr. Nos and Items
4. Select any item to view authority limits

### Check Amended Items
1. Go to **"✏️ Amendments Tracker"**
2. See all items changed in 16/5/2025 update
3. Download as CSV for records

### Track Deductions
1. Go to **"💰 Utilization Tracker"**
2. Select an item (e.g., "Power to approve expenditure")
3. Select authority (e.g., "Vice Chancellor")
4. Enter amount spent (e.g., ₹50,000)
5. Add remarks and who created entry
6. Click "Log Utilization"
7. View history and charts below

### Find Duplicates
1. Go to **"🔄 Duplicates"**
2. See which items appear in multiple schedules
3. Reason shows why it's flagged (e.g., "Same Sr. No in different schedules")

### Search Across Schedules
1. Go to **"🔎 Search & Filter"**
2. Search for "Purchase" or "Training"
3. Optionally filter by specific schedules
4. View results with amendments flag

---

## 🔑 Key Features

✅ **Complete PDF Extraction**: All 54 pages, all 19 schedules
✅ **Duplicate Detection**: Automatically finds repeated items across schedules
✅ **Amendment Tracking**: Highlights what changed (16/5/2025)
✅ **Version History**: Stores dates if multiple versions exist
✅ **Utilization Tracking**: Log and deduct amounts per authority/item
✅ **Search & Filter**: Find items by name, schedule, or authority
✅ **Authority Levels**: Captures who can do what (Full/Limited/Amount)
✅ **CSV Export**: Download amendments and other data
✅ **Charts & Analytics**: Visual representation of data

---

## 📚 Identifier Strategy

**Unique Identifier**: `schedule_id + sr_no + schedule_version`

Examples:
- `SCH_II_A_001_v2025_05_16` → Schedule II(A), Item 001, Version from 16/5/2025
- `SCH_III_002_v2025_05_16` → Schedule III, Item 002

This ensures:
- No conflicts within a schedule
- Easy tracking of multiple versions
- Clear linkage to amendments
- Duplicate detection across versions

---

## 🔍 Duplicate Handling

The system automatically detects:
1. **Same Sr. No + Same Item** across different schedules → FLAG as potential duplicate
2. **Same Sr. No + Different Item** → Keep separate (different powers)
3. **Sub-schedules** (e.g., Schedule II(A) vs II(B)) → Treat as separate

Duplicates are logged in `duplicates` table for review. No auto-deletion—manual verification required.

---

## 🐛 Troubleshooting

### PDF not found
- Ensure file path is correct: `d:\GIT\Gupta\Delegation of Financial and Administrative Powers 2025.pdf`
- Check file permissions

### Tables not extracting properly
- Some tables may have complex formatting
- Check extraction logs for page numbers with issues
- Review extracted data in `delegation_powers.db` SQLite browser

### Streamlit app crashes
- Ensure database file exists: `delegation_powers.db`
- Check database integrity: `sqlite3 delegation_powers.db ".tables"`

---

## 📈 Future Enhancements

- [ ] Budget planning module (allocate amounts to each delegation)
- [ ] Approval workflows (multi-level approvals)
- [ ] Role-based access control (RBC)
- [ ] API for programmatic access
- [ ] Automated alerts when amount limits approached
- [ ] PDF report generation
- [ ] Integration with financial systems
- [ ] Audit trail with full history

---

## 📄 File Structure
```
d:\GIT\Gupta\
├── extract_and_structure.py        # PDF extractor
├── streamlit_app.py                # Management dashboard
├── requirements.txt                 # Dependencies
├── README.md                        # This file
├── delegation_powers.db             # SQLite database (created after extraction)
└── Delegation of Financial and Administrative Powers 2025.pdf  # Source PDF
```

---

## 💡 Next Steps

1. **Run extraction**: `python extract_and_structure.py`
2. **View results**: `streamlit run streamlit_app.py`
3. **Start logging utilization**: Go to "Utilization Tracker" and log items as they're used
4. **Monitor amendments**: Refer to "Amendments Tracker" for what changed
5. **Export reports**: Download data as needed for audits

---

## ❓ Questions?

If tables aren't extracting properly or you need different fields captured, let me know:
- Which schedules need special handling?
- What additional fields should be tracked?
- Are there any nested relationships (parent-child delegations)?
