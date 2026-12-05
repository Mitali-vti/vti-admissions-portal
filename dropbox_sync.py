import os
import dropbox
from dotenv import load_dotenv
import streamlit as st

load_dotenv()


def get_secret(key: str, default: str = "") -> str:
    """Read from Streamlit Cloud secrets first, then local .env."""
    try:
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, default)


def get_dbx() -> dropbox.Dropbox:
    return dropbox.Dropbox(
        oauth2_refresh_token=get_secret("DROPBOX_REFRESH_TOKEN"),
        app_key=get_secret("DROPBOX_APP_KEY"),
        app_secret=get_secret("DROPBOX_APP_SECRET"),
    )


def upload_bytes_to_dropbox(data: bytes, dropbox_path: str):
    """Upload bytes to /Apps/VTI-New-Student/<dropbox_path>."""
    if not dropbox_path.startswith("/"):
        dropbox_path = f"/{dropbox_path}"
    dbx = get_dbx()
    dbx.files_upload(data, dropbox_path, mode=dropbox.files.WriteMode.overwrite)


def download_bytes_from_dropbox(dropbox_path: str) -> bytes | None:
    """Download file bytes from Dropbox, or return None if not created yet."""
    if not dropbox_path.startswith("/"):
        dropbox_path = f"/{dropbox_path}"
    dbx = get_dbx()
    try:
        _, res = dbx.files_download(dropbox_path)
        return res.content
    except dropbox.exceptions.ApiError:
        return None


def list_student_files(student_folder_name: str) -> list[str]:
    """List all archived files for a student in Dropbox."""
    dbx = get_dbx()
    folder_path = f"/processed_docs/{student_folder_name}"
    try:
        res = dbx.files_list_folder(folder_path)
        return sorted(
            entry.name
            for entry in res.entries
            if isinstance(entry, dropbox.files.FileMetadata)
        )
    except dropbox.exceptions.ApiError:
        return []
