"""Settings and counters shared by one export run."""

from dataclasses import dataclass, field

from canvas_export.stats import ExtractionStats


@dataclass
class RunState:
    api_url: str = ""
    api_key: str = ""
    cookies_path: str = ""
    # Canvas user ID of the authenticated user (set after the credentials check)
    user_id: int = 0
    courses_to_skip: list = field(default_factory=list)
    # Directory in which to download course information to (created if not present)
    output_dir: str = "./output"
    verbose: bool = False
    concurrency: int = 8
    # CanvasClient shared by all export functions (set by exportAllCourses())
    client: object = None
    stats: ExtractionStats = field(default_factory=ExtractionStats)
    # Course ID -> folder name inside its term folder (see paths.courseFolderNames)
    course_folders: dict = field(default_factory=dict)
    # Destination paths claimed by a download in this run (see claimDownloadPath)
    claimed_paths: set = field(default_factory=set)
    # The "own submission only" note is printed once per run
    own_submission_note_shown: bool = False
    # Stop HTML downloads if the cookies turn out to be invalid
    stop_html_downloads: bool = False


run = RunState()


def reset(**settings):
    """Start a new run: clear counters and apply the given settings, keeping the same `run` object."""
    run.__init__(**settings)
