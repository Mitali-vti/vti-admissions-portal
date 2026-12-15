import io
import os
import re
import smtplib
import time
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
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
PROCESSED_DIR = BASE_DIR
LEGACY_DIRS = [
    "/VTI 2026/Student Details",
    "/VTI 2026/Student Details/Discontinue",
]

COURSE_OPTIONS = [
    "BSB40120 - Certificate IV in Business",
    "BSB50120 - Diploma of Business",
    "BSB60120 - Advanced Diploma of Business",
    "BSB80120 - Graduate Diploma of Management (Learning)",
    "SIT30821 - Certificate III in Commercial Cookery",
    "SIT40521 - Certificate IV in Kitchen Management",
    "SIT50422 - Diploma of Hospitality Management",
    "CHC33021 - Certificate III in Individual Support",
    "CHC52021 - Diploma of Community Services",
    "Other / Dual Package",
]

CAMPUS_OPTIONS = [
    "Melbourne",
    "East Coast",
    "Sydney",
    "Adelaide",
    "Brisbane",
    "Online / Blended",
]

STATUS_OPTIONS = [
    "Pending Review",
    "Documents Incomplete",
    "Offer Letter Sent",
    "Signed Offer & $1,500 Deposit Received",
    "Enrolled (CoE Issued)",
    "Discontinued",
    "Rejected",
]

COLUMNS = [
    "student_id", "application_status", "first_name", "middle_name", "surname",
    "full_name", "date_of_birth", "nationality", "passport_number", "usi",
    "email", "phone_number", "australian_street_address", "australian_suburb_city",
    "australian_state", "australian_postcode", "australian_phone",
    "emergency_contact_name", "emergency_contact_relationship",
    "emergency_contact_phone", "course_applied", "intake_date",
    "campus_location", "previous_qualification", "english_test_type",
    "english_test_score", "visa_subclass", "visa_expiry_date",
    "created_at", "last_updated",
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


def split_full_name(full_name: str) -> tuple[str, str, str]:
    parts = [p for p in str(full_name or "").strip().split() if p]
    if len(parts) == 0:
        return "", "", ""
    if len(parts) == 1:
        return parts[0], "", ""
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return parts[0], " ".join(parts[1:-1]), parts[-1]


def join_name_parts(first: str, middle: str, surname: str) -> str:
    return " ".join(p.strip() for p in [first, middle, surname] if p and p.strip())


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


def find_student_folder(dbx: dropbox.Dropbox, student_id: str, full_name: str) -> str | None:
    sid = clean_val(student_id).upper()
    name_clean = clean_val(full_name).lower()
    name_snake = sanitize_name(full_name).lower() if name_clean else ""

    for root, is_rec in [(BASE_DIR, True)] + [(d, False) for d in LEGACY_DIRS]:
        try:
            entries = list_all_entries(dbx, root, recursive=is_rec)
        except dropbox.exceptions.ApiError:
            continue

        folders = [e for e in entries if isinstance(e, dropbox.files.FolderMetadata)]
        if sid:
            for f in folders:
                if f.name.upper().startswith(sid):
                    return f.path_display
        if name_clean:
            for f in folders:
                fname_low = f.name.lower()
                if fname_low == name_clean or fname_low == name_snake or name_clean in fname_low or name_snake in fname_low:
                    return f.path_display
    return None


def generate_next_student_id(df: pd.DataFrame, intake_date: str) -> str:
    year_match = re.search(r"20(\d{2})", str(intake_date))
    yy = year_match.group(1) if year_match else "26"
    prefix = f"VTI{yy}M"

    existing_nums = []
    if "student_id" in df.columns:
        for val in df["student_id"].dropna().astype(str):
            m = re.match(rf"^{prefix}(\d+)$", val.strip().upper())
            if m:
                existing_nums.append(int(m.group(1)))

    next_num = (max(existing_nums) + 1) if existing_nums else 100
    return f"{prefix}{next_num}"


def send_admissions_email(to_email: str, subject: str, body_text: str) -> tuple[bool, str]:
    if not clean_val(to_email) or "@" not in str(to_email):
        return False, "No valid student email address on file."
    try:
        smtp_user = st.secrets["EMAIL_USER"]
        smtp_pass = st.secrets["EMAIL_APP_PASSWORD"]
        smtp_host = st.secrets.get("EMAIL_HOST", "https://gmail.com")
        smtp_port = int(st.secrets.get("EMAIL_PORT", 587))

        msg = MIMEMultipart()
        msg["From"] = f"VTI Admissions <{smtp_user}>"
        msg["To"] = to_email.strip()
        msg["Subject"] = subject
        msg.attach(MIMEText(body_text, "plain"))

        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return True, f"Email sent to {to_email.strip()}"
    except Exception as e:
        return False, f"Email skipped ({e})"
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

    for idx, r in clean_df.iterrows():
        fn = clean_val(r.get("full_name"))
        f_first = clean_val(r.get("first_name"))
        f_mid = clean_val(r.get("middle_name"))
        f_sur = clean_val(r.get("surname"))
        if fn and not f_first and not f_sur:
            p1, p2, p3 = split_full_name(fn)
            clean_df.at[idx, "first_name"] = p1
            clean_df.at[idx, "middle_name"] = p2
            clean_df.at[idx, "surname"] = p3
        elif (f_first or f_sur) and not fn:
            clean_df.at[idx, "full_name"] = join_name_parts(f_first, f_mid, f_sur)

    non_empty_mask = clean_df[["student_id", "full_name", "first_name", "email", "passport_number", "usi"]].apply(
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

    fn = clean_val(record.get("full_name"))
    if fn and not clean_val(record.get("first_name")):
        p1, p2, p3 = split_full_name(fn)
        record["first_name"], record["middle_name"], record["surname"] = p1, p2, p3
    elif clean_val(record.get("first_name")) or clean_val(record.get("surname")):
        record["full_name"] = join_name_parts(
            record.get("first_name", ""),
            record.get("middle_name", ""),
            record.get("surname", ""),
        )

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
            if col == "created_at":
                continue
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
        new_row["created_at"] = now_str
        new_row["last_updated"] = now_str
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)

    save_master_df(df)
def sanitize_folder_label(label: str, fallback: str = "General") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', "-", str(label or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or fallback


def build_course_year_folder(
    intake_date: str,
    course_applied: str,
    sid: str,
    full_name: str,
    status_tag: str = "Enrolled (CoE Issued)",
) -> str:
    year_m = re.search(r"(20\d{2})", str(intake_date or ""))
    year_str = year_m.group(1) if year_m else "2026"
    course_clean = sanitize_folder_label(course_applied, fallback="General Course")
    course_folder = f"{course_clean} ({year_str})" if f"({year_str})" not in course_clean else course_clean

    if status_tag == "Discontinued":
        sub_folder = "Discontinued"
    else:
        sub_folder = sanitize_folder_label(intake_date, fallback=year_str)

    s_clean = sanitize_name(full_name)
    sid_clean = clean_val(sid).upper()
    student_folder = f"{sid_clean}_{s_clean}" if sid_clean else s_clean
    return f"{BASE_DIR}/{course_folder}/{sub_folder}/{student_folder}"


def ensure_nested_folder(dbx: dropbox.Dropbox, full_path: str):
    parts = [p for p in full_path.strip("/").split("/") if p]
    curr = ""
    for part in parts:
        curr = f"{curr}/{part}"
        try:
            dbx.files_get_metadata(curr)
        except dropbox.exceptions.ApiError:
            try:
                dbx.files_create_folder_v2(curr)
            except dropbox.exceptions.ApiError:
                pass


def get_mime_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(ext, "application/octet-stream")


def select_key_student_files(file_entries: list, max_files: int = 5) -> list:
    valid_exts = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
    docs = [f for f in file_entries if Path(f.name).suffix.lower() in valid_exts]

    priority_keywords = [
        ("passport", 100),
        ("coe", 95),
        ("confirmation", 90),
        ("offer", 85),
        ("enrol", 80),
        ("application", 75),
        ("usi", 70),
        ("id", 60),
        ("visa", 55),
    ]

    def score_file(entry):
        name_lower = entry.name.lower()
        score = sum(w for kw, w in priority_keywords if kw in name_lower)
        if name_lower.endswith(".pdf"):
            score += 5
        return score

    return sorted(docs, key=score_file, reverse=True)[:max_files]


def extract_legacy_file(file_bytes: bytes, filename: str) -> DocumentData:
    client = get_gemini_client()
    prompt = (
        "Extract all student admission, identity, contact, address, emergency contact, "
        "course, intake, visa, and qualification details from this Australian vocational "
        "education document. Return empty string or N/A for fields not present. "
        "Format dates as YYYY-MM-DD when possible."
    )
    response = client.models.generate_content(
        model="gemini-2.5-flash",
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
    batch_limit: int = 15,
    import_mode: str = "Only incomplete rows (missing Passport/USI/Email/Course)",
    student_filter: str = "",
):
    dbx = get_dbx()
    ensure_nested_folder(dbx, BASE_DIR)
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

    eligible_folders = []
    for folder_label, folder_path, status_tag in folders_to_process:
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

        eligible_folders.append((folder_label, folder_path, status_tag, sid, parsed_name))

    if not eligible_folders:
        st.success("✅ All matching folders are already complete and up to date!")
        return

    batch_slice = eligible_folders[:batch_limit]
    total_target = len(batch_slice)
    progress = st.progress(0)
    status_box = st.empty()
    errors_log = []

    for idx, (folder_label, folder_path, status_tag, sid, parsed_name) in enumerate(batch_slice, start=1):
        all_files = [
            f for f in list_all_entries(dbx, folder_path, recursive=True)
            if isinstance(f, dropbox.files.FileMetadata)
        ]
        key_files = select_key_student_files(all_files, max_files=5)
        key_paths = {f.path_display for f in key_files}

        status_box.info(
            f"⏳ ({idx}/{total_target}) Extracting **{folder_label}** "
            f"(scanning top {len(key_files)} of {len(all_files)} file(s))..."
        )

        extracted_any = False
        downloaded_files = []
        detected_course = ""
        detected_intake = "2026"

        for f_meta in all_files:
            try:
                _, file_res = dbx.files_download(f_meta.path_display)
                file_bytes = file_res.content
                downloaded_files.append((f_meta.name, file_bytes))

                if f_meta.path_display in key_paths:
                    doc_data = extract_with_retry(file_bytes, f_meta.name)
                    if clean_val(doc_data.course_applied):
                        detected_course = clean_val(doc_data.course_applied)
                    if clean_val(doc_data.intake_date):
                        detected_intake = clean_val(doc_data.intake_date)
                    upsert_student_record(
                        doc_data,
                        override_fields={
                            "student_id": sid,
                            "full_name": parsed_name,
                            "intake_date": detected_intake,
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
                intake_date=detected_intake,
                campus_location=default_campus,
            )
            upsert_student_record(fallback_doc, force_status=status_tag)

        dest_folder = build_course_year_folder(detected_intake, detected_course, sid, parsed_name, status_tag)
        course_root_dir = "/".join(dest_folder.split("/")[:4])
        ensure_nested_folder(dbx, dest_folder)
        ensure_nested_folder(dbx, f"{course_root_dir}/Discontinued")

        for fname, fbytes in downloaded_files:
            try:
                dbx.files_upload(fbytes, f"{dest_folder}/{fname}", mode=dropbox.files.WriteMode.overwrite)
            except Exception as e:
                errors_log.append(f"Upload {fname}: {e}")

        progress.progress(idx / total_target)

    status_box.empty()
    remaining_after = len(eligible_folders) - total_target
    st.success(
        f"✅ Batch complete: extracted & synced {total_target} student folder(s) by Course (Year)! "
        f"({remaining_after} folder(s) remaining in queue)"
    )
    if errors_log:
        with st.expander(f"⚠️ {len(errors_log)} file(s) had errors — click to view"):
            for err in errors_log:
                st.write(f"- {err}")
