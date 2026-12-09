import io
import os
import re
import time
from datetime import datetime
from pathlib import Path

import dropbox
import pandas as pd
import streamlit as st
from dropbox.common import PathRoot
from google import genai
from google.genai import types

from schema import DocumentData

st.set_page_config(
    page_title="VTI Staff Admissions Dashboard",
    page_icon="🎓",
    layout="wide",
)

def check_password() -> bool:
    if st.session_state.get("staff_authenticated"):
        return True
    st.title("🎓 Vocational Training Institute — Staff Admissions Login")
    pwd = st.text_input("Enter Staff Password", type="password")
    if st.button("Login"):
        expected = st.secrets.get("STAFF_PASSWORD", "VTI2026")
        if pwd == expected:
            st.session_state["staff_authenticated"] = True
            st.rerun()
        else:
            st.error("Incorrect password.")
    return False

if not check_password():
    st.stop()

BASE_DIR = "/VTI 2026/VTI-New-Student"
EXCEL_PATH = f"{BASE_DIR}/extracted_data.xlsx"
PROCESSED_DIR = f"{BASE_DIR}/processed_docs"

CAMPUS_OPTIONS = [
    "Melbourne CBD Campus",
    "Dandenong Campus",
    "Craigieburn Campus",
    "Online / Blended",
]

STATUS_OPTIONS = [
    "Pending Review",
    "Documents Incomplete",
    "Offer Letter Sent",
    "Enrolled (CoE Issued)",
    "Discontinued",
    "Rejected",
]

COLUMNS = [
    "student_id", "application_status", "full_name", "date_of_birth",
    "nationality", "passport_number", "usi", "email", "phone_number",
    "australian_street_address", "australian_suburb_city", "australian_state",
    "australian_postcode", "australian_phone", "emergency_contact_name",
    "emergency_contact_relationship", "emergency_contact_phone", "course_applied",
    "intake_date", "campus_location", "previous_qualification",
    "english_test_type", "english_test_score", "visa_subclass",
    "visa_expiry_date", "last_updated",
]

@st.cache_resource
def get_dbx() -> dropbox.Dropbox:
    raw_dbx = dropbox.Dropbox(
        oauth2_refresh_token=st.secrets["DROPBOX_REFRESH_TOKEN"],
        app_key=st.secrets["DROPBOX_APP_KEY"],
        app_secret=st.secrets["DROPBOX_APP_SECRET"],
    )
    account = raw_dbx.users_get_current_account()
    root_ns = account.root_info.root_namespace_id
    return raw_dbx.with_path_root(PathRoot.root(root_ns))

@st.cache_resource
def get_gemini_client() -> genai.Client:
    return genai.Client(api_key=st.secrets["GEMINI_API_KEY"])

def sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", str(name or "Unknown")).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "Unknown"

def ensure_folder(dbx: dropbox.Dropbox, folder_path: str):
    try:
        dbx.files_get_metadata(folder_path)
    except dropbox.exceptions.ApiError:
        try:
            dbx.files_create_folder_v2(folder_path)
        except dropbox.exceptions.ApiError:
            pass

def list_all_entries(dbx: dropbox.Dropbox, path: str, recursive: bool = False):
    res = dbx.files_list_folder(path, recursive=recursive)
    entries = list(res.entries)
    while res.has_more:
        res = dbx.files_list_folder_continue(res.cursor)
        entries.extend(res.entries)
    return entries

def clean_val(val) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() in {"n/a", "na", "none", "null", "nan", "unknown", ""}:
        return ""
    return s

def load_master_df() -> pd.DataFrame:
    dbx = get_dbx()
    ensure_folder(dbx, BASE_DIR)
    try:
        _, res = dbx.files_download(EXCEL_PATH)
        df = pd.read_excel(io.BytesIO(res.content), dtype=str).fillna("")
    except dropbox.exceptions.ApiError:
        df = pd.DataFrame(columns=COLUMNS)

    normalized_cols = {}
    for c in df.columns:
        snake = re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")
        normalized_cols[c] = snake

    clean_df = pd.DataFrame(index=df.index)
    for col in COLUMNS:
        matching_orig = [orig for orig, snake in normalized_cols.items() if snake == col]
        if matching_orig:
            series = df[matching_orig[0]].astype(str).str.strip()
            for extra_col in matching_orig[1:]:
                extra_series = df[extra_col].astype(str).str.strip()
                series = series.where(series != "", extra_series)
            clean_df[col] = series
        else:
            clean_df[col] = ""

    non_empty_mask = clean_df[["student_id", "full_name", "email", "passport_number", "usi"]].apply(
        lambda r: any(str(v).strip() != "" for v in r), axis=1
    )
    if non_empty_mask.any():
        clean_df = clean_df[non_empty_mask].reset_index(drop=True)

    return clean_df[COLUMNS]

def save_master_df(df: pd.DataFrame):
    dbx = get_dbx()
    ensure_folder(dbx, BASE_DIR)
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = ""
    df = df[COLUMNS].fillna("")
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Students")
    buf.seek(0)
    dbx.files_upload(buf.read(), EXCEL_PATH, mode=dropbox.files.WriteMode.overwrite)
def upsert_student_record(
    doc: DocumentData,
    override_fields: dict | None = None,
    force_status: str | None = None,
):
    df = load_master_df()
    record = doc.model_dump() if hasattr(doc, "model_dump") else dict(doc)

    if override_fields:
        for k, v in override_fields.items():
            if clean_val(v):
                record[k] = clean_val(v)

    sid = clean_val(record.get("student_id")).upper()
    usi = clean_val(record.get("usi")).upper()
    passport = clean_val(record.get("passport_number")).upper()
    email = clean_val(record.get("email")).lower()
    full_name = clean_val(record.get("full_name"))

    match_idx = None
    for idx, row in df.iterrows():
        if sid and clean_val(row.get("student_id")).upper() == sid:
            match_idx = idx
            break
        if usi and clean_val(row.get("usi")).upper() == usi:
            match_idx = idx
            break
        if passport and clean_val(row.get("passport_number")).upper() == passport:
            match_idx = idx
            break
        if email and clean_val(row.get("email")).lower() == email:
            match_idx = idx
            break

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    if match_idx is not None:
        for col in COLUMNS:
            if col == "last_updated":
                df.at[match_idx, col] = now_str
                continue
            if col == "application_status":
                if force_status:
                    df.at[match_idx, col] = force_status
                elif not clean_val(df.at[match_idx, col]):
                    df.at[match_idx, col] = "Pending Review"
                continue
            new_val = clean_val(record.get(col))
            if new_val:
                if override_fields and col in override_fields and clean_val(override_fields[col]):
                    df.at[match_idx, col] = clean_val(override_fields[col])
                else:
                    df.at[match_idx, col] = new_val
    else:
        new_row = {col: clean_val(record.get(col)) for col in COLUMNS}
        new_row["student_id"] = sid
        new_row["full_name"] = full_name
        new_row["application_status"] = force_status or "Pending Review"
        new_row["last_updated"] = now_str
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)

    save_master_df(df)

def get_mime_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(ext, "application/octet-stream")

def extract_legacy_file(file_bytes: bytes, filename: str) -> DocumentData:
    client = get_gemini_client()
    prompt = (
        "Extract all student admission, identity, contact, address, emergency contact, "
        "course, intake, visa, and qualification details from this Australian vocational "
        "education document. Return empty string or N/A for fields not present. "
        "Format dates as YYYY-MM-DD when possible."
    )
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=[
            types.Part.from_bytes(data=file_bytes, mime_type=get_mime_type(filename)),
            prompt,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=DocumentData,
            temperature=0.0,
        ),
    )
    return DocumentData.model_validate_json(response.text)

def extract_with_retry(file_bytes: bytes, filename: str, retries: int = 4) -> DocumentData:
    for attempt in range(retries):
        try:
            return extract_legacy_file(file_bytes, filename)
        except Exception as e:
            err_msg = str(e).lower()
            if any(k in err_msg for k in ["429", "503", "unavailable", "quota", "rate", "overloaded"]):
                time.sleep(5 * (attempt + 1))
            else:
                raise e
    return extract_legacy_file(file_bytes, filename)

def get_incomplete_student_keys(df: pd.DataFrame) -> tuple[set, set]:
    """Returns (incomplete_sids, incomplete_names) for rows missing Passport, USI, Email, or Course."""
    incomplete_sids = set()
    incomplete_names = set()
    key_fields = ["passport_number", "usi", "email", "course_applied"]
    for _, r in df.iterrows():
        if any(not clean_val(r.get(f)) for f in key_fields):
            sid = clean_val(r.get("student_id")).upper()
            name = clean_val(r.get("full_name")).lower()
            if sid:
                incomplete_sids.add(sid)
            if name:
                incomplete_names.add(name)
    return incomplete_sids, incomplete_names

def run_silent_bulk_import(
    source_root: str,
    default_campus: str,
    batch_limit: int = 10,
    import_mode: str = "Only incomplete rows (missing Passport/USI/Email/Course)",
    student_filter: str = "",
):
    dbx = get_dbx()
    ensure_folder(dbx, PROCESSED_DIR)
    try:
        top_entries = list_all_entries(dbx, source_root, recursive=False)
    except dropbox.exceptions.ApiError as e:
        st.error(f"Could not open {source_root}: {e}")
        return

    folders_to_process = []
    for entry in top_entries:
        if isinstance(entry, dropbox.files.FolderMetadata):
            if "discontinue" in entry.name.lower():
                for sub in list_all_entries(dbx, entry.path_display, recursive=False):
                    if isinstance(sub, dropbox.files.FolderMetadata):
                        folders_to_process.append((sub.name, sub.path_display, "Discontinued"))
            else:
                folders_to_process.append((entry.name, entry.path_display, "Enrolled (CoE Issued)"))

    if student_filter.strip():
        q = student_filter.strip().lower()
        folders_to_process = [f for f in folders_to_process if q in f[0].lower()]

    if not folders_to_process:
        st.warning(f"No matching student folders found in {source_root}.")
        return

    current_df = load_master_df()
    existing_sids = {clean_val(s).upper() for s in current_df["student_id"] if clean_val(s)}
    existing_names = {clean_val(n).lower() for n in current_df["full_name"] if clean_val(n)}
    inc_sids, inc_names = get_incomplete_student_keys(current_df)

    supported_exts = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
    progress = st.progress(0)
    status_box = st.empty()
    errors_log = []
    processed_folders = 0
    total_target = min(len(folders_to_process), batch_limit)

    for folder_label, folder_path, status_tag in folders_to_process:
        if processed_folders >= batch_limit:
            break

        match = re.match(r"^(VTI\w+)\s+(.+)$", folder_label.strip(), re.IGNORECASE)
        sid = match.group(1).upper() if match else ""
        parsed_name = match.group(2).strip().title() if match else folder_label.strip()

        is_known = (sid and sid in existing_sids) or (parsed_name.lower() in existing_names)
        is_incomplete = (not is_known) or (sid and sid in inc_sids) or (parsed_name.lower() in inc_names)

        if not student_filter.strip():
            if import_mode.startswith("Only incomplete") and not is_incomplete:
                continue
            if import_mode.startswith("Only brand-new") and is_known:
                continue

        dest_folder = f"{PROCESSED_DIR}/{sanitize_name(parsed_name)}"
        ensure_folder(dbx, dest_folder)

        all_files = [
            f for f in list_all_entries(dbx, folder_path, recursive=True)
            if isinstance(f, dropbox.files.FileMetadata)
        ]

        processed_folders += 1
        status_box.info(
            f"⏳ ({processed_folders}/{total_target}) Extracting **{folder_label}** ({len(all_files)} file(s))..."
        )

        extracted_any = False
        for f_meta in all_files:
            try:
                _, file_res = dbx.files_download(f_meta.path_display)
                file_bytes = file_res.content
                dbx.files_upload(
                    file_bytes,
                    f"{dest_folder}/{f_meta.name}",
                    mode=dropbox.files.WriteMode.overwrite,
                )
                if Path(f_meta.name).suffix.lower() in supported_exts:
                    doc_data = extract_with_retry(file_bytes, f_meta.name)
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
            except Exception as e:
                errors_log.append(f"{folder_label} → {f_meta.name}: {e}")

        if not extracted_any:
            fallback_doc = DocumentData(
                document_type="Legacy Folder Import",
                student_id=sid,
                full_name=parsed_name,
                intake_date="2026",
                campus_location=default_campus,
            )
            upsert_student_record(fallback_doc, force_status=status_tag)

        progress.progress(min(processed_folders / total_target, 1.0))

    status_box.empty()
    st.success(f"✅ Batch complete: synced {processed_folders} student folder(s) (0 emails sent).")
    if errors_log:
        with st.expander(f"⚠️ {len(errors_log)} file(s) had errors — click to view"):
            for err in errors_log:
                st.write(f"- {err}")
st.title("🎓 Vocational Training Institute — Staff Admissions Dashboard")

top_bar1, top_bar2 = st.columns([4, 1])
with top_bar1:
    st.caption(f"Connected to Dropbox Team Folder: `{BASE_DIR}`")
with top_bar2:
    if st.button("🔄 Refresh Data"):
        st.rerun()

with st.expander("📥 Silent Bulk Importer (Existing VTI 2026 Student Folders)"):
    st.caption("Copies existing Dropbox folders into processed_docs, extracts student details with automatic 503/429 retry, and merges them into the master register. Zero emails are sent.")
    col_b1, col_b2 = st.columns(2)
    with col_b1:
        source_folder_path = st.text_input("Dropbox Source Folder Path", value="/VTI 2026/Student Details")
        student_filter_input = st.text_input("Filter by Student ID or Name (optional, e.g. VTI26M134)", value="")
    with col_b2:
        default_import_campus = st.selectbox("Default Campus for Imported Records", CAMPUS_OPTIONS)
        batch_size = st.number_input("Folders per batch (prevents timeout)", min_value=1, max_value=100, value=10)
    import_mode_choice = st.selectbox(
        "Batch Selection Mode (ignored when Filter box is filled)",
        [
            "Only incomplete rows (missing Passport/USI/Email/Course)",
            "Only brand-new folders not yet in Excel",
            "Force re-extract all folders",
        ],
    )

    if st.button("🚀 Run Silent Bulk Import Now"):
        run_silent_bulk_import(
            source_root=source_folder_path.strip(),
            default_campus=default_import_campus,
            batch_limit=int(batch_size),
            import_mode=import_mode_choice,
            student_filter=student_filter_input,
        )

df = load_master_df()

m1, m2, m3, m4 = st.columns(4)
m1.metric("Total Students", len(df))
m2.metric("Enrolled (CoE Issued)", int((df["application_status"] == "Enrolled (CoE Issued)").sum()))
m3.metric("Pending / Incomplete", int(df["application_status"].isin(["Pending Review", "Documents Incomplete"]).sum()))
m4.metric("Discontinued", int((df["application_status"] == "Discontinued").sum()))

st.divider()
st.subheader("🔍 Cohort Filters & Export")
f1, f2, f3, f4 = st.columns(4)

with f1:
    sel_courses = st.multiselect("Course", sorted([c for c in df["course_applied"].unique() if clean_val(c)]))
with f2:
    sel_intakes = st.multiselect("Intake Year / Term", sorted([i for i in df["intake_date"].unique() if clean_val(i)]))
with f3:
    sel_campuses = st.multiselect("Campus / Location", sorted([c for c in df["campus_location"].unique() if clean_val(c)]))
with f4:
    sel_statuses = st.multiselect("Application Status", sorted([s for s in df["application_status"].unique() if clean_val(s)]))

filtered_df = df.copy()
if sel_courses:
    filtered_df = filtered_df[filtered_df["course_applied"].isin(sel_courses)]
if sel_intakes:
    filtered_df = filtered_df[filtered_df["intake_date"].isin(sel_intakes)]
if sel_campuses:
    filtered_df = filtered_df[filtered_df["campus_location"].isin(sel_campuses)]
if sel_statuses:
    filtered_df = filtered_df[filtered_df["application_status"].isin(sel_statuses)]

display_df = filtered_df.copy()
display_df.columns = [c.replace("_", " ").title() for c in display_df.columns]
st.dataframe(display_df, use_container_width=True, hide_index=True)

exp1, exp2 = st.columns(2)
with exp1:
    st.download_button(
        label="⬇️ Download Filtered CSV",
        data=filtered_df.to_csv(index=False).encode("utf-8"),
        file_name=f"vti_students_{datetime.now().strftime('%Y%m%d')}.csv",
        mime="text/csv",
    )
with exp2:
    xlsx_buf = io.BytesIO()
    with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
        filtered_df.to_excel(writer, index=False, sheet_name="Filtered Students")
    xlsx_buf.seek(0)
    st.download_button(
        label="⬇️ Download Filtered Excel (.xlsx)",
        data=xlsx_buf.read(),
        file_name=f"vti_students_{datetime.now().strftime('%Y%m%d')}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

st.divider()
st.subheader("📋 Student Record Review & Actions")

if df.empty:
    st.info("No student records found yet.")
else:
    student_labels = [
        f"{row['student_id'] or 'NO-ID'} — {row['full_name'] or 'Unnamed'} ({row['application_status']})"
        for _, row in df.iterrows()
    ]
    selected_idx = st.selectbox(
        "Select a student to inspect, edit, or download documents",
        range(len(df)),
        format_func=lambda i: student_labels[i],
    )
    row = df.iloc[selected_idx]
    st.markdown(f"### {row['full_name']} (`{row['student_id'] or 'No ID'}`)")

    with st.form(f"edit_student_form_{selected_idx}"):
        c1, c2, c3 = st.columns(3)
        with c1:
            ed_sid = st.text_input("Student ID", value=row["student_id"])
            ed_name = st.text_input("Full Name", value=row["full_name"])
            ed_dob = st.text_input("Date of Birth", value=row["date_of_birth"])
            ed_nat = st.text_input("Nationality", value=row["nationality"])
            ed_pass = st.text_input("Passport Number", value=row["passport_number"])
            ed_usi = st.text_input("USI", value=row["usi"])
            ed_email = st.text_input("Email", value=row["email"])
            ed_phone = st.text_input("Phone Number", value=row["phone_number"])
        with c2:
            ed_street = st.text_input("Australian Street Address", value=row["australian_street_address"])
            ed_suburb = st.text_input("Australian Suburb / City", value=row["australian_suburb_city"])
            ed_state = st.text_input("Australian State", value=row["australian_state"])
            ed_post = st.text_input("Australian Postcode", value=row["australian_postcode"])
            ed_aus_ph = st.text_input("Australian Phone", value=row["australian_phone"])
            ed_em_name = st.text_input("Emergency Contact Name", value=row["emergency_contact_name"])
            ed_em_rel = st.text_input("Emergency Contact Relationship", value=row["emergency_contact_relationship"])
            ed_em_ph = st.text_input("Emergency Contact Phone", value=row["emergency_contact_phone"])
        with c3:
            curr_status = row["application_status"] if row["application_status"] in STATUS_OPTIONS else STATUS_OPTIONS[0]
            ed_status = st.selectbox("Application Status", STATUS_OPTIONS, index=STATUS_OPTIONS.index(curr_status))
            ed_course = st.text_input("Course Applied", value=row["course_applied"])
            ed_intake = st.text_input("Intake Year / Term", value=row["intake_date"])
            ed_campus = st.text_input("Campus / Location", value=row["campus_location"])
            ed_qual = st.text_input("Previous Qualification", value=row["previous_qualification"])
            ed_eng_type = st.text_input("English Test Type", value=row["english_test_type"])
            ed_eng_score = st.text_input("English Test Score", value=row["english_test_score"])
            ed_visa = st.text_input("Visa Subclass", value=row["visa_subclass"])
            ed_visa_exp = st.text_input("Visa Expiry Date", value=row["visa_expiry_date"])

        if st.form_submit_button("💾 Save Changes to Master Register"):
            updates = {
                "student_id": ed_sid, "full_name": ed_name, "date_of_birth": ed_dob,
                "nationality": ed_nat, "passport_number": ed_pass, "usi": ed_usi,
                "email": ed_email, "phone_number": ed_phone,
                "australian_street_address": ed_street, "australian_suburb_city": ed_suburb,
                "australian_state": ed_state, "australian_postcode": ed_post,
                "australian_phone": ed_aus_ph, "emergency_contact_name": ed_em_name,
                "emergency_contact_relationship": ed_em_rel, "emergency_contact_phone": ed_em_ph,
                "application_status": ed_status, "course_applied": ed_course,
                "intake_date": ed_intake, "campus_location": ed_campus,
                "previous_qualification": ed_qual, "english_test_type": ed_eng_type,
                "english_test_score": ed_eng_score, "visa_subclass": ed_visa,
                "visa_expiry_date": ed_visa_exp,
            }
            for k, v in updates.items():
                df.at[selected_idx, k] = v.strip()
            df.at[selected_idx, "last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            save_master_df(df)
            st.success("✅ Student record updated in Dropbox.")
            st.rerun()

    st.markdown("#### 📁 Uploaded Documents in Dropbox")
    student_folder = f"{PROCESSED_DIR}/{sanitize_name(row['full_name'])}"
    dbx = get_dbx()
    try:
        doc_entries = [
            e for e in list_all_entries(dbx, student_folder, recursive=False)
            if isinstance(e, dropbox.files.FileMetadata)
        ]
        if not doc_entries:
            st.info(f"No files found inside `{student_folder}`.")
        else:
            for d_idx, f_meta in enumerate(doc_entries):
                col_f1, col_f2 = st.columns([4, 1])
                col_f1.write(f"📄 `{f_meta.name}` ({round(f_meta.size / 1024, 1)} KB)")
                _, f_res = dbx.files_download(f_meta.path_display)
                col_f2.download_button(
                    label="Download",
                    data=f_res.content,
                    file_name=f_meta.name,
                    key=f"dl_{selected_idx}_{d_idx}_{f_meta.name}",
                )
    except dropbox.exceptions.ApiError:
        st.info(f"Folder `{student_folder}` not created yet.")
