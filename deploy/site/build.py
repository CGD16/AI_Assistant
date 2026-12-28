"""Builds the published page from the page of the local service: python deploy/site/build.py DIR"""

import re
import shutil
import sys
from pathlib import Path

WEB = Path(__file__).parents[2] / "src" / "cgd" / "web"
# Even if something hostile got into the page, it could only reach this computer.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src http://127.0.0.1:* ws://127.0.0.1:*; base-uri 'none'; form-action 'none'"
)
HEAD = f"""<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="referrer" content="no-referrer">
<meta name="cgd-online" content="">"""


def build(target: Path) -> None:
    shutil.copytree(WEB, target, dirs_exist_ok=True)
    page = (WEB / "index.html").read_text("utf-8")
    page, heads = re.subn('<meta charset="utf-8">', HEAD, page)
    page, files = re.subn('"/static/', '"./', page)
    if heads != 1 or not files:
        raise SystemExit("index.html has changed, please adjust this script.")
    (target / "index.html").write_text(page, "utf-8")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
