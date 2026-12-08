from email.message import EmailMessage
import io
import os
from pathlib import Path
import re
import smtplib
import time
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
    is_valid_value,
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


def extract_legacy_file(file_bytes: bytes, filename: str) -> tuple[DocumentData | None, str]:
    api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    client = genai.Client(api_key=api_key) if api_key else genai.Client()
    ext = Path(filename).suffix.lower()
    mime_map = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }
    mime_type = mime_map.get(ext, "application/pdf")

    last_err = ""
    for model_name in ["gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-3.8-flash"]:
        try:
            res = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                    "Extract all student details from this VTI student document. Preserve leading zeros in phone numbers and postcodes.",
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=DocumentData,
                    temperature=0.1,
                ),
            )
            return DocumentData.model_validate_json(res.text), ""
        except Exception as e:
            last_err = str(e)
            if "429" in last_err or "quota" in last_err.lower() or "rate" in last_err.lower():
                time.sleep(12)
            else:
                time.sleep(1)
            continue

    return None, last_err


def run_silent_bulk_import(source_root: str, default_campus: str, batch_size: int = 10):
    dbx = get_dbx()
    ensure_folder(dbx, PROCESSED_DIR)

    existing_records = get_all_students()
    completed_sids = {
        str(r.get("Student Id", "")).strip().upper()
        for r in existing_records
        if is_valid_value(r.get("Passport Number"))
        or is_valid_value(r.get("Email"))
        or is_valid_value(r.get("Date Of Birth"))
    }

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

    pending_folders = []
    for folder_label, folder_path, status_tag in folders_to_process:
        match = re.match(r"^(VTI\w+)\s+(.+)$", folder_label.strip(), re.IGNORECASE)
        sid = match.group(1).upper() if match else ""
        if sid and sid in completed_sids:
            continue
        pending_folders.append((folder_label, folder_path, status_tag))

    if not pending_folders:
        st.success("✅ All student folders already have details extracted!")
        return

    batch = pending_folders[:batch_size]
    progress = st.progress(0)
    status_box = st.empty()
    log_box = st.container()
    priority_words = ("app", "form", "passport", "coe", "offer", "enrol", "student", "id", "bio", "usi")

    for idx, (folder_label, folder_path, status_tag) in enumerate(batch, start=1):
        status_box.info(
            f"Extracting ({idx}/{len(batch)}) — {len(pending_folders) - idx} remaining after this batch: **{folder_label}**"
        )
        match = re.match(r"^(VTI\w+)\s+(.+)$", folder_label.strip(), re.IGNORECASE)
        if match:
            sid = match.group(1).upper()
            parsed_name = match.group(2).strip().title()
        else:
            sid = ""
            parsed_name = folder_label.strip()

        dest_folder = f"{PROCESSED_DIR}/{sanitize_name(parsed_name)}"
        ensure_folder(dbx, dest_folder)

        all_files = []
        res = dbx.files_list_folder(folder_path, recursive=True)
        all_files.extend(res.entries)
        while res.has_more:
            res = dbx.files_list_folder_continue(res.cursor)
            all_files.extend(res.entries)

        doc_files = [
            f for f in all_files
            if isinstance(f, dropbox.files.FileMetadata)
            and Path(f.name).suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg"}
            and f.size < 18 * 1024 * 1024
        ]
        doc_files.sort(
            key=lambda f: (
                0 if any(w in f.name.lower() for w in priority_words) else 1,
                f.name.lower(),
            )
        )

        upsert_student_record(
            DocumentData(
                document_type="Legacy Folder Import",
                student_id=sid,
                full_name=parsed_name,
                intake_date="2026",
                campus_location=default_campus,
            ),
            override_fields={
                "student_id": sid,
                "full_name": parsed_name,
                "intake_date": "2026",
                "campus_location": default_campus,
            },
            force_status=status_tag,
        )

        if not doc_files:
            log_box.warning(
                f"⚠️ **{folder_label}**: No PDF/JPG/PNG files under 18MB found (total entries in folder: {len(all_files)})."
            )

        extracted_ok = 0
        last_error = ""
        for f_meta in doc_files[:6]:
            dest_file_path = f"{dest_folder}/{f_meta.name}"
            try:
                _, dl_res = dbx.files_download(f_meta.path_display)
                file_bytes = dl_res.content
                dbx.files_upload(file_bytes, dest_file_path, mode=dropbox.files.WriteMode.overwrite)

                doc_data, err_msg = extract_legacy_file(file_bytes, f_meta.name)
                if doc_data:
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
                    extracted_ok += 1
                elif err_msg:
                    last_error = f"{f_meta.name}: {err_msg}"
                time.sleep(3.5)
            except Exception as e:
                last_error = f"{f_meta.name}: {e}"
                continue

        if doc_files and extracted_ok == 0 and last_error:
            log_box.error(f"❌ **{folder_label}** failed to extract — `{last_error[:180]}`")

        progress.progress(idx / len(batch))

    status_box.empty()
    remaining_after = max(0, len(pending_folders) - len(batch))
    st.success(
        f"✅ Finished batch of {len(batch)} students (0 emails sent). **{remaining_after}** remaining."
    )
col_title, col_refresh = st.columns([4, 1])
with col_title:
    st.title("📋 VTI Staff Admissions & Enrolment Dashboard")
    st.caption("Connected to Dropbox: /VTI 2026/VTI-New-Student")
with col_refresh:
    if st.button("🔄 Refresh Dropbox", use_container_width=True):
        st.rerun()

with st.expander("📥 Silent Bulk Importer (Legacy Student Folders -> Excel)", expanded=True):
    st.caption(
        "Automatically skips already-completed rows and extracts up to 10 blank students per click (0 emails sent)."
    )
    imp_col1, imp_col2, imp_col3 = st.columns([2, 1, 1])
    with imp_col1:
        legacy_path_input = st.text_input("Dropbox Legacy Folder Path", value=LEGACY_STUDENT_DIR)
    with imp_col2:
        default_campus_input = st.selectbox(
            "Default Campus",
            ["Melbourne", "East Coast", "Sydney", "Adelaide", "Brisbane"],
        )
    with imp_col3:
        batch_size_input = st.number_input("Students per Click", min_value=5, max_value=25, value=10, step=5)

    if st.button("🚀 Fill Next Batch of Blank Students Now", type="primary"):
        run_silent_bulk_import(legacy_path_input.strip(), default_campus_input, int(batch_size_input))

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

    exp1, exp2 = st.columns(2)
    with exp1:
        st.download_button(
            "⬇️ Download Filtered CSV",
            data=display_df.to_csv(index=False).encode("utf-8"),
            file_name="vti_admissions_filtered.csv",
            mime="text/csv",
        )
    with exp2:
        excel_buf = io.BytesIO()
        display_df.to_excel(excel_buf, index=False)
        st.download_button(
            "⬇️ Download Filtered Excel (.xlsx)",
            data=excel_buf.getvalue(),
            file_name="vti_admissions_filtered.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    st.divider()
    st.subheader("🗂️ Student Record Review & Actions")
    student_labels = [
        f"{row.get('Full Name', 'Unknown')} - {row.get('Student Id', '')} ({row.get('Application Status', '')})"
        for _, row in filtered_df.iterrows()
    ]
    if student_labels:
        selected_idx = st.selectbox(
            "Select Student to Inspect or Update:",
            range(len(student_labels)),
            format_func=lambda i: student_labels[i],
        )
        student = filtered_df.iloc[selected_idx].to_dict()
        sid_val = student.get("Student Id", "")
        name_val = student.get("Full Name", "Unknown")

        c_info, c_act = st.columns([2, 1])
        with c_info:
            st.markdown(f"**Student ID:** `{sid_val}` | **Name:** {name_val}")
            st.markdown(
                f"**DOB:** {student.get('Date Of Birth', '')} | **Passport:** {student.get('Passport Number', '')} | **USI:** {student.get('Usi', '')}"
            )
            st.markdown(
                f"**Email:** {student.get('Email', '')} | **Phone:** {student.get('Phone Number', '')}"
            )
            st.markdown(
                f"**Address:** {student.get('Australian Street Address', '')}, {student.get('Australian Suburb City', '')} {student.get('Australian State', '')} {student.get('Australian Postcode', '')}"
            )
            st.markdown(
                f"**Course:** {student.get('Course Or Program', '')} | **Intake:** {student.get('Intake Date', '')} | **Campus:** {student.get('Campus Location', '')}"
            )

            files = list_student_files(sanitize_name(name_val))
            if files:
                st.markdown("**Archived Documents in Dropbox:**")
                for fname in files:
                    f_bytes = download_bytes(f"{PROCESSED_DIR}/{sanitize_name(name_val)}/{fname}")
                    if f_bytes:
                        st.download_button(
                            f"📄 {fname}",
                            data=f_bytes,
                            file_name=fname,
                            key=f"dl_{sid_val}_{fname}",
                        )
            else:
                st.caption("No archived files found in processed_docs for this student.")

        with c_act:
            status_choices = [
                "New Application / Docs Received",
                "Documents Incomplete / Requested",
                "Offer Letter Sent",
                "Signed Offer & $1,500 Deposit Received",
                "Enrolled (CoE Issued)",
                "Discontinued",
            ]
            current_status = student.get("Application Status", status_choices[0])
            default_idx = status_choices.index(current_status) if current_status in status_choices else 0
            new_status = st.selectbox("Update Status:", status_choices, index=default_idx)
            notify_student = st.checkbox("Send Email Notification to Student", value=False)

            if st.button("💾 Save Status", type="primary", use_container_width=True):
                identifier = sid_val or student.get("Passport Number", "") or name_val
                if update_student_status(identifier, new_status):
                    st.success(f"Updated {name_val} ({sid_val}) to {new_status}.")
                    if notify_student and student.get("Email"):
                        ok, msg = send_workflow_email(
                            student["Email"],
                            f"VTI Admissions Update - {sid_val}",
                            f"Dear {name_val},\n\nYour VTI application ({sid_val}) status has been updated to: {new_status}.\n\nRegards,\nVTI Admissions Team",
                        )
                        st.info(msg)
                    st.rerun()
                else:
                    st.error("Could not find matching row in Excel.")
else:
    st.info("No student records found yet. Click the Silent Bulk Importer above to load legacy folders.")
