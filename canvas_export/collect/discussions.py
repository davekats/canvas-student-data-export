"""Announcements and discussions."""

import asyncio

import dateutil.parser

from canvas_export.reporting import CanvasErrorHandler, _collectResults, _countError
from canvas_export.state import run
from canvas_export.views import discussionView, topicEntryView, topicReplyView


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

    # Keeps track of how many topic_entries there are.
    topic_entries_counter = 0

    # Topic entries
    if hasattr(discussion_topic, "discussion_subentry_count") and discussion_topic.discussion_subentry_count > 0:
        entries_path = f"courses/{course.id}/discussion_topics/{discussion_topic.id}/entries"
        try:
            discussion_topic_entries = await run.client.getAll(entries_path)
            topic_entries_counter = len(discussion_topic_entries)

            discussion_view.topic_entries = await asyncio.gather(
                *(getTopicEntryView(entries_path, topic_entry) for topic_entry in discussion_topic_entries)
            )
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion topic entry processing")
            CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
            _countError(error_type)

    # Amount of pages
    discussion_view.amount_pages = (
        int(topic_entries_counter / 50) + 1
    )  # Typically 50 topic entries are stored on a page before it creates another page.

    return discussion_view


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
