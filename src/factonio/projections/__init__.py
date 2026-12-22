"""`/v2` read models: view-shaped projections composed from the existing cores and stores, read-only.

`taxonomy` and `actions` are pure (zero I/O); `watermark`, `events` and `memo` are the thin read-only shells that
key and feed them. Nothing here writes a store, spawns a process or starts a background thread, except
that a Retry assessment's result is recorded once as served before its choices are (`trail.serve_result`).
"""
