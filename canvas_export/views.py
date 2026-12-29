"""Plain objects that hold exported data; they are written out as JSON."""

DATE_TEMPLATE = "%B %d, %Y %I:%M %p"


class moduleItemView:
    id = 0

    title = ""
    content_type = ""

    url = ""
    external_url = ""
    # For Page items: the page's URL name, as used by /courses/:id/pages/:url
    page_url = ""


class moduleView:
    id = 0

    name = ""
    items = []

    def __init__(self):
        self.items = []


class pageView:
    id = 0
    # The page's URL name, as used by /courses/:id/pages/:url
    url = ""

    title = ""
    body = ""
    created_date = ""
    last_updated_date = ""


class topicReplyView:
    id = 0

    author = ""
    posted_date = ""
    body = ""
    # Replies to this reply, for threads nested more than two levels deep
    topic_replies = []

    def __init__(self):
        self.topic_replies = []


class topicEntryView:
    id = 0

    author = ""
    posted_date = ""
    body = ""
    topic_replies = []

    def __init__(self):
        self.topic_replies = []


class discussionView:
    id = 0

    title = ""
    author = ""
    posted_date = ""
    body = ""
    topic_entries = []

    url = ""
    amount_pages = 0

    def __init__(self):
        self.topic_entries = []


class submissionView:
    id = 0

    attachments = []
    grade = ""
    raw_score = ""
    submission_comments = ""
    total_possible_points = ""
    attempt = 0
    user_id = "no-id"

    preview_url = ""
    ext_url = ""

    def __init__(self):
        self.attachments = []


class attachmentView:
    id = 0

    filename = ""
    url = ""
    # In bytes, as Canvas reports it
    size = 0


class assignmentView:
    id = 0

    title = ""
    description = ""
    assigned_date = ""
    due_date = ""
    submissions = []

    html_url = ""
    ext_url = ""
    updated_url = ""

    def __init__(self):
        self.submissions = []


class courseView:
    course_id = 0

    term = ""
    course_code = ""
    name = ""
    assignments = []
    announcements = []
    discussions = []
    modules = []

    def __init__(self):
        self.assignments = []
        self.announcements = []
        self.discussions = []
        self.modules = []
