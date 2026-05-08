"""
Delegation of Financial & Administrative Powers 2025 — Viewer
Shows all schedule tables as pivot tables (authority types as columns)
with Excel export.
"""

import streamlit as st
import sqlite3
import pandas as pd
from io import BytesIO
import re

DB_PATH = r"d:\GIT\Gupta\delegation_powers.db"

st.set_page_config(
    page_title="NFSU – Delegation Powers 2025",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── helpers ───────────────────────────────────────────────────────────────────

@st.cache_resource
def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def load_schedules():
    conn = get_conn()
    return pd.read_sql_query(
        "SELECT * FROM schedules ORDER BY page_detected", conn
    )


def load_schedule_flat(schedule_id: str) -> pd.DataFrame:
    """Return a wide DataFrame: sr_no, item_service, [authority_type cols...]"""
    conn = get_conn()

    delegations = pd.read_sql_query(
        "SELECT delegation_id, sr_no, item_service "
        "FROM delegations WHERE schedule_id = ? ORDER BY delegation_id",
        conn, params=(schedule_id,)
    )
    if delegations.empty:
        return delegations

    ids = tuple(delegations["delegation_id"].tolist())
    placeholder = ",".join("?" * len(ids))
    limits = pd.read_sql_query(
        f"SELECT delegation_id, authority_type, delegation_detail "
        f"FROM authority_limits WHERE delegation_id IN ({placeholder})",
        conn, params=ids
    )

    if limits.empty:
        delegations.drop(columns=["delegation_id"], inplace=True)
        return delegations

    # Pivot: rows = delegation_id, cols = authority_type
    pivot = (
        limits
        .pivot_table(
            index="delegation_id",
            columns="authority_type",
            values="delegation_detail",
            aggfunc=lambda x: "\n".join(str(v) for v in x if v),
        )
        .reset_index()
    )
    pivot.columns.name = None

    df = delegations.merge(pivot, on="delegation_id", how="left")
    df.drop(columns=["delegation_id"], inplace=True)
    df.rename(columns={"sr_no": "Sr.No", "item_service": "Item / Service"}, inplace=True)
    df = df.fillna("—")
    return df


def to_excel(schedule_dfs: dict) -> bytes:
    """Build a multi-sheet Excel workbook. Returns bytes."""
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side, GradientFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        st.error("Install openpyxl: `pip install openpyxl`")
        return b""

    wb = openpyxl.Workbook()
    wb.remove(wb.active)          # remove default blank sheet

    HEADER_FILL  = PatternFill("solid", fgColor="1F4E79")
    HEADER_FONT  = Font(bold=True, color="FFFFFF", size=10)
    TITLE_FILL   = PatternFill("solid", fgColor="2E74B5")
    TITLE_FONT   = Font(bold=True, color="FFFFFF", size=11)
    ALT_FILL     = PatternFill("solid", fgColor="EBF3FB")
    BORDER_SIDE  = Side(style="thin", color="B0C4DE")
    CELL_BORDER  = Border(
        left=BORDER_SIDE, right=BORDER_SIDE,
        top=BORDER_SIDE,  bottom=BORDER_SIDE,
    )
    WRAP = Alignment(wrap_text=True, vertical="top")

    for sheet_name, (title, df) in schedule_dfs.items():
        safe_name = re.sub(r"[\\/*?\[\]:]", "_", sheet_name)[:31]
        ws = wb.create_sheet(title=safe_name)

        # Title row
        ws.merge_cells(start_row=1, start_column=1,
                       end_row=1, end_column=len(df.columns))
        title_cell = ws.cell(row=1, column=1, value=title)
        title_cell.font   = TITLE_FONT
        title_cell.fill   = TITLE_FILL
        title_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 30

        # Header row
        for col_idx, col_name in enumerate(df.columns, start=1):
            cell = ws.cell(row=2, column=col_idx, value=col_name)
            cell.font   = HEADER_FONT
            cell.fill   = HEADER_FILL
            cell.border = CELL_BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[2].height = 28

        # Data rows
        for row_idx, row in enumerate(df.itertuples(index=False), start=3):
            fill = ALT_FILL if (row_idx % 2 == 0) else None
            for col_idx, value in enumerate(row, start=1):
                cell = ws.cell(row=row_idx, column=col_idx,
                               value="" if value == "—" else str(value))
                cell.border    = CELL_BORDER
                cell.alignment = WRAP
                if fill:
                    cell.fill = fill

        # Column widths
        for col_idx, col_name in enumerate(df.columns, start=1):
            letter = get_column_letter(col_idx)
            if col_name == "Sr.No":
                ws.column_dimensions[letter].width = 8
            elif col_name == "Item / Service":
                ws.column_dimensions[letter].width = 45
            else:
                ws.column_dimensions[letter].width = 28

        ws.freeze_panes = "C3"  # freeze sr_no + item cols

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── sidebar ───────────────────────────────────────────────────────────────────

st.sidebar.title("NFSU Delegation Powers")
st.sidebar.markdown("**2025 (Amendment 16/5/2025)**")
st.sidebar.divider()

schedules_df = load_schedules()

if schedules_df.empty:
    st.warning("Database is empty. Run `extract_claude.py` first.")
    st.stop()

view = st.sidebar.radio(
    "View",
    ["📋 All Schedules", "🔎 Search", "📊 Stats"],
    label_visibility="collapsed",
)

# ── All Schedules view ────────────────────────────────────────────────────────

if view == "📋 All Schedules":
    st.title("Delegation of Financial & Administrative Powers 2025")

    # Build all schedule DataFrames for export
    all_dfs = {}
    for _, row in schedules_df.iterrows():
        df = load_schedule_flat(row["schedule_id"])
        sheet_name = f"Sch {row['schedule_number']}"
        all_dfs[sheet_name] = (row["schedule_title"], df)

    # Excel download at top
    if st.button("⬇️ Download ALL schedules as Excel"):
        data = to_excel(all_dfs)
        st.download_button(
            label="📥 Click to save Excel file",
            data=data,
            file_name="NFSU_Delegation_Powers_2025.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    st.divider()

    # One expander per schedule
    for _, srow in schedules_df.iterrows():
        sid    = srow["schedule_id"]
        title  = srow["schedule_title"]
        number = srow["schedule_number"]
        page   = srow["page_detected"]

        with st.expander(f"**Schedule {number}** — {title}  _(first seen p.{page})_", expanded=True):
            df = load_schedule_flat(sid)

            if df.empty:
                st.info("No rows extracted for this schedule.")
                continue

            authority_cols = [c for c in df.columns if c not in ("Sr.No", "Item / Service")]
            n_items   = len(df)
            n_filled  = df[authority_cols].apply(lambda c: (c != "—").sum()).sum() if authority_cols else 0

            col1, col2, col3 = st.columns(3)
            col1.metric("Items", n_items)
            col2.metric("Authority columns", len(authority_cols))
            col3.metric("Filled limit cells", int(n_filled))

            # Highlight authority columns
            def style_df(df):
                styles = pd.DataFrame("", index=df.index, columns=df.columns)
                for col in authority_cols:
                    if col in styles.columns:
                        styles[col] = styles[col].where(
                            df[col] == "—", "background-color: #eef7ee"
                        )
                return styles

            st.dataframe(
                df.style.apply(style_df, axis=None),
                use_container_width=True,
                height=min(600, 80 + 45 * n_items),
                column_config={
                    "Sr.No":          st.column_config.TextColumn("Sr.No", width=70),
                    "Item / Service": st.column_config.TextColumn("Item / Service", width=360),
                    **{
                        col: st.column_config.TextColumn(col, width=220)
                        for col in authority_cols
                    },
                },
            )

            # Per-schedule Excel download
            sheet_key = f"Sch {number}"
            xls = to_excel({sheet_key: (title, df)})
            st.download_button(
                label=f"⬇️ Download Schedule {number} as Excel",
                data=xls,
                file_name=f"NFSU_Schedule_{number.replace(' ', '_')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"dl_{sid}",
            )


# ── Search view ───────────────────────────────────────────────────────────────

elif view == "🔎 Search":
    st.title("Search Delegation Powers")

    query = st.text_input(
        "Search across all items and authority details",
        placeholder="e.g. 'purchase', 'Vice Chancellor', '5 Lakh'",
    )
    authority_filter = st.multiselect(
        "Filter by authority type",
        options=sorted(
            pd.read_sql_query(
                "SELECT DISTINCT authority_type FROM authority_limits", get_conn()
            )["authority_type"].dropna().tolist()
        ),
    )

    if query or authority_filter:
        conn = get_conn()
        sql = """
            SELECT s.schedule_number, s.schedule_title,
                   d.sr_no, d.item_service,
                   al.authority_type, al.delegation_detail, al.amount_numeric, al.amount_unit
            FROM authority_limits al
            JOIN delegations d  ON al.delegation_id = d.delegation_id
            JOIN schedules   s  ON d.schedule_id    = s.schedule_id
            WHERE 1=1
        """
        params = []
        if query:
            sql += " AND (d.item_service LIKE ? OR al.delegation_detail LIKE ? OR d.sr_no LIKE ?)"
            params += [f"%{query}%", f"%{query}%", f"%{query}%"]
        if authority_filter:
            placeholders = ",".join("?" * len(authority_filter))
            sql += f" AND al.authority_type IN ({placeholders})"
            params += authority_filter
        sql += " ORDER BY s.page_detected, d.delegation_id, al.authority_type"

        results = pd.read_sql_query(sql, conn, params=params)
        results.columns = ["Schedule", "Schedule Title", "Sr.No", "Item / Service",
                           "Authority", "Delegation Detail", "Amount (Rs)", "Unit"]
        results["Amount (Rs)"] = results["Amount (Rs)"].apply(
            lambda x: f"{x:,.0f}" if pd.notna(x) and x else ""
        )

        st.write(f"**{len(results)} matching rows**")
        st.dataframe(results, use_container_width=True, height=600)

        if len(results) > 0:
            csv = results.to_csv(index=False).encode("utf-8")
            st.download_button("⬇️ Download search results as CSV", csv,
                               "search_results.csv", "text/csv")


# ── Stats view ────────────────────────────────────────────────────────────────

elif view == "📊 Stats":
    st.title("Database Statistics")
    conn = get_conn()

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Schedules",
                pd.read_sql_query("SELECT COUNT(*) c FROM schedules", conn)["c"][0])
    col2.metric("Items",
                pd.read_sql_query("SELECT COUNT(*) c FROM delegations", conn)["c"][0])
    col3.metric("Authority limit rows",
                pd.read_sql_query("SELECT COUNT(*) c FROM authority_limits", conn)["c"][0])
    col4.metric("With parsed amounts",
                pd.read_sql_query(
                    "SELECT COUNT(*) c FROM authority_limits WHERE amount_numeric IS NOT NULL",
                    conn)["c"][0])

    st.divider()

    st.subheader("Items per Schedule")
    chart = pd.read_sql_query("""
        SELECT s.schedule_number || ' – ' || SUBSTR(s.schedule_title,1,40) AS label,
               COUNT(d.delegation_id) AS items
        FROM schedules s LEFT JOIN delegations d ON s.schedule_id = d.schedule_id
        GROUP BY s.schedule_id ORDER BY s.page_detected
    """, conn)
    st.bar_chart(chart.set_index("label"))

    st.subheader("Top Authority Types by Entry Count")
    auth_stats = pd.read_sql_query("""
        SELECT authority_type,
               COUNT(*) AS entries,
               SUM(CASE WHEN amount_numeric IS NOT NULL THEN 1 ELSE 0 END) AS with_amount,
               MAX(amount_numeric) AS max_amount_rs
        FROM authority_limits
        GROUP BY authority_type
        ORDER BY entries DESC
        LIMIT 20
    """, conn)
    auth_stats["max_amount_rs"] = auth_stats["max_amount_rs"].apply(
        lambda x: f"₹ {x:,.0f}" if pd.notna(x) and x else "—"
    )
    st.dataframe(auth_stats, use_container_width=True)

st.sidebar.divider()
st.sidebar.caption("DB: delegation_powers.db")
