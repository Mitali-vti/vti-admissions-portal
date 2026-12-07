from email.message import EmailMessage
import io
import os
from pathlib import Path
import re
import smtplib
import tempfile
import dropbox
from google import genai
from google.genai import types
import pandas as pd
import streamlit as st
from dropbox_utils import (
    LEGACY_STUDENT_DIR,
    PROCESSED_DIR,
    download_bytes,
    ensure_folder,
    get_all_students,
    get_dbx,
    list_student_files,
    sanitize_name,
    update_student_status,
    upsert_student_record,
)
from schema import DocumentData

st.set_page_config(
    page_title="VTI Staff Admissions & Enrolment Dashboard",
    page_icon="📋",
    layout="wide",
)

# Password Protection
STAFF_PW = st.secrets.get("STAFF_PASSWORD", "VTI2026")
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.title("🔒 VTI Staff Admissions Dashboard")
    pw_input = st.text_input("Enter Staff Password:", type="password")
    if st.button("Login", type="primary"):
        if pw_input == STAFF_PW:
            st.session_state.authenticated = True
            st.rerun()
        else:
            st.error("Incorrect password.")
    st.stop()


def send_workflow_email(to_email: str, subject: str, body: str) -> tuple[bool, str]:
    smtp_host = st.secrets.get("SMTP_HOST", "")
    smtp_port = int(st.secrets.get("SMTP_PORT", 587))
    smtp_user = st.secrets.get("SMTP_USER", "")
    smtp_pass = st.secrets.get("SMTP_PASSWORD", "")

    if not smtp_host or not smtp_user or not smtp_pass:
        return False, "SMTP credentials not configured in Secrets (status updated in Excel)."

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = to_email
    msg.set_content(body)

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return True, f"Email sent to {to_email}"
    except Exception as e:
        return False, f"Email error: {e}"
def extract_legacy_file(file_bytes: bytes, filename: str) -> DocumentData:
    api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    client = genai.Client(api_key=api_key) if api_key else genai.Client()
    suffix = Path(filename).suffix.lower() or ".pdf"

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(file_bytes)
        tmp_path = tmp.name

    try:
        for model_name in ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]:
            uploaded_ref = None
            try:
                uploaded_ref = client.files.upload(file=tmp_path)
                res = client.models.generate_content(
                    model=model_name,
                    contents=[
                        uploaded_ref,
                        "Extract student details from this VTI student document. Preserve leading zeros.",
                    ],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=DocumentData,
                        temperature=0.1,
                    ),
                )
                return DocumentData.model_validate_json(res.text)
            except Exception:
                continue
            finally:
                if uploaded_ref:
                    try:
                        client.files.delete(name=uploaded_ref.name)
                    except Exception:
                        pass
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    return DocumentData(document_type="Legacy Import", full_name="Unknown")


def run_silent_bulk_import(source_root: str, default_campus: str):
    dbx = get_dbx()
    ensure_folder(dbx, PROCESSED_DIR)

    try:
        top_entries = dbx.files_list_folder(source_root).entries
    except dropbox.exceptions.ApiError as e:
        st.error(f"Could not open {source_root}: {e}")
        return

    folders_to_process = []
    for entry in top_entries:
        if isinstance(entry, dropbox.files.FolderMetadata):
            if "discontinue" in entry.name.lower():
                sub_entries = dbx.files_list_folder(entry.path_display).entries
                for sub in sub_entries:
                    if isinstance(sub, dropbox.files.FolderMetadata):
                        folders_to_process.append((sub.name, sub.path_display, "Discontinued"))
            else:
                folders_to_process.append((entry.name, entry.path_display, "Enrolled (CoE Issued)"))

    if not folders_to_process:
        st.warning(f"No student subfolders found inside {source_root}.")
        return

    progress = st.progress(0)
    imported_count = 0

    for idx, (folder_label, folder_path, status_tag) in enumerate(folders_to_process, start=1):
        match = re.match(r"^(VTI\w+)\s+(.+)$", folder_label.strip(), re.IGNORECASE)
        if match:
            sid = match.group(1).upper()
            parsed_name = match.group(2).strip().title()
        else:
            sid = ""
            parsed_name = folder_label.strip()

        dest_folder = f"{PROCESSED_DIR}/{sanitize_name(parsed_name)}"
        ensure_folder(dbx, dest_folder)

        files_in_folder = [
            f for f in dbx.files_list_folder(folder_path).entries
            if isinstance(f, dropbox.files.FileMetadata)
        ]

        extracted_any = False
        for f_meta in files_in_folder:
            dest_file_path = f"{dest_folder}/{f_meta.name}"
            try:
                _, res = dbx.files_download(f_meta.path_display)
                file_bytes = res.content
                dbx.files_upload(file_bytes, dest_file_path, mode=dropbox.files.WriteMode.overwrite)

                if not extracted_any and Path(f_meta.name).suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg"}:
                    doc_data = extract_legacy_file(file_bytes, f_meta.name)
                    upsert_student_record(
                        doc_data,
                        override_fields={
                            "student_id": sid,
                            "full_name": parsed_name,
                            "intake_date": "2026",
                            "campus_location": default_campus,
                        },
                        force_status=status_tag,
                    )
                    extracted_any = True
            except Exception:
                continue

        if not extracted_any:
            fallback_doc = DocumentData(
                document_type="Legacy Folder Import",
                student_id=sid,
                full_name=parsed_name,
                intake_date="2026",
                campus_location=default_campus,
            )
            upsert_student_record(fallback_doc, force_status=status_tag)

        imported_count += 1
        progress.progress(idx / len(folders_to_process))

    st.success(f"✅ Silently imported {imported_count} student folders (0 emails sent).")
col_title, col_refresh = st.columns([4, 1])
with col_title:
    st.title("📋 VTI Staff Admissions & Enrolment Dashboard")
    st.caption("Connected to Dropbox: /VTI 2026/VTI-New-Student")
with col_refresh:
    if st.button("🔄 Refresh Dropbox", use_container_width=True):
        st.rerun()

students = get_all_students()
df = pd.DataFrame(students) if students else pd.DataFrame()

st.subheader("🔍 Cohort Filters & Export")
if not df.empty:
    f1, f2, f3, f4 = st.columns(4)
    courses = sorted([c for c in df.get("Course Or Program", pd.Series()).unique() if c])
    intakes = sorted([i for i in df.get("Intake Date", pd.Series()).unique() if i])
    campuses = sorted([c for c in df.get("Campus Location", pd.Series()).unique() if c])
    statuses = sorted([s for s in df.get("Application Status", pd.Series()).unique() if s])

    with f1:
        sel_course = st.multiselect("Course", courses)
    with f2:
        sel_intake = st.multiselect("Intake Year / Term", intakes)
    with f3:
        sel_campus = st.multiselect("Campus / Location", campuses)
    with f4:
        sel_status = st.multiselect("Application Status", statuses)

    filtered_df = df.copy()
    if sel_course:
        filtered_df = filtered_df[filtered_df["Course Or Program"].isin(sel_course)]
    if sel_intake:
        filtered_df = filtered_df[filtered_df["Intake Date"].isin(sel_intake)]
    if sel_campus:
        filtered_df = filtered_df[filtered_df["Campus Location"].isin(sel_campus)]
    if sel_status:
        filtered_df = filtered_df[filtered_df["Application Status"].isin(sel_status)]

    display_df = filtered_df.drop(columns=["_row_idx"], errors="ignore")
    st.dataframe(display_df, use_container_width=True, hide_index=True)

    exp1, exp2 = st.columns([1, 1])
    with exp1:
        csv_bytes = display_df.to_csv(index=False).encode("utf-8")
        st.download_button(
            "⬇️ Download Filtered List (CSV)",
            data=csv_bytes,
            file_name="vti_filtered_students.csv",
            mime="text/csv",
        )
    with exp2:
        excel_buf = io.BytesIO()
        display_df.to_excel(excel_buf, index=False)
        st.download_button(
            "⬇️ Download Filtered List (Excel)",
            data=excel_buf.getvalue(),
            file_name="vti_filtered_students.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
else:
    st.info("No student records found yet in /VTI 2026/VTI-New-Student/extracted_data.xlsx.")

st.divider()

if not df.empty:
    st.subheader("🗂️ Student Record Review & Actions")
    options = {
        f"{row.get('Full Name', 'Unknown')} — {row.get('Student Id') or row.get('Passport Number') or row.get('Email')} ({row.get('Application Status')})": row
        for _, row in filtered_df.iterrows()
    }
    if options:
        selected_label = st.selectbox("Select Student to Review:", list(options.keys()))
        student = options[selected_label]
        row_idx = int(student["_row_idx"])

        c_left, c_right = st.columns([1, 1])
        with c_left:
            st.markdown("#### Student Profile")
            st.write(f"**Full Name:** {student.get('Full Name')}")
            st.write(f"**Student ID:** {student.get('Student Id') or 'Pending'}")
            st.write(f"**Email:** {student.get('Email')}")
            st.write(f"**Phone:** {student.get('Phone Number')}")
            st.write(f"**Passport:** {student.get('Passport Number')} | **USI:** {student.get('Usi')}")
            st.write(f"**Course:** {student.get('Course Or Program')}")
            st.write(f"**Intake:** {student.get('Intake Date')} | **Campus:** {student.get('Campus Location')}")
            st.write(f"**Status:** `{student.get('Application Status')}`")

        with c_right:
            st.markdown("#### Cloud Documents (Dropbox)")
            files = list_student_files(student.get("Full Name", ""))
            if not files:
                st.caption("No files archived in processed_docs for this student yet.")
            else:
                for f in files:
                    f_bytes = download_bytes(f["path"])
                    st.download_button(
                        label=f"📄 {f['name']}",
                        data=f_bytes,
                        file_name=f["name"],
                        key=f"dl_{row_idx}_{f['name']}",
                    )

        st.markdown("#### Admissions Actions")
        note_input = st.text_input("Optional Note / Missing Document Details:", key=f"note_{row_idx}")
        b1, b2, b3, b4 = st.columns(4)

        with b1:
            if st.button("📩 Request Missing Docs", use_container_width=True):
                update_student_status(row_idx, "Missing Docs Requested", note_input)
                ok, msg = send_workflow_email(
                    student.get("Email", ""),
                    "VTI Admissions — Additional Documents Required",
                    f"Dear {student.get('Full Name')},\n\nPlease upload the missing documents via the VTI Student Portal:\n{note_input}\n\nRegards,\nVTI Admissions Team",
                )
                st.success(f"Status updated. {msg}")
                st.rerun()

        with b2:
            if st.button("✅ Approve & Send Offer", type="primary", use_container_width=True):
                update_student_status(row_idx, "Offer & Fee Letter Sent", note_input)
                ok, msg = send_workflow_email(
                    student.get("Email", ""),
                    "VTI Letter of Offer & Student Fee Agreement",
                    f"Dear {student.get('Full Name')},\n\nCongratulations! Your Offer Letter and Fee Agreement are ready. Please sign and upload your $1,500 deposit receipt via the VTI Student Portal.\n\nRegards,\nVTI Admissions Team",
                )
                st.success(f"Offer marked sent. {msg}")
                st.rerun()

        with b3:
            if st.button("⚠️ Flag Deposit / Form Issue", use_container_width=True):
                update_student_status(row_idx, "Deposit / Form Issue Flagged", note_input)
                ok, msg = send_workflow_email(
                    student.get("Email", ""),
                    "VTI Admissions — Action Required on Offer / Payment",
                    f"Dear {student.get('Full Name')},\n\nThere was an issue verifying your signed offer or deposit receipt:\n{note_input}\n\nPlease re-upload via the VTI Student Portal.\n\nRegards,\nVTI Admissions Team",
                )
                st.warning(f"Issue flagged. {msg}")
                st.rerun()

        with b4:
            if st.button("🎓 Verify Deposit & Issue CoE", use_container_width=True):
                update_student_status(row_idx, "CoE Issued - Enrolment Complete", note_input)
                ok, msg = send_workflow_email(
                    student.get("Email", ""),
                    "VTI Confirmation of Enrolment (CoE) Issued",
                    f"Dear {student.get('Full Name')},\n\nYour $1,500 deposit has been verified and your Confirmation of Enrolment (CoE) has been issued. Welcome to VTI!\n\nRegards,\nVTI Admissions Team",
                )
                st.success(f"CoE Issued! {msg}")
                st.rerun()

st.divider()

with st.expander("📥 Silent Bulk Importer (Import Existing VTI 2026 / Student Details Folders)"):
    st.write(
        "Scans your existing folders inside **`/VTI 2026/Student Details`**, copies files into "
        "**`/VTI 2026/VTI-New-Student/processed_docs`**, extracts student info, and marks them as "
        "**`Enrolled (CoE Issued)`** (or **`Discontinued`** if inside a Discontinue folder). **Zero emails are sent.**"
    )
    imp_col1, imp_col2 = st.columns(2)
    with imp_col1:
        source_folder = st.text_input("Dropbox Source Folder Path:", value=LEGACY_STUDENT_DIR)
    with imp_col2:
        default_campus = st.selectbox("Default Campus for Imported Cohort:", ["Melbourne", "East Coast", "Sydney"])

    if st.button("🚀 Run Silent Bulk Import Now"):
        run_silent_bulk_import(source_folder.strip(), default_campus)
