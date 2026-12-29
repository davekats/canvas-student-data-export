"""Course files."""

import asyncio
import os

from canvas_export.filters import skipFile
from canvas_export.paths import claimDownloadPath, courseDir, makeValidFilename, makeValidFolderPath, markFileSaved
from canvas_export.reporting import CanvasErrorHandler, log
from canvas_export.state import run


async def downloadCourseFiles(course, course_view):
    if run.skip_files:
        return

    # file full_name starts with "course files"
    dl_dir = courseDir(course_view)

    # Create directory if not present
    if not os.path.exists(dl_dir):
        os.makedirs(dl_dir)

    try:
        files_list = await run.client.getAll(f"courses/{course.id}/files")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "course file download")
        if error_type == "student_limitation":
            run.stats.student_limitation_warnings += 1
        else:
            run.stats.error_count += 1
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        return

    # Many files share a folder; look each folder up once.
    folders = {}

    def getFolder(folder_id):
        if folder_id not in folders:
            folders[folder_id] = asyncio.ensure_future(run.client.get(f"courses/{course.id}/folders/{folder_id}"))
        return folders[folder_id]

    await asyncio.gather(*(downloadCourseFile(course, file, dl_dir, getFolder) for file in files_list))


async def downloadCourseFile(course, file, dl_dir, getFolder):
    if skipFile(file.display_name, getattr(file, "size", None), log):
        markFileSaved(course.id, file.id)  # so a link to it isn't downloaded either
        return
    try:
        file_folder = await getFolder(file.folder_id)

        folder_dl_dir = os.path.join(dl_dir, makeValidFolderPath(file_folder.full_name))

        if not os.path.exists(folder_dl_dir):
            os.makedirs(folder_dl_dir)

        dl_path = os.path.join(folder_dl_dir, makeValidFilename(str(file.display_name)))

        log(f"    Downloading: {file.display_name}...")
        if claimDownloadPath(dl_path):
            await run.client.download(file.url, dl_path)
            run.stats.files_downloaded += 1
            log(f"      ✓ Saved: {file.display_name}")
        else:
            log(f"      ✓ Already exists: {file.display_name}")
        markFileSaved(course.id, file.id)
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, f"file download for {file.display_name}")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
