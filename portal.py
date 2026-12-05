import base64
from datetime import datetime
import io
from pathlib import Path
import re
from google import genai
from google.genai import types
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import streamlit as st
from dropbox_sync import (
    download_bytes_from_dropbox,
    get_secret,
    upload_bytes_to_dropbox,
)
from schema import DocumentData

BASE_DIR = Path(__file__).resolve().parent
LOGO_PATH = BASE_DIR / "vti_logo.png"
DROPBOX_EXCEL_PATH = "/extracted_data.xlsx"

MODELS = ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
FIELD_KEYS = list(DocumentData.model_fields.keys())
HEADERS = [key.replace("_", " ").title() for key in FIELD_KEYS]

st.set_page_config(
    page_title="Vocational Training Institute | Admissions Portal",
    page_icon="🎓",
    layout="centered",
)


def get_logo_html() -> str:
    if LOGO_PATH.exists():
        b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode("utf-8")
        return f'<img src="data:image/png;base64,{b64}" alt="Vocational Training Institute" style="height: 85px; width: auto; display: block;">'
    return "<strong style='color:#0F2C59;font-size:1.1rem;'>Vocational Training Institute</strong>"


logo_img_html = get_logo_html()

st.markdown(
    f"""
    <style>
    .vti-header {{
        background: linear-gradient(135deg, #0F2C59 0%, #2B1E4A 100%);
        padding: 1.4rem 1.8rem;
        border-radius: 10px;
        border-bottom: 5px solid #E69D00;
        color: #FFFFFF;
        margin-bottom: 1.5rem;
        display: flex;
        align-items: center;
        gap: 1.5rem;
        flex-wrap: wrap;
    }}
    .vti-logo-box {{
        background-color: #FFFFFF;
        padding: 0.55rem 0.9rem;
        border-radius: 8px;
        box-shadow: 0 2px 6px rgba(0,0,0,0.2);
    }}
    .vti-title-area h1 {{
        color: #FFFFFF !important;
        font-size: 1.55rem !important;
        margin: 0 !important;
        padding: 0 !important;
    }}
    .vti-title-area p {{
        color: #FCD34D !important;
        font-size: 0.95rem !important;
        margin: 0.25rem 0 0 0 !important;
        font-weight: 500;
    }}
    .vti-badge {{
        font-size: 0.8rem;
        color: #E2E8F0;
        margin-top: 0.35rem;
    }}
    div.stButton > button[kind="primary"],
    div[data-testid="stFormSubmitButton"] > button {{
        background-color: #0F2C59 !important;
        color: #FFFFFF !important;
        border: 2px solid #E69D00 !important;
        font-weight: 600 !important;
        border-radius: 6px !important;
        padding: 0.5rem 1.5rem !important;
    }}
    div.stButton > button[kind="primary"]:hover,
    div[data-testid="stFormSubmitButton"] > button:hover {{
        background-color: #E69D00 !important;
        color: #0F2C59 !important;
    }}
    .vti-footer {{
        text-align: center;
        color: #64748B;
        font-size: 0.82rem;
        margin-top: 2.5rem;
        padding-top: 1rem;
        border-top: 1px solid #E2E8F0;
    }}
    </style>

    <div class="vti-header">
        <div class="vti-logo-box">{logo_img_html}</div>
        <div class="vti-title-area">
            <h1>Student Admissions Portal</h1>
            <p>More skills, more success! — Education needs Complete Solution</p>
            <div class="vti-badge">RTO 41111 | CRICOS 03487C</div>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)
def sanitize_name(text: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", text).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "Student"


def normalize_id(val) -> str:
    return str(val).strip().upper().replace(" ", "") if val else ""


def normalize_email(val) -> str:
    return str(val).strip().lower() if val else ""


def extract_with_gemini(file_bytes: bytes, mime_type: str, fallback_record: DocumentData) -> DocumentData:
    client = genai.Client(api_key=get_secret("GEMINI_API_KEY"))
    prompt = (
        "Extract all student admission and personal details from this document. "
        "Carefully read printed and handwritten text. Preserve leading zeros in phone numbers."
    )
    for model_name in MODELS:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=[types.Part.from_bytes(data=file_bytes, mime_type=mime_type), prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=DocumentData,
                    temperature=0.1,
                ),
            )
            extracted = DocumentData.model_validate_json(response.text)
            if not extracted.full_name and fallback_record.full_name:
                extracted.full_name = fallback_record.full_name
            if not extracted.email and fallback_record.email:
                extracted.email = fallback_record.email
            if not extracted.passport_number and fallback_record.passport_number:
                extracted.passport_number = fallback_record.passport_number
            return extracted
        except Exception:
            continue
    return fallback_record


def upsert_dropbox_excel(record: DocumentData) -> str:
    excel_bytes = download_bytes_from_dropbox(DROPBOX_EXCEL_PATH)
    if excel_bytes:
        wb = openpyxl.load_workbook(io.BytesIO(excel_bytes))
        ws = wb.active
    else:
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

    data_dict = record.model_dump()
    new_usi = normalize_id(data_dict.get("usi"))
    new_passport = normalize_id(data_dict.get("passport_number"))
    new_email = normalize_email(data_dict.get("email"))

    matched_row = None
    for r in range(2, ws.max_row + 1):
        row_usi = normalize_id(ws.cell(row=r, column=col_map["Usi"]).value)
        row_passport = normalize_id(ws.cell(row=r, column=col_map["Passport Number"]).value)
        row_email = normalize_email(ws.cell(row=r, column=col_map["Email"]).value)
        if (
            (new_usi and new_usi == row_usi)
            or (new_passport and new_passport == row_passport)
            or (new_email and new_email == row_email)
        ):
            matched_row = r
            break

    target_row = matched_row if matched_row else ws.max_row + 1
    for key, header in zip(FIELD_KEYS, HEADERS):
        col_idx = col_map[header]
        new_val = data_dict.get(key)
        existing_val = ws.cell(row=target_row, column=col_idx).value
        if key == "application_status":
            final_val = existing_val if existing_val else "New Application / Docs Received"
        else:
            final_val = new_val if new_val not in (None, "") else existing_val
        cell = ws.cell(row=target_row, column=col_idx)
        if final_val is not None:
            cell.value = str(final_val)
            cell.number_format = "@"

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    for col_idx in range(1, ws.max_column + 1):
        c = ws.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = 24

    out = io.BytesIO()
    wb.save(out)
    upload_bytes_to_dropbox(out.getvalue(), DROPBOX_EXCEL_PATH)
    return str(ws.cell(row=target_row, column=col_map["Full Name"]).value or record.full_name)


def find_existing_student(identifier: str) -> dict | None:
    excel_bytes = download_bytes_from_dropbox(DROPBOX_EXCEL_PATH)
    if not excel_bytes or not identifier.strip():
        return None
    query_clean = normalize_id(identifier)
    query_email = normalize_email(identifier)
    wb = openpyxl.load_workbook(io.BytesIO(excel_bytes), data_only=True)
    ws = wb.active
    headers = [str(ws.cell(row=1, column=c).value or "").strip() for c in range(1, ws.max_column + 1)]
    col_map = {h: idx + 1 for idx, h in enumerate(headers) if h}
    for r in range(2, ws.max_row + 1):
        row_data = {h: str(ws.cell(row=r, column=c_idx).value or "").strip() for h, c_idx in col_map.items()}
        if (
            (query_clean and query_clean == normalize_id(row_data.get("Usi")))
            or (query_clean and query_clean == normalize_id(row_data.get("Passport Number")))
            or (query_email and query_email == normalize_email(row_data.get("Email")))
        ):
            return row_data
    return None
def process_and_upload_file(uploaded_file, student_name: str, prefix: str, fallback: DocumentData) -> str:
    file_bytes = uploaded_file.getvalue()
    mime = uploaded_file.type or "application/pdf"
    record = extract_with_gemini(file_bytes, mime, fallback)
    resolved_name = upsert_dropbox_excel(record)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = Path(uploaded_file.name).suffix.lower()
    folder = sanitize_name(resolved_name or student_name)
    dbx_path = f"/processed_docs/{folder}/{sanitize_name(prefix)}_{timestamp}{ext}"
    upload_bytes_to_dropbox(file_bytes, dbx_path)
    return resolved_name


student_type = st.radio(
    "Select Applicant Type:",
    ["New Student Application", "Existing Student (Upload Docs / $1,500 Deposit Receipt)"],
    horizontal=True,
)
st.divider()

if student_type == "New Student Application":
    st.subheader("New Student Application Packet")
    with st.form("new_student_form", clear_on_submit=True):
        col1, col2 = st.columns(2)
        with col1:
            full_name = st.text_input("Full Legal Name *")
            email = st.text_input("Email Address *")
            course = st.selectbox(
                "Course Selection *",
                [
                    "BSB50420 Diploma of Leadership and Management",
                    "BSB60420 Advanced Diploma of Leadership and Management",
                    "Other / Mechanical & Trade Qualification",
                ],
            )
        with col2:
            passport_no = st.text_input("Passport Number *")
            phone = st.text_input("Mobile Phone Number *")
            intake = st.text_input("Preferred Intake / Start Date")

        st.markdown("#### Upload Required Documents (PDF, JPG, PNG)")
        app_form = st.file_uploader("1. Signed International Student Application Form *", type=["pdf", "png", "jpg", "jpeg"])
        passport_file = st.file_uploader("2. Passport Bio Page *", type=["pdf", "png", "jpg", "jpeg"])
        edu_docs = st.file_uploader("3. Academic Transcripts / Certificates", type=["pdf", "png", "jpg", "jpeg"], accept_multiple_files=True)
        english_test = st.file_uploader("4. English Proficiency Test (IELTS / PTE / TOEFL)", type=["pdf", "png", "jpg", "jpeg"])
        oshc_doc = st.file_uploader("5. OSHC Health Cover Certificate (if available)", type=["pdf", "png", "jpg", "jpeg"])

        submitted = st.form_submit_button("Submit VTI Application Packet")

        if submitted:
            if not full_name or not email or not passport_no or not app_form:
                st.error("Please fill in all required (*) fields and attach your Application Form.")
            else:
                with st.spinner("Extracting details and uploading securely to VTI Dropbox..."):
                    fallback = DocumentData(
                        document_type="International Student Application Form",
                        full_name=full_name,
                        email=email,
                        passport_number=passport_no,
                        phone_number=phone,
                        course_or_program=course,
                        intake_date=intake,
                    )
                    items = [(app_form, "ApplicationForm")]
                    if passport_file:
                        items.append((passport_file, "Passport"))
                    for idx, doc in enumerate(edu_docs, start=1):
                        items.append((doc, f"EducationDoc{idx}"))
                    if english_test:
                        items.append((english_test, "EnglishTest"))
                    if oshc_doc:
                        items.append((oshc_doc, "OSHC"))

                    for f_obj, tag in items:
                        process_and_upload_file(f_obj, full_name, tag, fallback)

                st.success(f"✅ Thank you, **{full_name}**! Submitted {len(items)} document(s) to VTI Admissions.")

else:
    st.subheader("Existing Student Portal")
    lookup_id = st.text_input("Enter your Email Address, Passport Number, or USI to verify your record:")

    if lookup_id:
        student = find_existing_student(lookup_id)
        if not student:
            st.warning("No existing VTI record matched that Email, Passport, or USI. Please check your details or submit a New Student Application.")
        else:
            st.success(f"Welcome back, **{student.get('Full Name', 'Student')}**!")
            st.info(f"**Current Application Status:** {student.get('Application Status', 'In Review')}")

            with st.form("existing_student_form", clear_on_submit=True):
                upload_category = st.selectbox(
                    "What are you uploading today?",
                    [
                        "Signed Offer & Fee Agreement + $1,500 Deposit Receipt",
                        "Missing / Requested Supporting Documents",
                        "Updated Passport / Visa / OSHC",
                    ],
                )
                extra_files = st.file_uploader("Select File(s) to Upload (PDF, JPG, PNG) *", type=["pdf", "png", "jpg", "jpeg"], accept_multiple_files=True)
                submit_existing = st.form_submit_button("Upload Documents to VTI")

                if submit_existing:
                    if not extra_files:
                        st.error("Please attach at least one document before submitting.")
                    else:
                        with st.spinner("Uploading documents to VTI Dropbox..."):
                            s_name = student.get("Full Name") or lookup_id
                            fallback = DocumentData(
                                document_type=upload_category,
                                full_name=s_name,
                                email=student.get("Email"),
                                passport_number=student.get("Passport Number"),
                                usi=student.get("Usi"),
                            )
                            for idx, f in enumerate(extra_files, start=1):
                                process_and_upload_file(f, s_name, f"{upload_category}_{idx}", fallback)
                        st.success(f"✅ Uploaded {len(extra_files)} file(s) for **{s_name}**!")

st.markdown(
    """
    <div class="vti-footer">
        © Vocational Training Institute. All Rights Reserved. | RTO 41111 | CRICOS 03487C
    </div>
    """,
    unsafe_allow_html=True,
)
