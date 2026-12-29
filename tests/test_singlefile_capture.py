import os
import shutil
from pathlib import Path

import pytest

from canvas_export import singlefile

pytestmark = pytest.mark.singlefile


def _missing_requirements():
    missing = []
    if not shutil.which("node"):
        missing.append("node")
    if not Path(singlefile.SINGLEFILE_NODE_ENTRY).exists():
        missing.append("single-file-cli (run npm install)")
    if not singlefile.CHROME_PATH:
        missing.append("Chrome/Chromium")
    return missing


@pytest.fixture(autouse=True)
def singlefile_ready():
    missing = _missing_requirements()
    if missing:
        message = "SingleFile capture needs: " + ", ".join(missing)
        if os.environ.get("REQUIRE_SINGLEFILE"):
            pytest.fail(message)
        pytest.skip(message)


def _write_page(path, title, body):
    path.write_text(
        f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>", encoding="utf-8"
    )
    return path


def test_captures_a_page_to_the_requested_file(tmp_path):
    source = _write_page(tmp_path / "source.html", "Sample Assignment", "<p>capture-marker-1234</p>")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    singlefile.download_page(source.as_uri(), "", str(out_dir), "assignment.html")

    saved = out_dir / "assignment.html"
    assert saved.exists()
    content = saved.read_text(encoding="utf-8")
    assert "capture-marker-1234" in content
    assert "SingleFile" in content


def test_overwrites_an_existing_file(tmp_path):
    source = _write_page(tmp_path / "source.html", "Page", "<p>new-content</p>")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "page.html").write_text("old-content", encoding="utf-8")

    singlefile.download_page(source.as_uri(), "", str(out_dir), "page.html")

    assert "new-content" in (out_dir / "page.html").read_text(encoding="utf-8")
    assert sorted(p.name for p in out_dir.iterdir()) == ["page.html"]


def test_login_page_is_rejected_and_removed(tmp_path):
    source = _write_page(tmp_path / "login.html", "Log in to Canvas", '<form id="new_login_data"></form>')
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    with pytest.raises(Exception, match="Authentication failed"):
        singlefile.download_page(source.as_uri(), "", str(out_dir), "page.html")

    assert not (out_dir / "page.html").exists()
