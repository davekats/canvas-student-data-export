"""Counters for the end-of-run summary."""


# Add counters for tracking successful extractions
class ExtractionStats:
    def __init__(self):
        self.assignments_found = 0
        self.submissions_found = 0
        self.announcements_found = 0
        self.discussions_found = 0
        self.pages_found = 0
        self.modules_found = 0
        self.module_items_found = 0
        self.files_downloaded = 0
        self.attachments_downloaded = 0
        self.linked_pages_found = 0
        self.linked_files_downloaded = 0
        self.user_files_downloaded = 0
        self.files_skipped = 0
        self.html_pages_downloaded = 0
        self.json_files_created = 0
        self.student_limitation_warnings = 0
        self.error_count = 0

    def summary(self, dl_location, singlefile_enabled=False):
        summary_text = f"""
Data Extraction Summary:
  • {self.assignments_found} assignments found
  • {self.submissions_found} submissions found (your own)
  • {self.announcements_found} announcements found
  • {self.discussions_found} discussions found
  • {self.pages_found} pages found ({self.linked_pages_found} of them only through links)
  • {self.modules_found} modules found
  • {self.module_items_found} module items found

Files Downloaded:
  • {self.files_downloaded} course files downloaded
  • {self.attachments_downloaded} assignment attachments downloaded
  • {self.linked_files_downloaded} files linked from course content downloaded"""

        if self.user_files_downloaded:
            summary_text += f"\n  • {self.user_files_downloaded} of your own files downloaded"
        if self.files_skipped:
            summary_text += f"\n  • {self.files_skipped} files left out by --max-file-size or --skip-extensions"

        if singlefile_enabled:
            summary_text += f"\n  • {self.html_pages_downloaded} HTML pages captured"

        summary_text += f"""

Data Exports Created:
  • {self.json_files_created} JSON data files created
  • Individual course data: {dl_location}/[Term]/[Course]/[Course].json
  • Combined data: {dl_location}/all_output.json

Student Account Limitations: {self.student_limitation_warnings} (expected)
Errors Encountered: {self.error_count}
"""
        return summary_text
