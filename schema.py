from typing import Optional
from pydantic import BaseModel, Field


class DocumentData(BaseModel):
    document_type: str = Field(
        description="Type of document, e.g., International Student Application Form, Passport, OSHC, English Test, Offer Letter, Deposit Receipt"
    )
    application_status: Optional[str] = Field(
        default="New Application / Docs Received",
        description="Leave as 'New Application / Docs Received' for new applications",
    )
    student_id: Optional[str] = Field(
        default=None,
        description="VTI Student ID code if present (e.g., VTI26M100)",
    )
    full_name: str = Field(
        description="Applicant's full legal name (given name and family name)"
    )
    date_of_birth: Optional[str] = Field(
        default=None, description="Date of birth formatted as YYYY-MM-DD"
    )
    nationality: Optional[str] = Field(
        default=None,
        description="Applicant's nationality or country of citizenship",
    )
    passport_number: Optional[str] = Field(
        default=None, description="Passport number (uppercase, no spaces)"
    )
    usi: Optional[str] = Field(
        default=None,
        description="Unique Student Identifier (USI) number (10-character alphanumeric)",
    )
    # Applicant Personal Contact Details
    email: Optional[str] = Field(
        default=None, description="Applicant's primary email address"
    )
    phone_number: Optional[str] = Field(
        default=None,
        description="Applicant's primary phone or mobile number (preserve leading zeros)",
    )
    # Contact Details in Australia
    australian_street_address: Optional[str] = Field(
        default=None, description="Street address in Australia"
    )
    australian_suburb_city: Optional[str] = Field(
        default=None, description="Suburb or city in Australia"
    )
    australian_state: Optional[str] = Field(
        default=None,
        description="Australian state or territory (e.g., VIC, NSW, QLD)",
    )
    australian_postcode: Optional[str] = Field(
        default=None, description="4-digit Australian postcode"
    )
    australian_phone: Optional[str] = Field(
        default=None,
        description="Australian mobile or landline phone number if listed separately",
    )
    # Emergency Contact Details
    emergency_contact_name: Optional[str] = Field(
        default=None, description="Full name of the emergency contact person"
    )
    emergency_contact_relationship: Optional[str] = Field(
        default=None,
        description="Relationship of emergency contact to the applicant",
    )
    emergency_contact_phone: Optional[str] = Field(
        default=None,
        description="Phone or mobile number of the emergency contact",
    )
    emergency_contact_email: Optional[str] = Field(
        default=None,
        description="Email address of the emergency contact if listed",
    )
    # Course & Cohort Details
    course_applied: Optional[str] = Field(
        default=None,
        description="Course, degree, or program applied for including course code (e.g., BSB80120 - Graduate Diploma of Management (Learning))",
    )
    course_or_program: Optional[str] = Field(
        default=None,
        description="Course, degree, or program applied for including course code",
    )
    intake_date: Optional[str] = Field(
        default=None, description="Intake year and term or proposed start date"
    )
    campus_location: Optional[str] = Field(
        default=None, description="Study campus or region (e.g., Melbourne, East Coast, Sydney)"
    )
    application_date: Optional[str] = Field(
        default=None,
        description="Date the form was signed or submitted (YYYY-MM-DD)",
    )
    confidence_notes: str = Field(
        default="Clear",
        description="Note any blurry, handwritten, or blank fields here, otherwise 'Clear'",
    )

