"""171M: one version number for the whole app, read from mission-control/VERSION."""
from app.core.config import BASE_DIR

PRODUCT = "Mac Local AI OS"
VERSION_FILE = BASE_DIR / "VERSION"


def current():
    try:
        v = VERSION_FILE.read_text().strip()
        return v or "0.0.0"
    except OSError:
        return "0.0.0"
