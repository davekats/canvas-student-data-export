# Introduction

The Canvas Student Data Export Tool exports nearly all of a student's data from the Instructure Canvas Learning Management System (Canvas LMS).  
This is useful when you are graduating or leaving your college or university, and would like to have a backup of all the data you had in canvas.

The tool exports the following data:
- Course Assignments (including submissions and attachments)
- Course Announcements
- Course Discussions (the whole thread, however deeply replies are nested)
- Course Pages, including pages that are only linked from other content
- Course Files, including files that are only linked from other content
- Course Modules
- (Optional) Your own files ("My Files" in Canvas), with `--user-files`
- (Optional) HTML snapshots of:
    - Course Home Page
    - Grades Page
    - Assignments
    - Announcements
    - Discussions
    - Modules

Data is saved in JSON (and optionally HTML) format and organized into folders by academic term and course.

Example output structure:
- Fall 2023
  - CS 101
    - announcements/
      - First Announcement/
        - announcement_1.html
      - announcement_list.html
    - assignments/
      - Sample Assignment/
        - assignment.html
        - submission.html
      - assignment_list.html
    - course files/
      - file_1.docx
      - file_2.png
    - linked files/
      - file_3.pdf
    - discussions/
      - Sample Discussion
        - discussion_1.html
      - discussion_list.html
    - modules/
      - Sample Module
        - Sample Assignment.html
        - Sample Discussion.html
        - Sample Page.html
        - Sample Quiz.html
      - modules_list.html
    - grades.html
    - homepage.html
    - CS 101.json
  - ENGL 101
    - ...
- Spring 2024
  - ...
- My Files/ (with `--user-files`)
  - ...
- all_output.json

If two courses in the same term have the same course code, both folders get the course ID added, for example `CS 101 (12345)` and `CS 101 (12346)`.

Many courses hide their Pages or Files lists from students, and some pages are only linked from other pages. The tool follows links in assignments, pages, announcements and discussions (and in the pages it finds that way) to Canvas pages and files in the same course. Linked pages are added to the course's JSON with the other pages. Linked files that aren't already in `course files` or `modules` are saved in `linked files`. Use `--skip-linked` to turn this off.

## Upgrading from 1.x

- **Install the dependencies again.** 2.0 uses different packages and needs Python 3.11 or newer. After you update, run `pip install -r requirements.txt`. If you use `--singlefile`, you also need Node.js 24 or newer; run `npm install` again too.
- **Export into a new folder.** Recent 1.x versions lost the term name, so they put every course directly in the output folder. 2.0 puts each course in its term's folder again, so exporting on top of a 1.x export leaves you with two copies of each course. Use a new `--output` folder, or delete the old export first.
- **`STUDENT_ENROLLMENTS_ONLY` now defaults to `true`.** Courses where you are only a teacher, TA, observer, or designer are skipped. Set it to `false` to export them too.
- **The JSON has a few additions.** Discussion replies have their own `topic_replies` list for deeper replies, pages have their `url` name, and Page items in modules have a `page_url`.
- **Browser cookies can now be used instead of an API key**, for schools that don't let students create one. See `COOKIES_PATH` below.

### Going back to 1.x

The last 1.x version is tagged `v1.1.0`. To use it, clone it into a separate folder:

```bash
git clone -b v1.1.0 https://github.com/davekats/canvas-student-data-export.git canvas-student-data-export-1.x
```

It has its own README with setup steps. It won't get any more updates, so if 2.0 doesn't work for you, please open an issue too.

# Getting Started

## Dependencies
- Python 3.11 or newer
- Node.js 24 or newer (only needed for HTML snapshots)

1.  **Install Python dependencies:**
    ```bash
    pip install -r requirements.txt
    ```

2.  **(Optional) Install SingleFile for HTML snapshots:**
    This step requires Node.js.
    ```bash
    npm install
    ```

## Configuration

Copy the example credentials file and fill it in:

```bash
cp credentials.yml.example credentials.yml
```

The tool reads `credentials.yml` from the project root by default (an existing `credentials.yaml` is still read if there is no `credentials.yml`). You can also specify a different path using the `-c` or `--config` command-line option.

You need `API_URL` and at least one way to authenticate: an `API_KEY`, or your browser cookies via `COOKIES_PATH`. If both are set, `API_KEY` is used for API requests and the cookies only for HTML snapshots.

### Finding Your Credentials

-   **`API_URL`**: Your school's Canvas address, for example `https://yourschool.instructure.com`. Use the address you see in your browser when you are logged in to Canvas, without `/api/v1` at the end. If your school's address redirects somewhere else, the script tells you which address to use instead.
-   **`API_KEY`**: In Canvas, go to `Account` > `Settings`, scroll down to `Approved Integrations`, and click `+ New Access Token`. Some schools disable this for students; use `COOKIES_PATH` instead.
-   **`COOKIES_PATH`**: Your Canvas browser session cookies in Netscape format. Used to authenticate API requests and file downloads when no `API_KEY` is set, and always required for the `--singlefile` flag. Log into Canvas, then export your cookies with a browser extension like "Get cookies.txt LOCALLY" for Chrome or "cookies.txt" for Firefox right before running the script. Session cookies expire; if the script reports that Canvas rejected the credentials, re-export them.
-   **`USER_ID`** (Optional): After logging into Canvas, visit `https://<your-canvas-url>/api/v1/users/self`. Your browser will show a JSON response; find the `id` field. If set, the script warns when your credentials authenticate a different user.
-   **`CHROME_PATH`** (Optional): The script attempts to auto-detect Chrome/Chromium on Windows, macOS, and Linux. If it fails, you can specify the path here.
-   **`SINGLEFILE_TIMEOUT`** (Optional): Maximum time in seconds to wait for SingleFile to capture a single HTML page. Default is `60` seconds. If you have a slow connection or a busy computer and see "Capture timeout" errors, increase this value.
-   **`COURSES_TO_SKIP`** (Optional): A list of course IDs to exclude from the export. To find a course ID, go to the course's homepage and look at the URL for the number that follows `/courses/`.
-   **`MAX_FILE_SIZE`** (Optional): Files larger than this aren't downloaded, for example `100MB` or `1.5GB` (units are KB, MB, GB or TB). Each skipped file is named in the output, and the summary at the end counts them. The `--max-file-size` flag overrides it.
-   **`SKIP_EXTENSIONS`** (Optional): A list of file extensions not to download, for example `[mp4, mov]`. The `--skip-extensions` flag overrides it.
-   **`STUDENT_ENROLLMENTS_ONLY`** (Optional): Defaults to `true`, which exports only courses where Canvas lists you as a student and skips courses where you are only a teacher, TA, observer, or designer. Set it to the YAML boolean `false` to export those courses too. Be careful: for teacher or TA courses, the exporter may archive submission records for all students Canvas permits you to view, including grades, scores, and submitted attachments.

## Running the Exporter

Once your `credentials.yml` is set up, run the script:

```bash
python export.py [options]
```

You can also run it as `python -m canvas_export [options]`, or as `canvas-export [options]` from the environment where you ran `pip install`.

**Options:**

| Flag                    | Description                                   | Default            |
| ----------------------- | --------------------------------------------- | ------------------ |
| `-c`, `--config <path>` | Path to your YAML credentials file.           | `credentials.yml`  |
| `-o`, `--output <path>` | Directory to store exported data.             | `./output`         |
| `-j`, `--concurrency <n>` | Maximum number of concurrent Canvas requests. | `8`              |
| `--singlefile`          | Enable HTML snapshot capture with SingleFile. | Disabled           |
| `--user-files`          | Also download your own files from Canvas ("My Files"), including files from courses you can no longer see. | Disabled |
| `--skip-submissions`    | Don't export assignment submissions or their attachments. | Disabled |
| `--skip-files`          | Don't download any files: course files, module files, linked files and submission attachments. The JSON data is still exported. | Disabled |
| `--max-file-size <size>` | Don't download files larger than this, for example `100MB` or `1.5GB`. Useful for leaving out lecture recordings. Can also be set with `MAX_FILE_SIZE`. | No limit |
| `--skip-extensions <list>` | Don't download files with these extensions, for example `mp4,mov`. Can also be set with `SKIP_EXTENSIONS`. | None |
| `--skip-linked`         | Don't follow links in course content to pages and files that Canvas doesn't list. | Disabled |
| `-y`, `--yes`           | Don't pause before HTML snapshots to let you refresh your cookies. The pause is also skipped when the script isn't run from a terminal. | Disabled |
| `--diagnose`            | Check your setup without exporting anything, and print a report to paste into an issue. | Disabled |
| `-v`, `--verbose`       | Enable verbose output for debugging.          | Disabled           |
| `--version`             | Show the version of the tool and exit.        | N/A                |

**Example:**

```bash
# Run with default settings (uses ./credentials.yml, outputs to ./output)
python export.py

# Run with a custom output directory and enable HTML snapshots
python export.py -o /path/to/my-canvas-backup --singlefile
```

Courses are exported at the same time, and each course's details are printed when that course finishes. After the export is complete, the tool will display a detailed summary of all the data that was successfully extracted, including counts of assignments, files, and pages, as well as any warnings or errors encountered.

## Troubleshooting

If the export stops with an error you can't fix, run:

```bash
python export.py --diagnose
```

It checks your `API_URL`, your login, your course list, and the first course's data without saving anything, and prints a short report. The report leaves out your name, your course names and content, and your credentials. Please include it when you open an issue.

# Contribute

I would love to see this script's functionality expanded and improved! I welcome all pull requests 🙂  
Thank you!

## Development

Install the development dependencies, then run the linter, format check, and tests. Run `ruff format .` to format your changes.

```bash
pip install -r requirements-dev.txt
ruff check .
ruff format --check .
pytest
```

The SingleFile tests run a real capture of a local test page. They are skipped unless Node.js, `npm install`, and Chrome or Chromium are available.
