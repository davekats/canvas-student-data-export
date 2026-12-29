from types import SimpleNamespace

from canvas_export.paths import courseFolderNames


def course(id, code, term="Fall 2025"):
    return SimpleNamespace(id=id, course_code=code, term={"id": 1, "name": term})


def test_unique_courses_use_their_course_code():
    names = courseFolderNames([course(1, "CS 101"), course(2, "MATH 200")])

    assert names == {1: "CS 101", 2: "MATH 200"}


def test_same_code_in_one_term_adds_the_course_id_to_both():
    # Two sections of one course used to be exported into the same folder (#46).
    names = courseFolderNames([course(1, "CS 101"), course(2, "CS 101"), course(3, "MATH 200")])

    assert names == {1: "CS 101 (1)", 2: "CS 101 (2)", 3: "MATH 200"}


def test_same_code_in_different_terms_is_not_a_collision():
    names = courseFolderNames([course(1, "CS 101", "Fall 2025"), course(2, "CS 101", "Spring 2026")])

    assert names == {1: "CS 101", 2: "CS 101"}


def test_codes_that_differ_only_in_case_collide():
    # Windows and macOS treat these as the same folder.
    names = courseFolderNames([course(1, "CS 101"), course(2, "cs 101")])

    assert names == {1: "CS 101 (1)", 2: "cs 101 (2)"}


def test_codes_that_become_the_same_folder_name_collide():
    # ":" is replaced with "-" in folder names.
    names = courseFolderNames([course(1, "CS: 101"), course(2, "CS- 101")])

    assert names == {1: "CS- 101 (1)", 2: "CS- 101 (2)"}
