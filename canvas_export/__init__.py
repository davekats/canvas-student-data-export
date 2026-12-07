"""Export nearly all of a student's Canvas LMS data."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("canvas-student-data-export")
except PackageNotFoundError:  # running from a source checkout without installing
    __version__ = "2.0.0.dev0"
