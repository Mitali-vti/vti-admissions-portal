import os
import dropbox
from dropbox.common import PathRoot
from dotenv import load_dotenv
import streamlit as st

load_dotenv()

BASE_FOLDER = "/VTI 2026/VTI-New-Student"


def get_secret(key: str, default: str = "") -> str:
    """Read from Streamlit Cloud secrets first, then local .env."""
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
    try:
        # Check if /VTI 2026/VTI-New-Student is directly accessible
        dbx.files_get_metadata(BASE_FOLDER)
    except dropbox.exceptions.ApiError:
        try:
            # Locate VTI 2026 shared team folder namespace if not in personal root
            res = dbx.files_list_folder("")
            for entry in res.entries:
                if getattr(entry, "shared_folder_id", None) and entry.name == "VTI 2026":
                    dbx = dbx.with_path_root(
                        PathRoot.namespace_id(entry.shared_folder_id)
                    )
                    break
        except Exception:
            pass
    return dbx


def _resolve_path(dropbox_path: str) -> str:
    """Route all relative paths inside /VTI 2026/VTI-New-Student."""
    if not dropbox_path.startswith("/"):
        dropbox_path = f"/{dropbox_path}"
    if dropbox_path.startswith(BASE_FOLDER):
        return dropbox_path
    return f"{BASE_FOLDER}{dropbox_path}"


def upload_bytes_to_dropbox(data: bytes, dropbox_path: str):
    """Upload bytes to /VTI 2026/VTI-New-Student/<dropbox_path>."""
    full_path = _resolve_path(dropbox_path)
    dbx = get_dbx()
    dbx.files_upload(data, full_path, mode=dropbox.files.WriteMode.overwrite)


def download_bytes_from_dropbox(dropbox_path: str) -> bytes | None:
    """Download file bytes from Dropbox, or return None if not created yet."""
    full_path = _resolve_path(dropbox_path)
    dbx = get_dbx()
    try:
        _, res = dbx.files_download(full_path)
        return res.content
    except dropbox.exceptions.ApiError:
        return None


def list_student_files(student_folder_name: str) -> list[str]:
    """List all archived files for a student in Dropbox."""
    dbx = get_dbx()
    folder_path = _resolve_path(f"/processed_docs/{student_folder_name}")
    try:
        res = dbx.files_list_folder(folder_path)
        return sorted(
            entry.name
            for entry in res.entries
            if isinstance(entry, dropbox.files.FileMetadata)
        )
    except dropbox.exceptions.ApiError:
        return []
