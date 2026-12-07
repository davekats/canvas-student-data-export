"""Loading and validating the YAML credentials file."""

import yaml


def _load_credentials(path: str) -> dict:
    """Return the YAML configuration as a dict, or an empty dict if the file is missing."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.full_load(f) or {}
    except FileNotFoundError:
        return {}


def _student_enrollments_only(config: dict) -> bool:
    """Return the student-only course setting, validating that it is a YAML boolean."""
    value = config.get("STUDENT_ENROLLMENTS_ONLY", False)
    if not isinstance(value, bool):
        raise ValueError("STUDENT_ENROLLMENTS_ONLY must be true or false")
    return value
