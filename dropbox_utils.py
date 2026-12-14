import io
import re
from datetime import datetime

import dropbox
import pandas as pd
import streamlit as st
from dropbox.common import PathRoot

BASE_DIR = "/VTI 2026/VTI-New-Student"
EXCEL_PATH = f"{BASE_DIR}/extracted_data.xlsx"
PROCESSED_DIR = BASE_DIR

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

def is_valid_value(val) -> bool:
    if val is None:
        return False
    s = str(val).strip()
    return s.lower() not in {"", "n/a", "na", "none", "null", "nan", "unknown"}

def sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", str(name or "Unknown")).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "Unknown"

def sanitize_folder_label(label: str, fallback: str = "General") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', "-", str(label or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or fallback

def normalize_id(val) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(val or "").upper())

def normalize_email(val) -> str:
    return str(val or "").strip().lower()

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

def extract_intake_year(intake_date: str) -> str:
    m = re.search(r"(20\d{2})", str(intake_date or ""))
    return m.group(1) if m else str(datetime.now().year)

def build_student_archive_dir(
    intake_date: str,
    course_applied: str,
    student_name: str,
    student_id: str = "",
) -> str:
    year_str = extract_intake_year(intake_date)
    course_clean = sanitize_folder_label(course_applied, fallback="General Course")
    course_folder = f"{course_clean} ({year_str})" if f"({year_str})" not in course_clean else course_clean
    term_folder = sanitize_folder_label(intake_date, fallback=f"{year_str} - General Intake")
    s_clean = sanitize_name(student_name)
    sid_clean = normalize_id(student_id)
    student_folder = f"{sid_clean}_{s_clean}" if sid_clean else s_clean
    return f"{BASE_DIR}/{course_folder}/{term_folder}/{student_folder}"

def ensure_folder_path(dbx: dropbox.Dropbox, full_path: str):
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

def upload_bytes(data: bytes, dropbox_path: str):
    dbx = get_dbx()
    parent = "/".join(dropbox_path.split("/")[:-1])
    if parent:
        ensure_folder_path(dbx, parent)
    dbx.files_upload(data, dropbox_path, mode=dropbox.files.WriteMode.overwrite)
def load_master_df() -> pd.DataFrame:
    dbx = get_dbx()
    ensure_folder_path(dbx, BASE_DIR)
    try:
        _, res = dbx.files_download(EXCEL_PATH)
        df = pd.read_excel(io.BytesIO(res.content), dtype=str).fillna("")
    except dropbox.exceptions.ApiError:
        return pd.DataFrame(columns=COLUMNS)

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
        fn = str(r.get("full_name", "")).strip()
        f1 = str(r.get("first_name", "")).strip()
        f2 = str(r.get("middle_name", "")).strip()
        f3 = str(r.get("surname", "")).strip()
        if fn and not f1 and not f3:
            p1, p2, p3 = split_full_name(fn)
            clean_df.at[idx, "first_name"] = p1
            clean_df.at[idx, "middle_name"] = p2
            clean_df.at[idx, "surname"] = p3
        elif (f1 or f3) and not fn:
            clean_df.at[idx, "full_name"] = join_name_parts(f1, f2, f3)

    return clean_df[COLUMNS]

def get_all_students() -> list[dict]:
    df = load_master_df()
    records = []
    for _, row in df.iterrows():
        d = {col.replace("_", " ").title(): str(row[col]).strip() for col in COLUMNS}
        records.append(d)
    return records
def upsert_student_record(
    doc,
    override_fields: dict | None = None,
    force_status: str | None = None,
) -> tuple[str, str]:
    dbx = get_dbx()
    df = load_master_df()
    record = doc.model_dump() if hasattr(doc, "model_dump") else dict(doc)

    if override_fields:
        for k, v in override_fields.items():
            if is_valid_value(v):
                record[k] = str(v).strip()

    fn = str(record.get("full_name", "")).strip()
    if fn and not is_valid_value(record.get("first_name")):
        p1, p2, p3 = split_full_name(fn)
        record["first_name"], record["middle_name"], record["surname"] = p1, p2, p3
    elif is_valid_value(record.get("first_name")) or is_valid_value(record.get("surname")):
        record["full_name"] = join_name_parts(
            record.get("first_name", ""),
            record.get("middle_name", ""),
            record.get("surname", ""),
        )

    sid = normalize_id(record.get("student_id"))
    usi = normalize_id(record.get("usi"))
    passport = normalize_id(record.get("passport_number"))
    email = normalize_email(record.get("email"))
    full_name = str(record.get("full_name", "")).strip()

    match_idx = None
    for idx, row in df.iterrows():
        if sid and normalize_id(row.get("student_id")) == sid:
            match_idx = idx
            break
        if usi and normalize_id(row.get("usi")) == usi:
            match_idx = idx
            break
        if passport and normalize_id(row.get("passport_number")) == passport:
            match_idx = idx
            break
        if email and normalize_email(row.get("email")) == email:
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
                elif not is_valid_value(df.at[match_idx, col]):
                    df.at[match_idx, col] = "Pending Review"
                continue
            new_val = str(record.get(col, "")).strip() if is_valid_value(record.get(col)) else ""
            if new_val:
                df.at[match_idx, col] = new_val
        resolved_sid = str(df.at[match_idx, "student_id"]).strip()
        resolved_name = str(df.at[match_idx, "full_name"]).strip() or full_name
    else:
        new_row = {
            col: (str(record.get(col, "")).strip() if is_valid_value(record.get(col)) else "")
            for col in COLUMNS
        }
        new_row["student_id"] = sid
        new_row["full_name"] = full_name
        new_row["application_status"] = force_status or "Pending Review"
        new_row["created_at"] = now_str
        new_row["last_updated"] = now_str
        df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
        resolved_sid = sid
        resolved_name = full_name

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df[COLUMNS].fillna("").to_excel(writer, index=False, sheet_name="Students")
    buf.seek(0)
    dbx.files_upload(buf.read(), EXCEL_PATH, mode=dropbox.files.WriteMode.overwrite)

    return resolved_sid or "Pending CoE", resolved_name
