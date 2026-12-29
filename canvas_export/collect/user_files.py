"""The user's own files ("My Files" in Canvas), exported with --user-files.

They hold every file the user has submitted, including ones from courses that are no
longer visible, plus files added by Canvas tools.
"""

import asyncio
import os

from canvas_export.client import Forbidden, ResourceDoesNotExist, Unauthorized
from canvas_export.filters import skipFile
from canvas_export.paths import claimDownloadPath, makeValidFilename, makeValidFolderPath
from canvas_export.reporting import CanvasErrorHandler, _countError
from canvas_export.state import run

USER_FILES_FOLDER = "My Files"


async def downloadUserFiles():
    print("Downloading your own files (My Files)\n")
    try:
        folders, files = await asyncio.gather(
            run.client.getAll("users/self/folders"), run.client.getAll("users/self/files")
        )
    except (Unauthorized, Forbidden, ResourceDoesNotExist):
        print("  Note: Your school doesn't let you list your own files through the API.\n")
        run.stats.student_limitation_warnings += 1
        return
    except Exception as e:
        _logError(e, "listing your own files")
        return

    folder_paths = {folder.id: _relativeFolder(getattr(folder, "full_name", "")) for folder in folders}
    base = os.path.join(run.output_dir, USER_FILES_FOLDER)
    await asyncio.gather(*(_downloadUserFile(file, base, folder_paths) for file in files))
    print(f"  ✓ {run.stats.user_files_downloaded} of your own files saved to {base}\n")


def _relativeFolder(full_name):
    """Folder path under the root folder, which Canvas names "my files"."""
    parts = str(full_name).split("/", 1)
    return makeValidFolderPath(parts[1]) if len(parts) > 1 else ""


async def _downloadUserFile(file, base, folder_paths):
    name = makeValidFilename(str(getattr(file, "display_name", "") or file.id))
    if not getattr(file, "url", None):
        print(f"  Skipping locked file: {name}")
        return
    if skipFile(name, getattr(file, "size", None), print):
        return
    folder = os.path.join(base, folder_paths.get(getattr(file, "folder_id", None), ""))
    path = os.path.join(folder, name)
    if not claimDownloadPath(path):
        return
    try:
        os.makedirs(folder, exist_ok=True)
        await run.client.download(file.url, path)
    except Exception as e:
        _logError(e, f"download of your file {name}")
        return
    run.stats.user_files_downloaded += 1


def _logError(exception, what):
    error_type, message = CanvasErrorHandler.handle_canvas_exception(exception, what)
    CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose, exception=exception)
    _countError(error_type)
