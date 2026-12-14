"""Every statement on `metatube.publication`, `pin` and `collection` (Task 4 moves the store-mode commands here)."""

# A scheduled YouTube post whose time has passed goes live. Served by the partial index publication_scheduled, which
# holds only scheduled rows (usually none); writes no revision (status is not metadata).
PROMOTE_DUE = ("UPDATE metatube.publication SET status = 'live' WHERE platform = 'youtube' AND status = 'scheduled' "
               "AND metatube.ts_or_null(platform_meta->>'publish_at') <= now()")
