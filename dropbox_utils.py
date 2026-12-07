import io
import re
import dropbox
from dropbox.common import PathRoot
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import streamlit as st
from schema import DocumentData

BASE_DIR = "/VTI 2026/VTI-New-Student"
EXCEL_PATH = f"{BASE_DIR}/extracted_data.xlsx"
PROCESSED_DIR = f"{BASE_DIR}/processed_docs"
LEGACY_STUDENT_DIR = "/VTI 2026/Student Details"

FIELD_KEYS = list(DocumentData.model_fields.keys())
HEADERS = [key.replace("_", " ").title() for key in FIELD_KEYS]


def get_dbx():
    dbx = dropbox.Dropbox(
        app_key=st.secrets["DROPBOX_APP_KEY"],
        app_secret=st.secrets["DROPBOX_APP_SECRET"],
        oauth2_refresh_token=st.secrets["DROPBOX_REFRESH_TOKEN"],
    )
    account = dbx.users_get_current_account()
    if account.root_info and account.root_info.root_namespace_id:
        dbx = dbx.with_path_root(
            PathRoot.root(account.root_info.root_namespace_id)
        )
    return dbx


def ensure_folder(dbx, folder_path: str):
    try:
        dbx.files_get_metadata(folder_path)
    except dropbox.exceptions.ApiError:
        dbx.files_create_folder_v2(folder_path)


def sanitize_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", str(name or "")).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "Unidentified_Student"


def is_valid_value(val) -> bool:
    if val is None:
        return False
    s = str(val).strip()
    return s != "" and s.upper() not in {"N/A", "NA", "NONE", "NULL", "UNKNOWN"}


def normalize_id(val) -> str:
    if not is_valid_value(val):
        return ""
    return str(val).strip().upper().replace(" ", "")


def normalize_email(val) -> str:
    if not is_valid_value(val):
        return ""
    return str(val).strip().lower()


def upload_bytes(file_bytes: bytes, dropbox_path: str):
    dbx = get_dbx()
    ensure_folder(dbx, BASE_DIR)
    ensure_folder(dbx, PROCESSED_DIR)
    parent_dir = "/".join(dropbox_path.split("/")[:-1])
    if parent_dir:
        ensure_folder(dbx, parent_dir)
    dbx.files_upload(
        file_bytes,
        dropbox_path,
        mode=dropbox.files.WriteMode.overwrite,
    )


def download_bytes(dropbox_path: str) -> bytes:
    dbx = get_dbx()
    _, res = dbx.files_download(dropbox_path)
    return res.content


def style_workbook(ws):
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    for col_idx in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center")
    ws.freeze_panes = "A2"
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = len(str(ws.cell(row=1, column=col_idx).value or ""))
        for row_idx in range(2, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[col_letter].width = min(max_len + 4, 45)


def load_workbook_from_dropbox():
    dbx = get_dbx()
    ensure_folder(dbx, BASE_DIR)
    try:
        _, res = dbx.files_download(EXCEL_PATH)
        wb = openpyxl.load_workbook(io.BytesIO(res.content))
        ws = wb.active
    except dropbox.exceptions.ApiError:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Extracted Students"
        ws.append(HEADERS)
    col_map = {
        str(ws.cell(row=1, column=c).value or "").strip(): c
        for c in range(1, ws.max_column + 1)
        if ws.cell(row=1, column=c).value
    }
    for h in HEADERS:
        if h not in col_map:
            next_col = ws.max_column + 1
            ws.cell(row=1, column=next_col, value=h)
            col_map[h] = next_col
    return wb, ws, col_map


def save_workbook_to_dropbox(wb):
    ws = wb.active
    style_workbook(ws)
    buf = io.BytesIO()
    wb.save(buf)
    upload_bytes(buf.getvalue(), EXCEL_PATH)


def upsert_student_record(
    record: DocumentData,
    override_fields: dict | None = None,
    force_status: str | None = None,
) -> tuple[bool, str]:
    """
    Merge extracted DocumentData with manual portal form overrides.
    Manual overrides always take priority over N/A or blank scan values.
    """
    wb, ws, col_map = load_workbook_from_dropbox()
    data_dict = record.model_dump()

    if override_fields:
        for k, v in override_fields.items():
            if is_valid_value(v):
                data_dict[k] = str(v).strip()

    new_usi = normalize_id(data_dict.get("usi"))
    new_passport = normalize_id(data_dict.get("passport_number"))
    new_email = normalize_email(data_dict.get("email"))
    new_sid = normalize_id(data_dict.get("student_id"))

    matched_row = None
    for r in range(2, ws.max_row + 1):
        row_usi = normalize_id(ws.cell(row=r, column=col_map["Usi"]).value)
        row_passport = normalize_id(ws.cell(row=r, column=col_map["Passport Number"]).value)
        row_email = normalize_email(ws.cell(row=r, column=col_map["Email"]).value)
        row_sid = normalize_id(ws.cell(row=r, column=col_map["Student Id"]).value)
        if (
            (new_usi and new_usi == row_usi)
            or (new_passport and new_passport == row_passport)
            or (new_email and new_email == row_email)
            or (new_sid and new_sid == row_sid)
        ):
            matched_row = r
            break

    is_existing = matched_row is not None
    target_row = matched_row if is_existing else ws.max_row + 1

    for key, header in zip(FIELD_KEYS, HEADERS):
        col_idx = col_map[header]
        new_val = data_dict.get(key)
        existing_val = ws.cell(row=target_row, column=col_idx).value

        if key == "application_status":
            if force_status:
                final_val = force_status
            elif is_valid_value(existing_val):
                final_val = existing_val
            else:
                final_val = "New Application / Docs Received"
        else:
            if is_valid_value(new_val):
                final_val = str(new_val).strip()
            elif is_valid_value(existing_val):
                final_val = str(existing_val).strip()
            else:
                final_val = ""

        cell = ws.cell(row=target_row, column=col_idx)
        cell.value = final_val
        cell.number_format = "@"

    resolved_name = (
        ws.cell(row=target_row, column=col_map["Full Name"]).value
        or data_dict.get("full_name")
        or "Unidentified_Student"
    )
    save_workbook_to_dropbox(wb)
    return is_existing, str(resolved_name)


def get_all_students() -> list[dict]:
    _, ws, col_map = load_workbook_from_dropbox()
    rows = []
    for r in range(2, ws.max_row + 1):
        row_dict = {
            h: str(ws.cell(row=r, column=c_idx).value or "").strip()
            for h, c_idx in col_map.items()
        }
        row_dict["_row_idx"] = r
        if any(v for k, v in row_dict.items() if k != "_row_idx"):
            rows.append(row_dict)
    return rows


def update_student_status(row_idx: int, new_status: str, notes: str = ""):
    wb, ws, col_map = load_workbook_from_dropbox()
    ws.cell(row=row_idx, column=col_map["Application Status"]).value = new_status
    if notes and "Confidence Notes" in col_map:
        existing_note = str(ws.cell(row=row_idx, column=col_map["Confidence Notes"]).value or "").strip()
        ws.cell(row=row_idx, column=col_map["Confidence Notes"]).value = (
            f"{existing_note} | {notes}".strip(" |") if existing_note and existing_note != "Clear" else notes
        )
    save_workbook_to_dropbox(wb)


def list_student_files(student_name: str) -> list[dict]:
    dbx = get_dbx()
    folder_path = f"{PROCESSED_DIR}/{sanitize_name(student_name)}"
    try:
        res = dbx.files_list_folder(folder_path)
        return [
            {"name": entry.name, "path": entry.path_display}
            for entry in res.entries
            if isinstance(entry, dropbox.files.FileMetadata)
        ]
    except dropbox.exceptions.ApiError:
        return []
