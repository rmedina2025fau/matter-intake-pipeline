"""C4 Configuration Registry. Every model job records CONFIG['config_version'] (NFR-17).
Changing anything here means a new version ID, approved by the office administrator."""

CONFIG = {
    "config_version": "c4-2026-12-06.1",
    "schema_version": "schema-1",
    "prompt_version": "prompts-1",
    "rules_version": "rules-1",
    "low_confidence_threshold": 0.6,
    "max_model_attempts": 3,  # first try + 2 retries (A2 7.7)
}

DOC_TYPES = ["intake_form", "incident_description", "medical_note", "email",
             "court_filing", "insurer_communication"]

# Required-field schema owned by the office administrator (FR-06).
REQUIRED_FIELDS = ["client_name", "incident_date", "incident_location", "injury", "first_treatment_date"]
# Repeatable events need an event key (provider + date) for identity (FR-20).
REPEATABLE_FIELDS = ["provider_visit"]
FIELDS = REQUIRED_FIELDS + REPEATABLE_FIELDS + ["claim_number"]
