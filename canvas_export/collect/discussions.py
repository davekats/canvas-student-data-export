"""Announcements and discussions."""

import asyncio

import dateutil.parser

from canvas_export.client import Forbidden
from canvas_export.reporting import CanvasErrorHandler, _collectResults, _countError, log
from canvas_export.state import run
from canvas_export.views import DATE_TEMPLATE, discussionView, topicEntryView, topicReplyView


async def findCourseAnnouncements(course):
    try:
        announcements = await run.client.getAll(f"courses/{course.id}/discussion_topics", only_announcements="true")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "announcement processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
        return []

    results = await asyncio.gather(
        *(getDiscussionView(course, announcement) for announcement in announcements),
        return_exceptions=True,
    )
    announcement_views = _collectResults(results, "announcement processing")
    run.stats.announcements_found += len(announcement_views)
    return announcement_views


async def getDiscussionView(course, discussion_topic):
    # Create discussion view
    discussion_view = discussionView()

    # ID
    discussion_view.id = discussion_topic.id if hasattr(discussion_topic, "id") else 0

    # Title
    discussion_view.title = str(discussion_topic.title) if hasattr(discussion_topic, "title") else ""
    # Author
    discussion_view.author = str(discussion_topic.user_name) if hasattr(discussion_topic, "user_name") else ""
    # Posted date
    try:
        discussion_view.posted_date = (
            dateutil.parser.parse(discussion_topic.created_at).strftime("%B %d, %Y %I:%M %p")
            if hasattr(discussion_topic, "created_at") and discussion_topic.created_at
            else ""
        )
    except (ValueError, TypeError):
        discussion_view.posted_date = ""
    # Body
    discussion_view.body = str(discussion_topic.message) if hasattr(discussion_topic, "message") else ""

    # URL
    discussion_view.url = str(discussion_topic.html_url) if hasattr(discussion_topic, "html_url") else ""

    # Topic entries
    if getattr(discussion_topic, "discussion_subentry_count", 0):
        try:
            discussion_view.topic_entries = await getThreadFromView(course, discussion_topic)
        except Forbidden as e:
            if "require_initial_post" not in str(e):
                discussion_view.topic_entries = await getThreadFromEntries(course, discussion_topic)
            else:
                log(f"    Note: Replies to '{discussion_view.title}' are only visible after you post in it.")
                run.stats.student_limitation_warnings += 1
        except Exception as e:
            if run.verbose:
                log(f"    Full thread unavailable for '{discussion_view.title}' ({e}); getting two levels of replies")
            discussion_view.topic_entries = await getThreadFromEntries(course, discussion_topic)

    # Amount of pages
    discussion_view.amount_pages = (
        int(len(discussion_view.topic_entries) / 50) + 1
    )  # Typically 50 topic entries are stored on a page before it creates another page.

    return discussion_view


def _formatDate(value):
    try:
        return dateutil.parser.parse(value).strftime(DATE_TEMPLATE) if value else ""
    except (ValueError, TypeError, OverflowError):
        return ""


async def getThreadFromView(course, discussion_topic):
    """Return the whole reply tree, however deep, from the topic's /view endpoint."""
    view = await run.client.get(f"courses/{course.id}/discussion_topics/{discussion_topic.id}/view")
    # Entries carry only a user ID; the names are in the participants list.
    names = {p.get("id"): p.get("display_name") or "" for p in getattr(view, "participants", None) or []}
    entries = list(getattr(view, "view", None) or [])
    _mergeNewEntries(entries, getattr(view, "new_entries", None) or [])
    return [_threadEntryView(entry, names, topicEntryView) for entry in entries]


def _mergeNewEntries(entries, new_entries):
    """Insert entries posted after Canvas cached the view into the tree, under their parents."""
    by_id = {}

    def index(items):
        for item in items:
            by_id[item.get("id")] = item
            index(item.get("replies") or [])

    index(entries)
    # Lower IDs are older, so a parent is always placed before its replies.
    for entry in sorted(new_entries, key=lambda e: e.get("id") or 0):
        if entry.get("id") in by_id:
            continue
        parent = by_id.get(entry.get("parent_id"))
        if parent is None:
            entries.append(entry)
        else:
            parent["replies"] = (parent.get("replies") or []) + [entry]
        by_id[entry.get("id")] = entry


def _threadEntryView(entry, names, view_class):
    entry_view = view_class()
    entry_view.id = entry.get("id", 0)
    entry_view.author = names.get(entry.get("user_id")) or entry.get("user_name") or ""
    entry_view.posted_date = _formatDate(entry.get("created_at"))
    # Deleted entries have no message but keep their place so their replies stay in the thread.
    entry_view.body = entry.get("message") or ""
    entry_view.topic_replies = [_threadEntryView(reply, names, topicReplyView) for reply in entry.get("replies") or []]
    return entry_view


async def getThreadFromEntries(course, discussion_topic):
    """Return top-level entries and their direct replies. Used when /view isn't available."""
    entries_path = f"courses/{course.id}/discussion_topics/{discussion_topic.id}/entries"
    try:
        discussion_topic_entries = await run.client.getAll(entries_path)
        return list(
            await asyncio.gather(
                *(getTopicEntryView(entries_path, topic_entry) for topic_entry in discussion_topic_entries)
            )
        )
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion topic entry processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        _countError(error_type)
        return []


async def getTopicEntryView(entries_path, topic_entry):
    # Create new discussion view for the topic_entry
    topic_entry_view = topicEntryView()

    # ID
    topic_entry_view.id = topic_entry.id if hasattr(topic_entry, "id") else 0
    # Author
    topic_entry_view.author = str(topic_entry.user_name) if hasattr(topic_entry, "user_name") else ""
    # Posted date
    try:
        topic_entry_view.posted_date = (
            dateutil.parser.parse(topic_entry.created_at).strftime("%B %d, %Y %I:%M %p")
            if hasattr(topic_entry, "created_at") and topic_entry.created_at
            else ""
        )
    except (ValueError, TypeError):
        topic_entry_view.posted_date = ""
    # Body
    topic_entry_view.body = str(topic_entry.message) if hasattr(topic_entry, "message") else ""

    try:
        # Get this topic's replies
        topic_entry_replies = await run.client.getAll(f"{entries_path}/{topic_entry.id}/replies")

        for topic_reply in topic_entry_replies:
            # Create new topic reply view
            topic_reply_view = topicReplyView()

            # ID
            topic_reply_view.id = topic_reply.id if hasattr(topic_reply, "id") else 0

            # Author
            topic_reply_view.author = str(topic_reply.user_name) if hasattr(topic_reply, "user_name") else ""
            # Posted Date
            try:
                topic_reply_view.posted_date = (
                    dateutil.parser.parse(topic_reply.created_at).strftime("%B %d, %Y %I:%M %p")
                    if hasattr(topic_reply, "created_at") and topic_reply.created_at
                    else ""
                )
            except (ValueError, TypeError):
                topic_reply_view.posted_date = ""
            # Body
            topic_reply_view.body = str(topic_reply.message) if hasattr(topic_reply, "message") else ""

            topic_entry_view.topic_replies.append(topic_reply_view)
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion topic reply processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        _countError(error_type)

    return topic_entry_view


async def findCourseDiscussions(course):
    try:
        discussion_topics = await run.client.getAll(f"courses/{course.id}/discussion_topics")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
        return []

    results = await asyncio.gather(
        *(getDiscussionView(course, discussion_topic) for discussion_topic in discussion_topics),
        return_exceptions=True,
    )
    discussion_views = _collectResults(results, "discussion processing")
    run.stats.discussions_found += len(discussion_views)
    return discussion_views
