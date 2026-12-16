import io
import json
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
CONFIG_PATH = f"{BASE_DIR}/portal_config.json"
PROCESSED_DIR = BASE_DIR
LEGACY_DIRS = [
    "/VTI 2026/Student Details",
    "/VTI 2026/Student Details/Discontinue",
]

DEFAULT_COURSES = [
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

DEFAULT_INTAKES = [
    "2026 - Term 1 (Feb)",
    "2026 - Term 2 (May)",
    "2026 - Term 3 (Jul)",
    "2026 - Term 4 (Oct)",
    "2027 - Term 1 (Feb)",
    "2027 - Term 2 (May)",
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


@st.cache_resource
def get_working_gemini_model() -> str:
    client = get_gemini_client()
    preferred = [
        "models/gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
        "models/gemini-3.5-flash",
        "gemini-3.5-flash",
        "models/gemini-3-flash",
        "gemini-3-flash",
        "models/gemini-2.5-flash-lite",
        "models/gemini-2.5-pro",
    ]
    try:
        available = [m.name for m in client.models.list()]
        for cand in preferred:
            if cand in available:
                return cand
            if f"models/{cand}" in available:
                return f"models/{cand}"
        for m_name in available:
            if "flash" in m_name.lower() and "embedding" not in m_name.lower() and "audio" not in m_name.lower():
                return m_name
    except Exception:
        pass
    return "models/gemini-3.5-flash-lite"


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


def load_portal_config() -> dict:
    dbx = get_dbx()
    try:
        _, res = dbx.files_download(CONFIG_PATH)
        data = json.loads(res.content.decode("utf-8"))
        return {
            "courses": data.get("courses") or list(DEFAULT_COURSES),
            "intakes": data.get("intakes") or list(DEFAULT_INTAKES),
        }
    except Exception:
        return {"courses": list(DEFAULT_COURSES), "intakes": list(DEFAULT_INTAKES)}


def save_portal_config(courses: list[str], intakes: list[str]):
    dbx = get_dbx()
    ensure_folder(dbx, BASE_DIR)
    payload = json.dumps({"courses": courses, "intakes": intakes}, indent=2).encode("utf-8")
    dbx.files_upload(payload, CONFIG_PATH, mode=dropbox.files.WriteMode.overwrite)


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


def extract_course_from_doc(doc_data) -> str:
    for attr in ("course_applied", "course_name", "course", "qualification_name", "program_name"):
        val = clean_val(getattr(doc_data, attr, ""))
        if val:
            return val
    return ""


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

    existing_nums = list()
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

    normalized_cols = dict()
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

    if not clean_val(record.get("course_applied")):
        extracted_course = extract_course_from_doc(doc)
        if extracted_course:
            record["course_applied"] = extracted_course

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
    model_name = get_working_gemini_model()
    prompt = (
        "Extract all student admission, identity, contact, address, emergency contact, "
        "course, intake, visa, and qualification details from this Australian vocational "
        "education document. Return empty string or N/A for fields not present. "
        "Format dates as YYYY-MM-DD when possible."
    )
    response = client.models.generate_content(
        model=model_name,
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
    import_mode: str = "Only brand-new folders not yet in Excel",
    student_filter: str = "",
):
    dbx = get_dbx()
    ensure_nested_folder(dbx, BASE_DIR)
    try:
        top_entries = list_all_entries(dbx, source_root, recursive=False)
    except dropbox.exceptions.ApiError as e:
        st.error(f"Could not open {source_root}: {e}")
        return

    folders_to_process = list()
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

    eligible_folders = list()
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
    errors_log = list()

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
        downloaded_files = list()
        detected_course = ""
        detected_intake = "2026"

        for f_meta in all_files:
            try:
                _, file_res = dbx.files_download(f_meta.path_display)
                file_bytes = file_res.content
                downloaded_files.append((f_meta.name, file_bytes))

                if f_meta.path_display in key_paths:
                    doc_data = extract_with_retry(file_bytes, f_meta.name)
                    raw_course = extract_course_from_doc(doc_data)
                    if raw_course:
                        detected_course = raw_course
                    raw_intake = clean_val(getattr(doc_data, "intake_date", ""))
                    if raw_intake:
                        detected_intake = raw_intake

                    overrides = {
                        "student_id": sid,
                        "full_name": parsed_name,
                        "intake_date": detected_intake,
                        "campus_location": default_campus,
                    }
                    if detected_course:
                        overrides["course_applied"] = detected_course

                    upsert_student_record(
                        doc_data,
                        override_fields=overrides,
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
portal_cfg = load_portal_config()
COURSE_OPTIONS = portal_cfg["courses"]
INTAKE_OPTIONS = portal_cfg["intakes"]

st.title("🎓 Vocational Training Institute — Staff Admissions Dashboard")

top_bar1, top_bar2 = st.columns([4, 1])
with top_bar1:
    st.caption(f"Connected to Dropbox Team Folder: `{BASE_DIR}` | Active AI Model: `{get_working_gemini_model()}`")
with top_bar2:
    if st.button("🔄 Refresh Data"):
        st.rerun()

with st.expander("⚙️ Manage Student Portal Dropdowns (Courses & Intake Years)", expanded=False):
    st.caption("Any Course or Intake Year/Term you add or remove here updates the Student Admissions Portal immediately.")
    cfg_col1, cfg_col2 = st.columns(2)

    with cfg_col1:
        st.markdown("**Available Courses**")
        new_course = st.text_input("Add New Course (e.g. BSB50420 - Diploma of Leadership)", key="add_course_inp")
        if st.button("➕ Add Course"):
            if new_course.strip() and new_course.strip() not in COURSE_OPTIONS:
                updated_courses = COURSE_OPTIONS + [new_course.strip()]
                save_portal_config(updated_courses, INTAKE_OPTIONS)
                st.success(f"Added **{new_course.strip()}** to Student Portal!")
                st.rerun()

        del_course = st.selectbox("Remove a Course", [""] + COURSE_OPTIONS, key="del_course_sel")
        if st.button("🗑️ Remove Selected Course") and del_course:
            updated_courses = [c for c in COURSE_OPTIONS if c != del_course]
            save_portal_config(updated_courses, INTAKE_OPTIONS)
            st.warning(f"Removed **{del_course}** from Student Portal.")
            st.rerun()

    with cfg_col2:
        st.markdown("**Available Intake Years / Terms**")
        new_intake = st.text_input("Add New Intake Year / Term (e.g. 2027 - Term 3 (Jul))", key="add_intake_inp")
        if st.button("➕ Add Intake"):
            if new_intake.strip() and new_intake.strip() not in INTAKE_OPTIONS:
                updated_intakes = INTAKE_OPTIONS + [new_intake.strip()]
                save_portal_config(COURSE_OPTIONS, updated_intakes)
                st.success(f"Added **{new_intake.strip()}** to Student Portal!")
                st.rerun()

        del_intake = st.selectbox("Remove an Intake", [""] + INTAKE_OPTIONS, key="del_intake_sel")
        if st.button("🗑️ Remove Selected Intake") and del_intake:
            updated_intakes = [i for i in INTAKE_OPTIONS if i != del_intake]
            save_portal_config(COURSE_OPTIONS, updated_intakes)
            st.warning(f"Removed **{del_intake}** from Student Portal.")
            st.rerun()

with st.expander("📥 Silent Bulk Importer (Existing VTI 2026 Student Folders)"):
    st.caption(
        "Creates <Course (Year)>/<Term or Discontinued>/<Student> folders inside VTI-New-Student, extracts details with Gemini, "
        "and merges them into the master register. Zero emails are sent."
    )
    col_b1, col_b2 = st.columns(2)
    with col_b1:
        source_folder_path = st.text_input("Dropbox Source Folder Path", value="/VTI 2026/Student Details")
        student_filter_input = st.text_input("Filter by Student ID or Name (optional, e.g. VTI26M148)", value="")
    with col_b2:
        default_import_campus = st.selectbox("Default Campus for Imported Records", CAMPUS_OPTIONS)
        batch_size = st.number_input("Folders per batch (prevents timeout)", min_value=1, max_value=100, value=15)
    import_mode_choice = st.selectbox(
        "Batch Selection Mode (ignored when Filter box is filled)",
        [
            "Only brand-new folders not yet in Excel",
            "Only incomplete rows (missing Passport/USI/Email/Course)",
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


def is_within_last_7_days(ts_str: str) -> bool:
    s = clean_val(ts_str)
    if not s:
        return False
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:16], fmt)
            return (datetime.now() - dt).days <= 7
        except ValueError:
            continue
    return False


is_portal_status = ~df["application_status"].isin(["Enrolled (CoE Issued)", "Discontinued"])
recent_mask = is_portal_status & (
    df["created_at"].apply(is_within_last_7_days) | df["last_updated"].apply(is_within_last_7_days)
)
recent_df = df[recent_mask].copy()

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Total College Students", len(df))
m2.metric("🆕 New (Last 7 Days)", len(recent_df))
m3.metric("Enrolled (CoE Issued)", int((df["application_status"] == "Enrolled (CoE Issued)").sum()))
m4.metric(
    "Pending / Incomplete",
    int(
        df["application_status"].isin(
            [
                "Pending Review",
                "Documents Incomplete",
                "New Application / Docs Received",
                "Signed Offer & $1,500 Deposit Received",
            ]
        ).sum()
    ),
)
m5.metric("Discontinued", int((df["application_status"] == "Discontinued").sum()))

active_courses = df[df["course_applied"].apply(lambda x: bool(clean_val(x)))]["course_applied"].value_counts()
if not active_courses.empty:
    with st.expander("📊 Students Enrolled per Course", expanded=False):
        c_cols = st.columns(min(len(active_courses), 4))
        for idx, (c_name, c_count) in enumerate(active_courses.items()):
            c_cols[idx % len(c_cols)].metric(c_name, int(c_count))

st.divider()
st.subheader("🆕 New Portal Enrolments & Applications (Last 7 Days)")
if recent_df.empty:
    st.info("No brand-new portal applications submitted in the last 7 days.")
else:
    recent_display = recent_df.drop(columns=["full_name"]).copy()
    recent_display.columns = [c.replace("_", " ").title() for c in recent_display.columns]
    st.dataframe(recent_display, use_container_width=True, hide_index=True)

st.divider()
st.subheader("🔍 Cohort Filters & Export (Select a Course to View Students)")
f1, f2, f3, f4 = st.columns(4)

all_course_choices = sorted(set(COURSE_OPTIONS + [c for c in df["course_applied"].unique() if clean_val(c)]))
all_campus_choices = sorted(set(CAMPUS_OPTIONS + [c for c in df["campus_location"].unique() if clean_val(c)]))

with f1:
    sel_courses = st.multiselect("Course *", all_course_choices)
with f2:
    sel_intakes = st.multiselect("Intake Year / Term", sorted([i for i in df["intake_date"].unique() if clean_val(i)]))
with f3:
    sel_campuses = st.multiselect("Campus / Location", all_campus_choices)
with f4:
    sel_statuses = st.multiselect("Application Status", sorted([s for s in df["application_status"].unique() if clean_val(s)]))

if not sel_courses and not sel_intakes and not sel_campuses and not sel_statuses:
    st.info("👆 Select a **Course** above to view and export students enrolled in that course.")
    filtered_df = df.iloc[0:0].copy()
else:
    filtered_df = df.copy()
    if sel_courses:
        def matches_selected_course(val: str) -> bool:
            v = clean_val(val).lower()
            if not v:
                return False
            for sc in sel_courses:
                sc_low = sc.lower()
                code_part = sc_low.split("-")[0].strip() if "-" in sc_low else ""
                name_part = sc_low.split("-", 1)[1].strip() if "-" in sc_low else sc_low
                if v == sc_low or (code_part and code_part in v) or (name_part and name_part in v):
                    return True
            return False

        filtered_df = filtered_df[filtered_df["course_applied"].apply(matches_selected_course)]
    if sel_intakes:
        filtered_df = filtered_df[filtered_df["intake_date"].isin(sel_intakes)]
    if sel_campuses:
        filtered_df = filtered_df[filtered_df["campus_location"].isin(sel_campuses)]
    if sel_statuses:
        filtered_df = filtered_df[filtered_df["application_status"].isin(sel_statuses)]

    display_df = filtered_df.drop(columns=["full_name"]).copy()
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
    dbx = get_dbx()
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
            ed_first = st.text_input("First Name", value=row["first_name"])
            ed_mid = st.text_input("Middle Name", value=row["middle_name"])
            ed_sur = st.text_input("Surname", value=row["surname"])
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
            combined_name = join_name_parts(ed_first, ed_mid, ed_sur)
            updates = {
                "student_id": ed_sid, "first_name": ed_first, "middle_name": ed_mid,
                "surname": ed_sur, "full_name": combined_name, "date_of_birth": ed_dob,
                "nationality": ed_nat, "passport_number": ed_pass, "usi": ed_usi,
                "email": ed_email, "phone_number": ed_phone,
                "australian_street_address": ed_street, "australian_suburb_city": ed_suburb,
                "australian_state": ed_state, "australian_postcode": ed_post,
                "australian_phone": ed_aus_ph, "emergency_contact_name": ed_em_name,
                "emergency_contact_relationship": ed_em_rel,
                "emergency_contact_phone": ed_em_ph, "application_status": ed_status,
                "course_applied": ed_course, "intake_date": ed_intake,
                "campus_location": ed_campus, "previous_qualification": ed_qual,
                "english_test_type": ed_eng_type, "english_test_score": ed_eng_score,
                "visa_subclass": ed_visa, "visa_expiry_date": ed_visa_exp,
                "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
            for k, v in updates.items():
                df.at[selected_idx, k] = v
            save_master_df(df)
            st.success("✅ Student record saved!")
            st.rerun()
    act1, act2, act3, act4 = st.columns(4)
    with act1:
        if st.button("✉️ Send Offer Letter", use_container_width=True, key=f"offer_{selected_idx}"):
            s_name = clean_val(row["full_name"]) or "Student"
            s_email = clean_val(row["email"])
            s_course = clean_val(row["course_applied"]) or "your chosen course"
            s_intake = clean_val(row["intake_date"]) or "2026"
            df.at[selected_idx, "application_status"] = "Offer Letter Sent"
            df.at[selected_idx, "last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            save_master_df(df)
            subj = f"Letter of Offer – {s_course} | Vocational Training Institute"
            body = (
                f"Dear {s_name},\n\n"
                f"Congratulations! We are pleased to issue your Letter of Offer for {s_course} "
                f"(Intake: {s_intake}) at Vocational Training Institute (VTI).\n\n"
                f"Please reply with your signed acceptance and $1,500 tuition deposit receipt via our "
                f"Student Admissions Portal to proceed with your Confirmation of Enrolment (CoE).\n\n"
                f"Kind regards,\nAdmissions Team\nVocational Training Institute (VTI)"
            )
            ok, msg = send_admissions_email(s_email, subj, body)
            st.success(f"Status set to **Offer Letter Sent** ({msg})")
            st.rerun()

    with act2:
        if st.button("✅ Verify Deposit & Issue CoE", use_container_width=True, key=f"coe_{selected_idx}"):
            s_name = clean_val(row["full_name"]) or "Student"
            s_email = clean_val(row["email"])
            s_intake = clean_val(row["intake_date"]) or "2026"
            s_course = clean_val(row["course_applied"]) or "General Course"
            curr_sid = clean_val(row["student_id"]).upper()

            new_sid = curr_sid if curr_sid.startswith("VTI") else generate_next_student_id(df, s_intake)
            df.at[selected_idx, "student_id"] = new_sid
            df.at[selected_idx, "application_status"] = "Enrolled (CoE Issued)"
            df.at[selected_idx, "last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")

            existing_folder = find_student_folder(dbx, curr_sid, s_name)
            target_folder = build_course_year_folder(s_intake, s_course, new_sid, s_name, "Enrolled (CoE Issued)")
            ensure_nested_folder(dbx, "/".join(target_folder.split("/")[:-1]))
            if existing_folder and existing_folder.startswith(BASE_DIR) and existing_folder != target_folder:
                try:
                    dbx.files_move_v2(existing_folder, target_folder)
                except dropbox.exceptions.ApiError:
                    pass

            save_master_df(df)
            subj = f"Confirmation of Enrolment (CoE) Issued – {new_sid}"
            body = (
                f"Dear {s_name},\n\n"
                f"We confirm receipt of your tuition deposit. Your Confirmation of Enrolment (CoE) "
                f"has now been issued.\n\n"
                f"Your Official VTI Student ID: {new_sid}\n\n"
                f"Welcome to Vocational Training Institute!\n\n"
                f"Kind regards,\nAdmissions Team\nVocational Training Institute (VTI)"
            )
            ok, msg = send_admissions_email(s_email, subj, body)
            st.success(f"✅ Assigned **{new_sid}** & set status to **Enrolled (CoE Issued)** ({msg})")
            st.rerun()

    with act3:
        if st.button("🚫 Mark as Discontinued", use_container_width=True, key=f"disc_{selected_idx}"):
            s_name = clean_val(row["full_name"]) or "Student"
            s_intake = clean_val(row["intake_date"]) or "2026"
            s_course = clean_val(row["course_applied"]) or "General Course"
            curr_sid = clean_val(row["student_id"]).upper()

            df.at[selected_idx, "application_status"] = "Discontinued"
            df.at[selected_idx, "last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")

            existing_folder = find_student_folder(dbx, curr_sid, s_name)
            disc_target = build_course_year_folder(s_intake, s_course, curr_sid, s_name, "Discontinued")
            ensure_nested_folder(dbx, "/".join(disc_target.split("/")[:-1]))
            if existing_folder and existing_folder.startswith(BASE_DIR) and existing_folder != disc_target:
                try:
                    dbx.files_move_v2(existing_folder, disc_target)
                except dropbox.exceptions.ApiError:
                    pass

            save_master_df(df)
            st.warning(f"Status updated to **Discontinued** & moved folder to `{disc_target}`.")
            st.rerun()

    with act4:
        confirm_del = st.checkbox("Confirm delete", key=f"chk_del_{selected_idx}")
        if st.button("🗑️ Delete Student", use_container_width=True, key=f"del_{selected_idx}", disabled=not confirm_del):
            s_name = clean_val(row["full_name"]) or "Student"
            curr_sid = clean_val(row["student_id"]).upper()

            existing_folder = find_student_folder(dbx, curr_sid, s_name)
            if existing_folder and existing_folder.startswith(BASE_DIR):
                try:
                    dbx.files_delete_v2(existing_folder)
                except dropbox.exceptions.ApiError:
                    pass

            df = df.drop(index=selected_idx).reset_index(drop=True)
            save_master_df(df)
            st.success(f"🗑️ Deleted **{s_name}** from the master register and Dropbox.")
            st.rerun()

    st.markdown("#### 📁 Uploaded Documents in Dropbox")
    matched_folder = find_student_folder(dbx, row["student_id"], row["full_name"])

    if not matched_folder:
        st.info(
            f"No folder found yet in `VTI-New-Student` or `Student Details` for "
            f"**{row['student_id'] or 'No ID'} — {row['full_name']}**."
        )
    else:
        st.caption(f"Connected Folder: `{matched_folder}`")
        try:
            doc_entries = [
                e for e in list_all_entries(dbx, matched_folder, recursive=True)
                if isinstance(e, dropbox.files.FileMetadata)
            ]
            if not doc_entries:
                st.info(f"No files found inside `{matched_folder}`.")
            else:
                for d_idx, f_meta in enumerate(doc_entries):
                    col_f1, col_f2 = st.columns([4, 1])
                    col_f1.write(f"📄 `{f_meta.name}` ({round(f_meta.size / 1024, 1)} KB)")
                    _, f_res = dbx.files_download(f_meta.path_display)
                    col_f2.download_button(
                        label="Download",
                        data=f_res.content,
                        file_name=f_meta.name,
                        key=f"dl_{selected_idx}_{d_idx}_{f_meta.id}",
                    )
        except dropbox.exceptions.ApiError as e:
            st.error(f"Could not read files from `{matched_folder}`: {e}")

