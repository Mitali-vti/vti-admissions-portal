from datetime import datetime
import io
import os
import re
import dropbox
from dropbox.common import PathRoot
import openpyxl
from openpyxl.styles import Font, PatternFill
import streamlit as st
from schema import DocumentData

TEAM_ROOT_ID = "2575878067"
BASE_DIR = "/VTI 2026/VTI-New-Student"
EXCEL_PATH = f"{BASE_DIR}/extracted_data.xlsx"
PROCESSED_DIR = f"{BASE_DIR}/processed_docs"
LEGACY_STUDENT_DIR = "/VTI 2026/Student Details"

HEADERS = [
    "Student Id",
    "Application Status",
    "Full Name",
    "Date Of Birth",
    "Nationality",
    "Passport Number",
    "Usi",
    "Email",
    "Phone Number",
    "Australian Street Address",
    "Australian Suburb City",
    "Australian State",
    "Australian Postcode",
    "Australian Phone",
    "Emergency Contact Name",
    "Emergency Contact Relationship",
    "Emergency Contact Phone",
    "Emergency Contact Email",
    "Course Or Program",
    "Intake Date",
    "Campus Location",
    "Application Date",
    "Document Type",
    "Confidence Notes",
    "Last Updated",
]

FIELD_TO_HEADER = {
    "student_id": "Student Id",
    "application_status": "Application Status",
    "full_name": "Full Name",
    "date_of_birth": "Date Of Birth",
    "nationality": "Nationality",
    "passport_number": "Passport Number",
    "usi": "Usi",
    "email": "Email",
    "phone_number": "Phone Number",
    "australian_street_address": "Australian Street Address",
    "australian_suburb_city": "Australian Suburb City",
    "australian_state": "Australian State",
    "australian_postcode": "Australian Postcode",
    "australian_phone": "Australian Phone",
    "emergency_contact_name": "Emergency Contact Name",
    "emergency_contact_relationship": "Emergency Contact Relationship",
    "emergency_contact_phone": "Emergency Contact Phone",
    "emergency_contact_email": "Emergency Contact Email",
    "course_or_program": "Course Or Program",
    "intake_date": "Intake Date",
    "campus_location": "Campus Location",
    "application_date": "Application Date",
    "document_type": "Document Type",
    "confidence_notes": "Confidence Notes",
}


def get_secret(key: str, default: str = "") -> str:
    try:
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, default)


def get_dbx() -> dropbox.Dropbox:
    dbx = dropbox.Dropbox(
        oauth2_refresh_token=get_secret("DROPBOX_REFRESH_TOKEN"),
        app_key=get_secret("DROPBOX_APP_KEY"),
        app_secret=get_secret("DROPBOX_APP_SECRET"),
    )
    return dbx.with_path_root(PathRoot.root(TEAM_ROOT_ID))


def ensure_folder(dbx: dropbox.Dropbox, folder_path: str):
    try:
        dbx.files_get_metadata(folder_path)
    except dropbox.exceptions.ApiError:
        try:
            dbx.files_create_folder_v2(folder_path)
        except dropbox.exceptions.ApiError:
            pass


def upload_bytes(data: bytes, dropbox_path: str):
    dbx = get_dbx()
    parent = os.path.dirname(dropbox_path)
    if parent and parent != "/":
        ensure_folder(dbx, parent)
    dbx.files_upload(data, dropbox_path, mode=dropbox.files.WriteMode.overwrite)


def download_bytes(dropbox_path: str) -> bytes | None:
    dbx = get_dbx()
    try:
        _, res = dbx.files_download(dropbox_path)
        return res.content
    except dropbox.exceptions.ApiError:
        return None


def list_student_files(student_folder_name: str) -> list[str]:
    dbx = get_dbx()
    folder_path = f"{PROCESSED_DIR}/{student_folder_name}"
    try:
        res = dbx.files_list_folder(folder_path)
        return sorted(
            e.name for e in res.entries if isinstance(e, dropbox.files.FileMetadata)
        )
    except dropbox.exceptions.ApiError:
        return []


def sanitize_name(text: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]+', "_", str(text or "").strip())
    return re.sub(r"\s+", "_", cleaned) or "Unknown"


def is_valid_value(val) -> bool:
    if val is None:
        return False
    s = str(val).strip().lower()
    return s not in {"", "none", "null", "n/a", "na", "unknown", "unidentified_student"}


def normalize_email(val) -> str:
    return str(val or "").strip().lower()


def normalize_id(val) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", str(val or "")).upper()
def _load_or_create_workbook(dbx: dropbox.Dropbox) -> openpyxl.Workbook:
    ensure_folder(dbx, BASE_DIR)
    old_rows = []
    needs_rebuild = False

    try:
        _, res = dbx.files_download(EXCEL_PATH)
        wb = openpyxl.load_workbook(io.BytesIO(res.content))
        ws = wb.active
        existing_headers = (
            [str(cell.value or "").strip() for cell in ws[1]] if ws.max_row >= 1 else []
        )
        if existing_headers != HEADERS:
            needs_rebuild = True
            for r in range(2, ws.max_row + 1):
                row_dict = {}
                for c_idx, h in enumerate(existing_headers, start=1):
                    if h:
                        row_dict[h] = ws.cell(row=r, column=c_idx).value
                doc_type = str(row_dict.get("Document Type") or "").strip().lower()
                if any(row_dict.values()) and "implementation guide" not in doc_type:
                    old_rows.append(row_dict)
    except dropbox.exceptions.ApiError:
        needs_rebuild = True

    if needs_rebuild:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Admissions"
        for c_idx, h in enumerate(HEADERS, start=1):
            cell = ws.cell(row=1, column=c_idx, value=h)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill(
                start_color="1F4E78", end_color="1F4E78", fill_type="solid"
            )
        for r_idx, row_dict in enumerate(old_rows, start=2):
            for c_idx, h in enumerate(HEADERS, start=1):
                val = row_dict.get(h)
                if val is not None and str(val).strip() != "":
                    ws.cell(row=r_idx, column=c_idx, value=val)
        _save_workbook(dbx, wb)

    return wb


def _save_workbook(dbx: dropbox.Dropbox, wb: openpyxl.Workbook):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    dbx.files_upload(buf.getvalue(), EXCEL_PATH, mode=dropbox.files.WriteMode.overwrite)


def _generate_next_student_id(ws, col_idx: dict) -> str:
    max_num = 172
    sid_col = col_idx.get("Student Id", 1)
    for r in range(2, ws.max_row + 1):
        val = str(ws.cell(row=r, column=sid_col).value or "").strip().upper()
        m = re.match(r"^VTI26M(\d+)$", val)
        if m:
            num = int(m.group(1))
            if num > max_num:
                max_num = num
    return f"VTI26M{max_num + 1}"


def upsert_student_record(
    doc: DocumentData,
    override_fields: dict | None = None,
    force_status: str | None = None,
) -> tuple[str, str]:
    dbx = get_dbx()
    wb = _load_or_create_workbook(dbx)
    ws = wb.active
    col_idx = {h: i + 1 for i, h in enumerate(HEADERS)}

    merged = doc.model_dump()
    if override_fields:
        for k, v in override_fields.items():
            if is_valid_value(v):
                merged[k] = v

    if force_status:
        merged["application_status"] = force_status
    elif not is_valid_value(merged.get("application_status")):
        merged["application_status"] = "New Application / Docs Received"

    in_sid = normalize_id(merged.get("student_id"))
    in_usi = normalize_id(merged.get("usi"))
    in_pass = normalize_id(merged.get("passport_number"))
    in_email = normalize_email(merged.get("email"))
    in_name = sanitize_name(merged.get("full_name")).lower()

    target_row = None
    for r in range(2, ws.max_row + 1):
        r_sid = normalize_id(ws.cell(row=r, column=col_idx["Student Id"]).value)
        r_usi = normalize_id(ws.cell(row=r, column=col_idx["Usi"]).value)
        r_pass = normalize_id(ws.cell(row=r, column=col_idx["Passport Number"]).value)
        r_email = normalize_email(ws.cell(row=r, column=col_idx["Email"]).value)
        r_name = sanitize_name(ws.cell(row=r, column=col_idx["Full Name"]).value).lower()

        if (
            (in_sid and in_sid == r_sid)
            or (in_usi and in_usi == r_usi)
            or (in_pass and in_pass == r_pass)
            or (in_email and in_email == r_email)
            or (in_name not in {"", "unknown", "unidentified_student"} and in_name == r_name)
        ):
            target_row = r
            break

    if target_row is None:
        target_row = ws.max_row + 1
        if not is_valid_value(merged.get("student_id")):
            merged["student_id"] = _generate_next_student_id(ws, col_idx)

    for field_key, header_name in FIELD_TO_HEADER.items():
        c = col_idx[header_name]
        existing_val = ws.cell(row=target_row, column=c).value
        new_val = merged.get(field_key)

        if field_key == "application_status" and force_status:
            ws.cell(row=target_row, column=c).value = force_status
        elif override_fields and field_key in override_fields and is_valid_value(override_fields[field_key]):
            ws.cell(row=target_row, column=c).value = str(override_fields[field_key]).strip()
        elif is_valid_value(new_val) and (
            not is_valid_value(existing_val) or field_key in {"document_type", "confidence_notes"}
        ):
            ws.cell(row=target_row, column=c).value = str(new_val).strip()

    if not is_valid_value(ws.cell(row=target_row, column=col_idx["Student Id"]).value):
        ws.cell(row=target_row, column=col_idx["Student Id"]).value = _generate_next_student_id(ws, col_idx)

    ws.cell(row=target_row, column=col_idx["Last Updated"]).value = datetime.now().strftime(
        "%Y-%m-%d %H:%M"
    )
    resolved_sid = str(ws.cell(row=target_row, column=col_idx["Student Id"]).value or "")
    resolved_name = str(ws.cell(row=target_row, column=col_idx["Full Name"]).value or "Unknown")

    _save_workbook(dbx, wb)
    return resolved_sid, resolved_name


def get_all_students() -> list[dict]:
    dbx = get_dbx()
    wb = _load_or_create_workbook(dbx)
    ws = wb.active
    headers = [str(cell.value or "").strip() for cell in ws[1]]
    records = []
    for r in range(2, ws.max_row + 1):
        row_obj = {"_row_idx": r}
        has_data = False
        for c_idx, h in enumerate(headers, start=1):
            if h:
                val = ws.cell(row=r, column=c_idx).value
                row_obj[h] = "" if val is None else str(val)
                if row_obj[h].strip():
                    has_data = True
        if has_data:
            records.append(row_obj)
    return records


def update_student_status(student_identifier: str, new_status: str) -> bool:
    dbx = get_dbx()
    wb = _load_or_create_workbook(dbx)
    ws = wb.active
    col_idx = {h: i + 1 for i, h in enumerate(HEADERS)}
    target = normalize_id(student_identifier)
    for r in range(2, ws.max_row + 1):
        r_sid = normalize_id(ws.cell(row=r, column=col_idx["Student Id"]).value)
        r_pass = normalize_id(ws.cell(row=r, column=col_idx["Passport Number"]).value)
        r_name = normalize_id(ws.cell(row=r, column=col_idx["Full Name"]).value)
        if target and target in {r_sid, r_pass, r_name}:
            ws.cell(row=r, column=col_idx["Application Status"]).value = new_status
            ws.cell(row=r, column=col_idx["Last Updated"]).value = datetime.now().strftime(
                "%Y-%m-%d %H:%M"
            )
            _save_workbook(dbx, wb)
            return True
    return False
