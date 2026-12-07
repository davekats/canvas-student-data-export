"""Console logging, error classification and result collection."""

import contextvars
import traceback

from canvas_export.client import CanvasException, Forbidden, InvalidAccessToken, ResourceDoesNotExist, Unauthorized
from canvas_export.state import run

# Courses are exported concurrently. Each course task collects its console output
# here and prints it as one block when the course finishes; outside a course task
# log() prints immediately.
_course_log = contextvars.ContextVar("course_log", default=None)


def log(message=""):
    buffer = _course_log.get()
    if buffer is None:
        print(message)
    else:
        buffer.append(message)


# Canvas API Error Handling Utility
class CanvasErrorHandler:
    @staticmethod
    def handle_canvas_exception(e, operation_description="operation"):
        """
        Handle Canvas API exceptions with appropriate messaging and classification.
        Returns (error_type, message)
        """
        if isinstance(e, InvalidAccessToken):
            return (
                "authentication",
                "Canvas rejected the credentials. Check API_KEY in your credentials file, or if you use COOKIES_PATH, log into Canvas and re-export your cookies.",
            )

        elif isinstance(e, Unauthorized):
            # Check if this is a known student limitation
            if "submission" in operation_description.lower():
                return (
                    "student_limitation",
                    f"Not authorized to download every student's assignment submission. This is normal for student accounts.",
                )
            elif "file" in operation_description.lower():
                return (
                    "student_limitation",
                    f"Not authorized to download some course files. This is normal for student accounts.",
                )
            else:
                return (
                    "authorization",
                    f"Not authorized to perform {operation_description}. Check your Canvas permissions.",
                )

        elif isinstance(e, Forbidden):
            return (
                "student_limitation",
                f"Access forbidden for {operation_description}. This may be normal for student accounts.",
            )

        elif isinstance(e, ResourceDoesNotExist):
            return "not_found", f"Resource not found for {operation_description}. It may have been deleted or moved."

        elif isinstance(e, CanvasException):
            return "canvas_error", f"Canvas API error during {operation_description}: {str(e)}"

        else:
            return "unknown_error", f"Unexpected error during {operation_description}: {str(e)}"

    @staticmethod
    def log_error(error_type, message, show_details=True, verbose=False, exception=None):
        """Log error messages with appropriate formatting. Pass `exception` when not called from its except block."""
        if error_type == "student_limitation":
            if show_details:
                log(f"    Note: {message}")
        elif error_type == "not_found":
            log(f"    Skipping: {message}")
        elif error_type in ["authentication", "authorization", "canvas_error", "unknown_error"]:
            log(f"    ERROR: {message}")
            if verbose:
                if exception is not None:
                    log(
                        "".join(
                            traceback.format_exception(type(exception), exception, exception.__traceback__)
                        ).rstrip()
                    )
                else:
                    log(traceback.format_exc().rstrip())
        else:
            log(f"    {message}")

    @staticmethod
    def is_fatal_error(error_type):
        """Check if an error type should stop execution"""
        return error_type in ["authentication", "canvas_error", "authorization"]


def _countError(error_type):
    if error_type == "student_limitation":
        run.stats.student_limitation_warnings += 1
    elif error_type != "not_found":
        run.stats.error_count += 1


def _collectResults(results, operation_description):
    """Return the successful results of asyncio.gather(..., return_exceptions=True); log and count the failures."""
    values = []
    for result in results:
        if isinstance(result, Exception):
            error_type, message = CanvasErrorHandler.handle_canvas_exception(result, operation_description)
            CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose, exception=result)
            _countError(error_type)
        elif isinstance(result, BaseException):
            raise result
        else:
            values.append(result)
    return values
