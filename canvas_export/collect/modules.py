"""Course modules and the files they link to."""

import asyncio
import os

from canvas_export.filters import skipFile
from canvas_export.paths import (
    MAX_FOLDER_NAME_SIZE,
    claimDownloadPath,
    courseDir,
    makeValidFilename,
    markFileSaved,
    shortenFileName,
)
from canvas_export.reporting import CanvasErrorHandler, _collectResults, _countError, log
from canvas_export.state import run
from canvas_export.views import moduleItemView, moduleView


async def findCourseModules(course, course_view):
    modules_dir = os.path.join(courseDir(course_view), "modules")

    # Create modules directory if not present
    if not os.path.exists(modules_dir):
        os.makedirs(modules_dir)

    try:
        modules_list = await run.client.getAll(f"courses/{course.id}/modules")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "module processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
        return []

    if not modules_list:
        log("    No modules found in this course")
    else:
        log(f"    Found {len(modules_list)} modules")

    results = await asyncio.gather(
        *(getModuleView(course, module, modules_dir) for module in modules_list),
        return_exceptions=True,
    )
    return _collectResults(results, "module processing")


async def getModuleView(course, module, modules_dir):
    module_view = moduleView()

    # ID
    module_view.id = module.id if hasattr(module, "id") else 0

    # Name
    module_view.name = str(module.name) if hasattr(module, "name") else ""
    log(f"      Processing module: {module_view.name}")

    try:
        # Get module items
        module_items_list = await run.client.getAll(f"courses/{course.id}/modules/{module.id}/items")

        if module_items_list:
            log(f"        Found {len(module_items_list)} items")

        module_view.items = await asyncio.gather(
            *(getModuleItemView(course, module, module_item, modules_dir) for module_item in module_items_list)
        )
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "module item processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1

    run.stats.modules_found += 1
    return module_view


async def getModuleItemView(course, module, module_item, modules_dir):
    module_item_view = moduleItemView()

    # ID
    module_item_view.id = module_item.id if hasattr(module_item, "id") else 0

    # Title
    module_item_view.title = str(module_item.title) if hasattr(module_item, "title") else ""
    # Type
    module_item_view.content_type = str(module_item.type) if hasattr(module_item, "type") else ""

    # URL
    module_item_view.url = str(module_item.html_url) if hasattr(module_item, "html_url") else ""
    # External URL
    module_item_view.external_url = str(module_item.external_url) if hasattr(module_item, "external_url") else ""

    if module_item_view.content_type == "Page" and getattr(module_item, "page_url", None):
        module_item_view.page_url = str(module_item.page_url)

    if module_item_view.content_type == "File" and not run.skip_files:
        # If problems arise due to long pathnames, changing module.name to module.id might help
        # A change would also have to be made in downloadCourseModulePages(api_url, course_view, cookies_path)
        module_name = makeValidFilename(str(module.name))
        module_name = shortenFileName(module_name, len(module_name) - MAX_FOLDER_NAME_SIZE)
        module_dir = os.path.join(modules_dir, module_name, "files")

        try:
            # Create directory for current module if not present
            if not os.path.exists(module_dir):
                os.makedirs(module_dir)

            # Get the file object
            module_file = await run.client.get(f"courses/{course.id}/files/{module_item.content_id}")

            # Create path for module file download
            module_file_path = os.path.join(module_dir, makeValidFilename(str(module_file.display_name)))

            # Download file if it doesn't already exist
            if skipFile(module_file.display_name, getattr(module_file, "size", None), log):
                pass
            elif claimDownloadPath(module_file_path):
                await run.client.download(module_file.url, module_file_path)
                run.stats.files_downloaded += 1
                log(f"        Downloaded: {module_file.display_name}")
            else:
                log(f"        File already exists: {module_file.display_name}")
            markFileSaved(course.id, module_file.id)
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "module file download")
            _countError(error_type)
            CanvasErrorHandler.log_error(error_type, message)

    run.stats.module_items_found += 1
    return module_item_view
