"""Generate HTML documentation for the photocopy package with pydoc.

Writes one page per module to the docs folder, plus index.html, which is the
package page. Run from the project folder:

    python scripts/build_docs.py
"""

import pkgutil
import pydoc
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "src"))

import photocopy  # noqa: E402

DOCS = PROJECT / "docs"


def write_page(name: str) -> Path:
    """Write the pydoc HTML page of the module ``name`` to the docs folder; return its path."""
    resolved = pydoc.resolve(name)
    if resolved is None:
        raise ImportError(name)
    module, name = resolved
    page = pydoc.html.page(pydoc.describe(module), pydoc.html.document(module, name))
    path = DOCS / f"{name}.html"
    path.write_text(page, encoding="utf-8")
    return path


def main() -> None:
    """Write the package page and the page of every module in it."""
    DOCS.mkdir(exist_ok=True)
    names = [photocopy.__name__] + [
        module.name for module in pkgutil.walk_packages(photocopy.__path__, "photocopy.")
    ]
    for name in names:
        print(f"Wrote '{write_page(name)}'")
    index = DOCS / "index.html"
    index.write_text((DOCS / "photocopy.html").read_text(encoding="utf-8"), encoding="utf-8")
    print(f"Wrote '{index}'")


if __name__ == "__main__":
    main()
