"""Loading and validating the YAML credentials file."""

import re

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


SIZE_UNITS = {"": 1, "B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def _parse_size(value) -> int:
    """Turn a size like 100MB, 1.5 GB, 500k or 2048 into bytes. Units are powers of 1024."""
    if isinstance(value, bool):
        raise ValueError(f"not a file size: {value!r}")
    if isinstance(value, int | float):
        number, unit = value, ""
    else:
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgt]?)(?:i?b)?\s*", str(value), re.IGNORECASE)
        if not match:
            raise ValueError(f"not a file size: {value!r} (use something like 100MB or 1.5GB)")
        number, unit = float(match[1]), match[2].upper()
    size = int(float(number) * SIZE_UNITS[unit])
    if size <= 0:
        raise ValueError(f"the file size must be more than 0: {value!r}")
    return size


def _parse_extensions(value) -> frozenset:
    """Turn "mp4, .MOV" or a YAML list into {"mp4", "mov"}."""
    if value is None:
        return frozenset()
    items = value if isinstance(value, list) else str(value).split(",")
    return frozenset(str(item).strip().lstrip(".").lower() for item in items if str(item).strip().lstrip("."))
