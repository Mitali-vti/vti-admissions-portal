from datetime import datetime
import os
from pathlib import Path
import tempfile
from google import genai
from google.genai import types
import streamlit as st
from dropbox_utils import (
    PROCESSED_DIR,
    get_all_students,
    is_valid_value,
    normalize_email,
    normalize_id,
    sanitize_name,
    upload_bytes,
    upsert_student_record,
)
from schema import DocumentData

st.set_page_config(
    page_title="VTI International Student Admissions Portal",
    page_icon="🎓",
    layout="centered",
)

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

INTAKE_OPTIONS = [
    "2026 - Term 1 (Feb)",
    "2026 - Term 2 (May)",
    "2026 - Term 3 (Jul)",
    "2026 - Term 4 (Sep)",
    "2026 - Term 5 (Nov)",
    "2027 - Term 1 (Feb)",
    "2027 - Term 2 (May)",
    "2027 - Term 3 (Jul)",
    "2027 - Term 4 (Sep)",
]

CAMPUS_OPTIONS = [
    "Melbourne",
    "East Coast",
    "Sydney",
    "Adelaide",
    "Brisbane",
    "Online / Blended",
]

MODELS = ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]


def get_gemini_client():
    api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    return genai.Client(api_key=api_key) if api_key else genai.Client()


def extract_from_uploaded_file(uploaded_file, doc_label: str) -> DocumentData:
    client = get_gemini_client()
    suffix = Path(uploaded_file.name).suffix.lower() or ".pdf"
    file_bytes = uploaded_file.getvalue()

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(file_bytes)
        tmp_path = tmp.name

    prompt = (
        f"Extract all student admission and personal details from this {doc_label}. "
        "Carefully read both printed text and handwritten entries. "
        "Return null for any optional field not present in the document. "
        "Preserve leading zeros in phone numbers and postcodes."
    )

    try:
        for model_name in MODELS:
            uploaded_ref = None
            try:
                uploaded_ref = client.files.upload(file=tmp_path)
                response = client.models.generate_content(
                    model=model_name,
                    contents=[uploaded_ref, prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=DocumentData,
                        temperature=0.1,
                    ),
                )
                parsed = DocumentData.model_validate_json(response.text)
                parsed.document_type = doc_label
                return parsed
            except Exception:
                continue
            finally:
                if uploaded_ref:
                    try:
                        client.files.delete(name=uploaded_ref.name)
                    except Exception:
                        pass
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    return DocumentData(
        document_type=doc_label,
        full_name="Unidentified_Student",
        confidence_notes="Manual form fallback used",
    )


def process_and_archive(
    uploaded_file,
    doc_label: str,
    override_fields: dict,
    force_status: str | None = None,
):
    record = extract_from_uploaded_file(uploaded_file, doc_label)
    _, resolved_name = upsert_student_record(
        record,
        override_fields=override_fields,
        force_status=force_status,
    )
    folder_name = sanitize_name(
        override_fields.get("full_name")
        if is_valid_value(override_fields.get("full_name"))
        else resolved_name
    )
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = Path(uploaded_file.name).suffix.lower() or ".pdf"
    clean_prefix = sanitize_name(doc_label)
    dropbox_dest = f"{PROCESSED_DIR}/{folder_name}/{clean_prefix}_{timestamp}{ext}"
    upload_bytes(uploaded_file.getvalue(), dropbox_dest)
    return folder_name
st.title("🎓 Vocational Training Institute (VTI)")
st.caption("RTO 41111 | CRICOS 03487C — International Student Admissions Portal")

student_type = st.radio(
    "Select Applicant Type:",
    [
        "New Student Application",
        "Existing Student (Upload Missing Docs / Signed Offer / $1,500 Deposit)",
    ],
    horizontal=True,
)
st.divider()

if student_type == "New Student Application":
    st.subheader("New Student Application Packet")
    with st.form("new_student_form", clear_on_submit=True):
        col1, col2 = st.columns(2)
        with col1:
            full_name = st.text_input("Full Legal Name (as per Passport) *")
            email = st.text_input("Email Address *")
            course_choice = st.selectbox("Course Selection *", COURSE_OPTIONS)
        with col2:
            passport_no = st.text_input("Passport Number *")
            phone = st.text_input("Mobile Phone Number *")
            intake_choice = st.selectbox("Preferred Intake Year / Term *", INTAKE_OPTIONS)

        campus_choice = st.selectbox("Preferred Campus / Location *", CAMPUS_OPTIONS)

        st.markdown("#### Upload Application Documents (PDF, JPG, PNG)")
        app_form = st.file_uploader(
            "1. Signed International Student Application Form *",
            type=["pdf", "png", "jpg", "jpeg"],
        )
        passport_file = st.file_uploader(
            "2. Passport Bio Page *",
            type=["pdf", "png", "jpg", "jpeg"],
        )
        edu_docs = st.file_uploader(
            "3. Academic Transcripts / Certificates",
            type=["pdf", "png", "jpg", "jpeg"],
            accept_multiple_files=True,
        )
        english_test = st.file_uploader(
            "4. English Proficiency Test (IELTS / PTE / TOEFL)",
            type=["pdf", "png", "jpg", "jpeg"],
        )
        oshc_doc = st.file_uploader(
            "5. OSHC Health Cover Certificate (if available)",
            type=["pdf", "png", "jpg", "jpeg"],
        )

        submitted = st.form_submit_button("Submit Application Packet", type="primary")

        if submitted:
            if not full_name.strip() or not email.strip() or not passport_no.strip() or not app_form:
                st.error("Please fill in Full Legal Name, Email, Passport Number, and upload the Application Form.")
            else:
                overrides = {
                    "full_name": full_name.strip(),
                    "email": email.strip(),
                    "passport_number": passport_no.strip().upper(),
                    "phone_number": phone.strip(),
                    "course_or_program": course_choice,
                    "intake_date": intake_choice,
                    "campus_location": campus_choice,
                }
                uploads = [(app_form, "ApplicationForm")]
                if passport_file:
                    uploads.append((passport_file, "Passport"))
                for idx, doc in enumerate(edu_docs, start=1):
                    uploads.append((doc, f"AcademicDoc_{idx}"))
                if english_test:
                    uploads.append((english_test, "EnglishTest"))
                if oshc_doc:
                    uploads.append((oshc_doc, "OSHC"))

                with st.spinner("Uploading and extracting documents with VTI AI..."):
                    for f_obj, label in uploads:
                        process_and_archive(f_obj, label, overrides)

                st.success(
                    f"✅ Thank you, **{full_name.strip()}**! Submitted {len(uploads)} document(s) to VTI Admissions."
                )

else:
    st.subheader("Existing Student Document & Payment Upload")
    lookup_query = st.text_input("Enter your Email Address, Passport Number, USI, or VTI Student ID:")

    if lookup_query.strip():
        q_clean = normalize_id(lookup_query)
        q_email = normalize_email(lookup_query)
        students = get_all_students()
        matched = None
        for s in students:
            if (
                (q_clean and q_clean == normalize_id(s.get("Usi")))
                or (q_clean and q_clean == normalize_id(s.get("Passport Number")))
                or (q_clean and q_clean == normalize_id(s.get("Student Id")))
                or (q_email and q_email == normalize_email(s.get("Email")))
            ):
                matched = s
                break

        if not matched:
            st.warning("No matching student record found. Please check your details or submit a New Student Application.")
        else:
            st.info(
                f"**Record Found:** {matched.get('Full Name')} | "
                f"**Course:** {matched.get('Course Or Program') or 'N/A'} | "
                f"**Current Status:** {matched.get('Application Status')}"
            )
            with st.form("existing_student_upload_form", clear_on_submit=True):
                doc_category = st.selectbox(
                    "Document Type You Are Uploading:",
                    [
                        "Signed Offer & Fee Agreement + $1,500 Deposit Receipt",
                        "$1,500 Tuition Deposit Receipt",
                        "Signed Offer & Fee Agreement",
                        "Missing / Requested Supporting Document",
                    ],
                )
                extra_files = st.file_uploader(
                    "Select File(s) to Upload (PDF, JPG, PNG) *",
                    type=["pdf", "png", "jpg", "jpeg"],
                    accept_multiple_files=True,
                )
                upload_btn = st.form_submit_button("Upload to My VTI Record", type="primary")

                if upload_btn:
                    if not extra_files:
                        st.error("Please select at least one file to upload.")
                    else:
                        overrides = {
                            "full_name": matched.get("Full Name"),
                            "email": matched.get("Email"),
                            "passport_number": matched.get("Passport Number"),
                            "usi": matched.get("Usi"),
                            "student_id": matched.get("Student Id"),
                        }
                        new_status = (
                            "Signed Offer & $1,500 Receipt Uploaded"
                            if "Deposit" in doc_category or "Offer" in doc_category
                            else None
                        )
                        with st.spinner("Uploading files to your student record..."):
                            for idx, f_obj in enumerate(extra_files, start=1):
                                process_and_archive(
                                    f_obj,
                                    f"{doc_category}_{idx}",
                                    overrides,
                                    force_status=new_status,
                                )
                        st.success("✅ Documents uploaded and linked to your VTI Admissions profile!")
