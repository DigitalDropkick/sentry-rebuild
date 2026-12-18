"""Read Sentry's current Anthropic API key without maintaining a second copy."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3


def anthropic_key():
    """Require the configured shared OpenClaw credential, never an old fallback."""
    path = Path.home() / ".openclaw" / "state" / "openclaw.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute("""
            SELECT json_extract(value_json, '$.profiles."anthropic:default".key')
              FROM config_machine_state
             WHERE state_key = 'authProfiles.store'
               AND json_extract(value_json, '$.profiles."anthropic:default".provider') = 'anthropic'
               AND json_extract(value_json, '$.profiles."anthropic:default".type') = 'api_key'
               AND EXISTS (SELECT 1 FROM config_machine_state
                            WHERE state_key = 'auth.sharedStore'
                              AND json_extract(value_json, '$.location') = 'state-db')
        """).fetchone()
    if not row or not isinstance(row[0], str) or not re.fullmatch(r"sk-ant-[!-~]+", row[0]):
        raise RuntimeError("OpenClaw anthropic:default API key unavailable")
    return row[0]
