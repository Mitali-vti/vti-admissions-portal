from datetime import datetime
import os
from pathlib import Path
from google import genai
from google.genai import types
import streamlit as st
from dropbox_utils import (
    PROCESSED_DIR,
    build_student_archive_dir,
    ensure_folder_path,
    get_all_students,
    get_dbx,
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

MODELS = ["gemini-3.5-flash-lite", "gemini-3.5-flash"]

def get_gemini_client():
    api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    return genai.Client(api_key=api_key) if api_key else genai.Client()

def extract_from_uploaded_file(uploaded_file, doc_label: str) -> DocumentData:
    client = get_gemini_client()
    suffix = Path(uploaded_file.name).suffix.lower()
    mime_map = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }
    mime_type = mime_map.get(suffix, "application/pdf")
    file_bytes = uploaded_file.getvalue()

    prompt = (
        f"Extract all student admission and personal details from this {doc_label}. "
        "Carefully read both printed text and handwritten entries. "
        "Return null for any optional field not present in the document. "
        "Preserve leading zeros in phone numbers and postcodes."
    )

    for model_name in MODELS:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                    prompt,
                ],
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
) -> tuple[str, str]:
    record = extract_from_uploaded_file(uploaded_file, doc_label)
    resolved_sid, resolved_name = upsert_student_record(
        record,
        override_fields=override_fields,
        force_status=force_status,
    )
    target_dir = build_student_archive_dir(
        intake_date=override_fields.get("intake_date") or record.intake_date or "",
        course_applied=override_fields.get("course_applied") or record.course_applied or "",
        student_name=resolved_name,
        student_id="" if resolved_sid == "Pending CoE" else resolved_sid,
    )
    course_root_dir = "/".join(target_dir.split("/")[:4])
    ensure_folder_path(get_dbx(), f"{course_root_dir}/Discontinued")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = Path(uploaded_file.name).suffix.lower() or ".pdf"
    clean_prefix = sanitize_name(doc_label)
    dropbox_dest = f"{target_dir}/{clean_prefix}_{timestamp}{ext}"
    upload_bytes(uploaded_file.getvalue(), dropbox_dest)
    return resolved_sid, resolved_name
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
        name_c1, name_c2, name_c3 = st.columns(3)
        with name_c1:
            first_name = st.text_input("First Name (Given Name) *")
        with name_c2:
            middle_name = st.text_input("Middle Name (Optional)")
        with name_c3:
            surname = st.text_input("Surname (Family Name) *")

        col1, col2 = st.columns(2)
        with col1:
            email = st.text_input("Email Address *")
            course_choice = st.selectbox("Course Selection *", COURSE_OPTIONS)
        with col2:
            passport_no = st.text_input("Passport Number *")
            phone = st.text_input("Mobile Phone Number *")

        col3, col4 = st.columns(2)
        with col3:
            intake_choice = st.selectbox("Preferred Intake Year / Term *", INTAKE_OPTIONS)
        with col4:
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
            if not first_name.strip() or not surname.strip() or not email.strip() or not passport_no.strip() or not app_form:
                st.error("Please fill in First Name, Surname, Email, Passport Number, and upload the Application Form.")
            else:
                name_parts = [first_name.strip(), middle_name.strip(), surname.strip()]
                combined_full_name = " ".join(part for part in name_parts if part)

                overrides = {
                    "first_name": first_name.strip(),
                    "middle_name": middle_name.strip(),
                    "surname": surname.strip(),
                    "full_name": combined_full_name,
                    "email": email.strip(),
                    "passport_number": passport_no.strip().upper(),
                    "phone_number": phone.strip(),
                    "course_applied": course_choice,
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

                assigned_sid = ""
                with st.spinner("Uploading and extracting documents with VTI AI..."):
                    for f_obj, label in uploads:
                        assigned_sid, _ = process_and_archive(f_obj, label, overrides)

                st.success(
                    f"✅ Thank you, **{combined_full_name}**! Assigned Student ID: **{assigned_sid}**. Submitted {len(uploads)} document(s) to VTI Admissions."
                )
else:
    st.subheader("Existing Student Document & Payment Upload")
    lookup_query = st.text_input("Enter your Email Address, Passport Number, USI, or VTI Student ID:")

    if lookup_query.strip():
        q_norm = normalize_id(lookup_query)
        q_email = normalize_email(lookup_query)
        all_students = get_all_students()
        matched = None
        for row in all_students:
            if (
                (q_norm and q_norm in {
                    normalize_id(row.get("Student Id")),
                    normalize_id(row.get("Passport Number")),
                    normalize_id(row.get("Usi")),
                })
                or (q_email and q_email == normalize_email(row.get("Email")))
            ):
                matched = row
                break

        if not matched:
            st.warning("No matching student record found. Please check your Student ID, Passport Number, or Email.")
        else:
            st.info(
                f"Found Record: **{matched.get('Full Name', '')}** (`{matched.get('Student Id', '')}`) — Current Status: **{matched.get('Application Status', '')}**"
            )
            with st.form("existing_student_form", clear_on_submit=True):
                doc_category = st.selectbox(
                    "Document Type Being Uploaded:",
                    [
                        "Missing Application Document",
                        "Signed Offer Letter & $1,500 Deposit Receipt",
                        "OSHC Health Cover Certificate",
                        "English Proficiency Test",
                        "Other Supporting Document",
                    ],
                )
                extra_files = st.file_uploader(
                    "Upload File(s) (PDF, JPG, PNG) *",
                    type=["pdf", "png", "jpg", "jpeg"],
                    accept_multiple_files=True,
                )
                upload_btn = st.form_submit_button("Upload Documents", type="primary")

                if upload_btn:
                    if not extra_files:
                        st.error("Please attach at least one file.")
                    else:
                        new_status = (
                            "Signed Offer & $1,500 Deposit Received"
                            if "Deposit" in doc_category
                            else None
                        )
                        overrides = {
                            "student_id": matched.get("Student Id", ""),
                            "full_name": matched.get("Full Name", ""),
                            "passport_number": matched.get("Passport Number", ""),
                            "email": matched.get("Email", ""),
                            "course_applied": matched.get("Course Applied", ""),
                            "intake_date": matched.get("Intake Date", ""),
                        }
                        with st.spinner("Uploading and updating your VTI record..."):
                            for idx, f_obj in enumerate(extra_files, start=1):
                                process_and_archive(
                                    f_obj,
                                    f"{sanitize_name(doc_category)}_{idx}",
                                    overrides,
                                    force_status=new_status,
                                )
                        st.success("✅ Documents uploaded and merged into your VTI record!")
