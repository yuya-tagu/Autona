"""Fetch the plugin listing shipped with Autona (ADR-009 C.5).

A release carries ``_internal/assets/plugins.json``: the listing a launch
reads before its first fetch, whose blocked rows are in effect from the
first launch. This writes ``assets/plugins.json`` (not in git), which
packaging/autona.spec takes into ``_internal/assets/``. Run it before
pyinstaller, in every release build (build_release.yml does; a local build
must too): scripts/validate_release_zip.ps1 refuses a zip without it.

The fetch is Autona's own (core's GitHubNetwork: https to GitHub's hosts
only, LISTING_URL, at most LISTING_MAX_BYTES) and the shape Autona's
(PluginListing.ParseListingBytes: a JSON object whose ``listed`` and
``blocked`` are both lists). Anything else exits non-zero and leaves
``assets/plugins.json`` as it was. Written through a ``.tmp``, replaced.

Usage: python scripts/fetch_plugins_listing.py [--out PATH]
"""

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / "assets" / "plugins.json"


def Write(content: bytes, out: Path) -> None:
    """``content`` to ``out`` through a ``.tmp``, replaced."""
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_name(out.name + ".tmp")
    try:
        with open(temporary, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, out)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def Fetch(fetch=None) -> bytes:
    """The listing's bytes, checked; raises ValueError when they are not a
    listing (``fetch()``: the bytes; GitHubNetwork's by default)."""
    from src.core.PluginInstalls import LISTING_MAX_BYTES
    from src.core.PluginListing import LISTING_URL, ParseListingBytes
    if fetch is None:
        from src.core.PluginNetwork import GitHubNetwork
        fetch = lambda: GitHubNetwork().GetBytes(LISTING_URL,  # noqa: E731
                                                 LISTING_MAX_BYTES)
    content = fetch()
    data = ParseListingBytes(content)
    if data is None:
        raise ValueError("plugins.json is not a listing (an object whose "
                         "listed and blocked are lists, at most "
                         f"{LISTING_MAX_BYTES} bytes)")
    return bytes(content)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        content = Fetch()
    except Exception as error:
        print(f"fetch_plugins_listing: failed ({type(error).__name__}: "
              f"{error})", file=sys.stderr)
        return 1
    Write(content, args.out)
    from src.core.PluginListing import ParseListingBytes
    data = ParseListingBytes(content)
    print(f"plugins.json: {len(data['listed'])} listed, "
          f"{len(data['blocked'])} blocked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
