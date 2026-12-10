"""Leaving out files the user doesn't want: --max-file-size and --skip-extensions."""

import os

from canvas_export.state import run


def formatSize(size):
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}".replace(".0 ", " ")
        size /= 1024


def skipReason(name, size):
    """Return why a file is left out of the export, or None to download it.

    `size` is the size Canvas reports in bytes, or None if it doesn't say.
    """
    extension = os.path.splitext(str(name))[1].lstrip(".").lower()
    if extension and extension in run.skip_extensions:
        return f".{extension} files are skipped"
    if run.max_file_size and isinstance(size, int) and size > run.max_file_size:
        return f"{formatSize(size)} is over the {formatSize(run.max_file_size)} limit"
    return None


def skipFile(name, size, log):
    """Log and count the file if it is left out. Returns True when the caller shouldn't download it."""
    reason = skipReason(name, size)
    if reason:
        log(f"    Skipping {name}: {reason}")
        run.stats.files_skipped += 1
    return reason is not None
