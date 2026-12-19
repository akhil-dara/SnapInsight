"""One module per artifact family; each exposes ``parse(ctx)``."""


def skip_note(stage: str, name: str, e: BaseException) -> str:
    """One import-log line for an optional source that could not be read.

    Snapchat adds and drops tables and columns between versions, so a missing table or column is
    normal and is reported as such; anything else is a real failure and says so."""
    import sqlite3
    msg = str(e)
    if isinstance(e, sqlite3.OperationalError) and msg.startswith(("no such table", "no such column")):
        return f"{stage}: {name}: not in this app version ({msg})"
    if isinstance(e, IndexError) and msg == "No item with that key":
        return f"{stage}: {name}: not in this app version (a column it reads is absent)"
    return f"{stage}: {name} failed: {msg}"
