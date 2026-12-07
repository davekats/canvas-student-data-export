"""Loading and validating the YAML credentials file."""

import yaml


def _load_credentials(path: str) -> dict:
    """Return the YAML configuration as a dict, or an empty dict if the file is missing."""
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.full_load(f) or {}
    except FileNotFoundError:
        return {}


def _student_enrollments_only(config: dict) -> bool:
    """Return the student-only course setting, validating that it is a YAML boolean."""
    value = config.get("STUDENT_ENROLLMENTS_ONLY", True)
    if not isinstance(value, bool):
        raise ValueError("STUDENT_ENROLLMENTS_ONLY must be true or false")
    return value


def _normalize_api_url(url) -> tuple[str, list[str]]:
    """Return API_URL cleaned up, plus a note for each fix applied to it."""
    notes = []
    url = str(url).strip().rstrip("/")
    if "://" not in url:
        url = "https://" + url
        notes.append(f"API_URL has no https:// at the start; using {url}")
    if url.lower().endswith("/api/v1"):
        url = url[: -len("/api/v1")]
        notes.append(f"API_URL should not end in /api/v1; using {url}")
    return url, notes
