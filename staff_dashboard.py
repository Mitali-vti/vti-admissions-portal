import base64
import io
from pathlib import Path
import re
import urllib.parse
import openpyxl
import pandas as pd
import streamlit as st
from dropbox_sync import (
    download_bytes_from_dropbox,
    get_secret,
    list_student_files,
    upload_bytes_to_dropbox,
)

BASE_DIR = Path(__file__).resolve().parent
LOGO_PATH = BASE_DIR / "vti_logo.png"
DROPBOX_EXCEL_PATH = "/extracted_data.xlsx"

st.set_page_config(
    page_title="VTI Staff Admissions Dashboard",
    page_icon="📋",
    layout="wide",
)


def get_logo_html() -> str:
    if LOGO_PATH.exists():
        b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode("utf-8")
        return f'<img src="data:image/png;base64,{b64}" alt="Vocational Training Institute" style="height: 80px; width: auto; display: block;">'
    return "<strong style='color:#0F2C59;font-size:1.1rem;'>Vocational Training Institute</strong>"


logo_img_html = get_logo_html()

st.markdown(
    f"""
    <style>
    .vti-header {{
        background: linear-gradient(135deg, #0F2C59 0%, #2B1E4A 100%);
        padding: 1.2rem 1.8rem;
        border-radius: 10px;
        border-bottom: 5px solid #E69D00;
        color: #FFFFFF;
        margin-bottom: 1.5rem;
        display: flex;
        align-items: center;
        gap: 1.5rem;
        flex-wrap: wrap;
    }}
    .vti-logo-box {{
        background-color: #FFFFFF;
        padding: 0.5rem 0.85rem;
        border-radius: 8px;
        box-shadow: 0 2px 6px rgba(0,0,0,0.2);
    }}
    .vti-title-area h1 {{
        color: #FFFFFF !important;
        font-size: 1.5rem !important;
        margin: 0 !important;
    }}
    .vti-title-area p {{
        color: #FCD34D !important;
        font-size: 0.92rem !important;
        margin: 0.2rem 0 0 0 !important;
    }}
    </style>

    <div class="vti-header">
        <div class="vti-logo-box">{logo_img_html}</div>
        <div class="vti-title-area">
            <h1>Staff Admissions & Enrolment Dashboard (Cloud)</h1>
            <p>Review Applications • Dispatch Offer Letters • Verify $1,500 Deposit • Issue CoE</p>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)
if "staff_authenticated" not in st.session_state:
    st.session_state.staff_authenticated = False

if not st.session_state.staff_authenticated:
    st.subheader("🔒 Authorized VTI Staff Login")
    pwd = st.text_input("Enter Staff Access Password:", type="password")
    if st.button("Log In"):
        if pwd == get_secret("STAFF_PASSWORD", "VTI2026"):
            st.session_state.staff_authenticated = True
            st.rerun()
        else:
            st.error("Incorrect staff password.")
    st.stop()


def sanitize_folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "Unidentified_Student"


def load_students_from_dropbox() -> list[dict]:
    excel_bytes = download_bytes_from_dropbox(DROPBOX_EXCEL_PATH)
    if not excel_bytes:
        return []
    wb = openpyxl.load_workbook(io.BytesIO(excel_bytes), data_only=True)
    ws = wb.active
    headers = [str(ws.cell(row=1, column=c).value or "").strip() for c in range(1, ws.max_column + 1)]
    rows = []
    for r in range(2, ws.max_row + 1):
        record = {"_excel_row": r}
        for c_idx, h in enumerate(headers, start=1):
            if h:
                val = ws.cell(row=r, column=c_idx).value
                record[h] = str(val).strip() if val is not None else ""
        if any(v for k, v in record.items() if k != "_excel_row"):
            rows.append(record)
    return rows


def update_status_in_dropbox(excel_row: int, new_status: str, notes_append: str = ""):
    excel_bytes = download_bytes_from_dropbox(DROPBOX_EXCEL_PATH)
    if not excel_bytes:
        return
    wb = openpyxl.load_workbook(io.BytesIO(excel_bytes))
    ws = wb.active
    col_map = {str(ws.cell(row=1, column=c).value or "").strip(): c for c in range(1, ws.max_column + 1)}

    if "Application Status" not in col_map:
        next_col = ws.max_column + 1
        ws.cell(row=1, column=next_col, value="Application Status")
        col_map["Application Status"] = next_col

    status_cell = ws.cell(row=excel_row, column=col_map["Application Status"])
    status_cell.value = new_status
    status_cell.number_format = "@"

    if notes_append and "Confidence Notes" in col_map:
        notes_cell = ws.cell(row=excel_row, column=col_map["Confidence Notes"])
        existing = str(notes_cell.value or "").strip()
        notes_cell.value = f"{existing} | {notes_append}".strip(" |")

    out = io.BytesIO()
    wb.save(out)
    upload_bytes_to_dropbox(out.getvalue(), DROPBOX_EXCEL_PATH)


def build_mailto_link(to_email: str, subject: str, body: str) -> str:
    params = urllib.parse.urlencode({"subject": subject, "body": body}, quote_via=urllib.parse.quote)
    return f"mailto:{to_email}?{params}"
col_top1, col_top2 = st.columns([4, 1])
with col_top1:
    st.subheader("All Student Applications (Live from Dropbox)")
with col_top2:
    if st.button("🔄 Refresh Dropbox"):
        st.rerun()

students = load_students_from_dropbox()

if not students:
    st.info("No student records found in Dropbox (`extracted_data.xlsx`) yet.")
    st.stop()

df = pd.DataFrame(students).drop(columns=["_excel_row"], errors="ignore")
st.dataframe(df, use_container_width=True, hide_index=True)

st.divider()
st.subheader("Process Individual Student Application")

student_labels = [
    f"{s.get('Full Name', 'Unknown')} — {s.get('Passport Number', 'No Passport')} [{s.get('Application Status', 'New')}]"
    for s in students
]
selected_idx = st.selectbox("Select Student to Review:", range(len(students)), format_func=lambda i: student_labels[i])
student = students[selected_idx]

s_name = student.get("Full Name", "Student")
s_email = student.get("Email", "")
s_course = student.get("Course Or Program", "your selected course")
s_status = student.get("Application Status", "New Application / Docs Received")
excel_row = student["_excel_row"]

col_info, col_docs = st.columns([1.2, 1])

with col_info:
    st.markdown(f"### {s_name}")
    st.write(f"**Current Status:** `{s_status}`")
    st.write(f"**Email:** {s_email or 'Not provided'} | **Phone:** {student.get('Phone Number', 'N/A')}")
    st.write(f"**Passport:** {student.get('Passport Number', 'N/A')} | **USI:** {student.get('Usi', 'N/A')}")
    st.write(f"**Course:** {s_course} | **Intake:** {student.get('Intake Date', 'N/A')}")
    st.write(f"**Scanner Notes:** {student.get('Confidence Notes', 'Clear')}")

with col_docs:
    st.markdown("### Cloud Documents (Dropbox)")
    folder_name = sanitize_folder_name(s_name)
    dbx_files = list_student_files(folder_name)
    if dbx_files:
        for fname in dbx_files:
            file_data = download_bytes_from_dropbox(f"/processed_docs/{folder_name}/{fname}")
            if file_data:
                st.download_button(
                    label=f"📄 {fname}",
                    data=file_data,
                    file_name=fname,
                    key=f"dl_{excel_row}_{fname}",
                )
    else:
        st.caption(f"No files in Dropbox `/processed_docs/{folder_name}` yet.")

st.divider()
st.markdown("### Admissions Workflow Actions")

c1, c2, c3, c4 = st.columns(4)

with c1:
    missing_detail = st.text_input("Missing items:", placeholder="e.g., Passport, IELTS", key=f"miss_{excel_row}")
    if st.button("⚠️ Request Missing Docs", key=f"btn_miss_{excel_row}"):
        update_status_in_dropbox(excel_row, "Missing Documents Requested", f"Missing: {missing_detail}")
        st.success("Updated in Dropbox!")
        if s_email:
            subj = f"Action Required: Missing Documents for VTI Application ({s_name})"
            body = f"Dear {s_name},\n\nThank you for applying to Vocational Training Institute (RTO 41111 | CRICOS 03487C).\n\nPlease upload the following missing document(s) via our Student Admissions Portal:\n- {missing_detail or 'Supporting academic/identity documents'}\n\nKind regards,\nAdmissions Team\nVocational Training Institute"
            st.link_button(f"📧 Open Email to {s_email}", build_mailto_link(s_email, subj, body))

with c2:
    if st.button("✅ Approve & Send Offer", key=f"btn_offer_{excel_row}"):
        update_status_in_dropbox(excel_row, "Offer & Fee Letter Sent")
        st.success("Updated in Dropbox!")
        if s_email:
            subj = f"Letter of Offer & Fee Agreement — Vocational Training Institute ({s_name})"
            body = f"Dear {s_name},\n\nCongratulations! Your application for {s_course} at Vocational Training Institute (RTO 41111 | CRICOS 03487C) has been approved.\n\nPlease find attached your Letter of Offer, Student Fee Agreement, and $1,500 Deposit Payment Instructions.\n\nNext Steps:\n1. Sign the Offer & Fee Agreement.\n2. Transfer the $1,500 initial deposit.\n3. Upload both the signed agreement and your $1,500 payment receipt on our Existing Student Portal.\n\nKind regards,\nAdmissions Team\nVocational Training Institute"
            st.link_button("📧 Send Offer & Fee Letter Email", build_mailto_link(s_email, subj, body))

with c3:
    issue_detail = st.text_input("Deposit/form issue:", placeholder="e.g., Receipt blurry", key=f"iss_{excel_row}")
    if st.button("🔄 Deposit / Form Issue", key=f"btn_iss_{excel_row}"):
        update_status_in_dropbox(excel_row, "Deposit / Signed Offer Issue", f"Issue: {issue_detail}")
        st.warning("Updated in Dropbox!")
        if s_email:
            subj = f"Action Required: $1,500 Deposit / Signed Offer Clarification ({s_name})"
            body = f"Dear {s_name},\n\nWe received your recent upload, however we require clarification before issuing your CoE:\n- {issue_detail or 'Please re-upload a clear copy of your signed Offer Agreement and $1,500 deposit receipt.'}\n\nPlease re-upload via our Existing Student Portal.\n\nKind regards,\nAdmissions Team\nVocational Training Institute"
            st.link_button("📧 Email Student", build_mailto_link(s_email, subj, body))

with c4:
    coe_ref = st.text_input("PRISMS CoE Code:", placeholder="e.g., A1B2C3D4", key=f"coe_{excel_row}")
    if st.button("🎓 Verify Deposit & Issue CoE", key=f"btn_coe_{excel_row}"):
        update_status_in_dropbox(excel_row, "CoE Issued - Enrolment Complete", f"CoE: {coe_ref}")
        st.balloons()
        st.success("CoE Status Saved in Dropbox!")
        if s_email:
            subj = f"Confirmation of Enrolment (CoE) Issued — Vocational Training Institute ({s_name})"
            body = f"Dear {s_name},\n\nWe have verified your signed Offer Agreement and $1,500 deposit payment.\n\nYour Confirmation of Enrolment (CoE{f' #{coe_ref}' if coe_ref else ''}) for {s_course} at Vocational Training Institute (RTO 41111 | CRICOS 03487C) has been issued and is attached.\n\nWelcome to VTI!\n\nKind regards,\nAdmissions Team\nVocational Training Institute"
            st.link_button("📧 Email CoE to Student", build_mailto_link(s_email, subj, body))
