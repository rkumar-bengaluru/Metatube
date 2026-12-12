"""Print the YouTube channel a ytstudio profile is logged in to. Run by ytstudio's own Python, never imported by the
helper.

Auth goes through ytstudio.services, so MetaTube never opens ytstudio's token or client-secret files. The profile
comes from the YTSTUDIO_PROFILE env var, which ytstudio itself honours. `ytstudio status` prints only the channel's
title, so the id comes from here. Imports of ytstudio stay inside functions so tests can import this module.
"""

import contextlib
import json
import sys


def channel() -> dict:
    from ytstudio.services import get_data_service

    # ytstudio prints its own messages to stdout; keep stdout for our single JSON object.
    with contextlib.redirect_stdout(sys.stderr):
        resp = get_data_service().channels().list(part="id,snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        raise LookupError("this login has no YouTube channel")
    item = items[0]
    return {"channel_id": item.get("id", ""), "title": (item.get("snippet") or {}).get("title", "")}


def main(argv: list[str]) -> int:
    try:
        out = channel()
    except BaseException as e:  # typer.Exit and HttpError both end here; never print credentials
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
