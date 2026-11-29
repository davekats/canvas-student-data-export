# Introduction

The Canvas Student Data Export Tool exports nearly all of a student's data from the Instructure Canvas Learning Management System (Canvas LMS).  
This is useful when you are graduating or leaving your college or university, and would like to have a backup of all the data you had in canvas.

The tool exports the following data:
- Course Assignments (including submissions and attachments)
- Course Announcements
- Course Discussions
- Course Pages
- Course Files
- Course Modules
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
- all_output.json

# Getting Started

## Dependencies
- Python 3.8 or newer
- Node.js 16 or newer (only needed for HTML snapshots)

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

To use the tool, you must create a `credentials.yaml` file in the project root. You can also specify a different path using the `-c` or `--config` command-line option.

Create the `credentials.yaml` file with the following content:

```yaml
# The URL of your Canvas instance (e.g., https://your-school.instructure.com)
API_URL: https://example.instructure.com
# Your Canvas API token
API_KEY: <Your Canvas API token>
# Your Canvas User ID
USER_ID: 123456
# Path to your browser cookies file (Netscape format).
# This is only required when using the --singlefile flag.
COOKIES_PATH: ./cookies.txt
# (Optional) Path to your Chrome/Chromium executable if SingleFile cannot find it.
# CHROME_PATH: C:\Program Files\Google\Chrome\Application\chrome.exe
# (Optional) Timeout in seconds for SingleFile to capture a page. Default: 60
# Increase this if you see "Capture timeout" errors during HTML snapshots.
# SINGLEFILE_TIMEOUT: 180
# (Optional) A list of course IDs to skip when exporting data.
# COURSES_TO_SKIP:
#   - 12345
#   - 67890
```

### Finding Your Credentials

-   **`API_URL`**: Your institution's Canvas URL.
-   **`API_KEY`**: In Canvas, go to `Account` > `Settings`, scroll down to `Approved Integrations`, and click `+ New Access Token`.
-   **`USER_ID`**: After logging into Canvas, visit `https://<your-canvas-url>/api/v1/users/self`. Your browser will show a JSON response; find the `id` field.
-   **`COOKIES_PATH`**: Required **only if** you use the `--singlefile` flag. Browser cookies are needed to download complete HTML pages as if you were logged in. The script will now detect if your cookies are expired or invalid and will stop downloading HTML pages to prevent errors. For best results, log into Canvas and then export your cookies right before running the script. Use a browser extension like "Get cookies.txt Clean" for Chrome to export them in Netscape format.
-   **`CHROME_PATH`** (Optional): The script attempts to auto-detect Chrome/Chromium on Windows, macOS, and Linux. If it fails, you can specify the path here.
-   **`SINGLEFILE_TIMEOUT`** (Optional): Maximum time in seconds to wait for SingleFile to capture a single HTML page. Default is `60` seconds. If you have a slow connection or a busy computer and see "Capture timeout" errors, increase this value.
-   **`COURSES_TO_SKIP`** (Optional): A list of course IDs to exclude from the export. To find a course ID, go to the course's homepage and look at the URL for the number that follows `/courses/`.

## Running the Exporter

Once your `credentials.yaml` is set up, run the script:

```bash
python export.py [options]
```

**Options:**

| Flag                    | Description                                   | Default            |
| ----------------------- | --------------------------------------------- | ------------------ |
| `-c`, `--config <path>` | Path to your YAML credentials file.           | `credentials.yaml` |
| `-o`, `--output <path>` | Directory to store exported data.             | `./output`         |
| `--singlefile`          | Enable HTML snapshot capture with SingleFile. | Disabled           |
| `--snapshots-only`      | Only capture HTML snapshots, in parallel. No files or JSON. | Disabled |
| `--workers <n>`         | Parallel captures with `--snapshots-only`.    | `6`                |
| `-v`, `--verbose`       | Enable verbose output for debugging.          | Disabled           |
| `--version`             | Show the version of the tool and exit.        | N/A                |

**Example:**

```bash
# Run with default settings (uses ./credentials.yaml, outputs to ./output)
python export.py

# Run with a custom output directory and enable HTML snapshots
python export.py -o /path/to/my-canvas-backup --singlefile
```

### Fast snapshot mode

```bash
python export.py --snapshots-only
```

Use this when you only need HTML snapshots. It captures several pages at once, in this order: home and grades pages, then your current submissions, then assignment pages, then older attempts, announcements and discussions, and module pages last. The order applies to pages already queued. Pages saved earlier are skipped, so you can run the same command again.

It **does not** download course files or attachments, or write JSON.

It makes up to 3 attempts per page, uses fewer workers after throttling or repeated failures, and lists failed pages in `snapshot_failures.txt`. Requests made through the Canvas API library are retried when throttled and pause when `X-Rate-Limit-Remaining` is low. Page captures run in a separate browser, so they cannot read Canvas quota headers.

To save CPU time, unused CSS is kept. This makes files much larger (about 10 MB for a typical page in one test). Speed depends on your computer, network, Canvas site and pages. This mode has had limited use: one account, on macOS.

#### Check your results

- **Bad pages can be counted as saved.** Only login pages matching the Canvas login form, and small "Rate Limit Exceeded" pages, are detected. "Not found", "access denied" and third-party sign-in pages can be saved as successes. Running again will not replace them; delete the file first.
- **A saved submission page may not contain your work.** Some show only "No Preview Available".
- **A saved page may be incomplete.** If SingleFile keeps running after its output has stopped changing for 10 seconds, the tool ends it and keeps the file without checking that it is complete.

#### If you are a TA or instructor

> **Warning:** without `--snapshots-only`, the exporter requests submissions for the whole class wherever your account allows it. This can save other students' work and personal information. Add those courses to `COURSES_TO_SKIP` unless you are permitted to export that data. `--snapshots-only` requests only your own submissions. Other pages, such as discussions, can still include other people's names and posts.

#### Running the tests

The tests run offline, without a Canvas account or browser:

```bash
python -m unittest discover -s tests
```

After the export is complete, the tool will display a detailed summary of all the data that was successfully extracted, including counts of assignments, files, and pages, as well as any warnings or errors encountered.

# Contribute

I would love to see this script's functionality expanded and improved! I welcome all pull requests 🙂  
Thank you!
