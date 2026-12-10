"""Azure SQL access with Entra authentication (no SQL passwords exist: the server is Entra-only)."""
import logging
import time

import mssql_python

from .config import settings

log = logging.getLogger("biddesk.db")

# The serverless free-offer database auto-pauses after 60 idle minutes. The first login while it resumes
# fails with a timeout or "database not available" (OperationalError); resuming takes seconds to about a
# minute. Only the *connect* is retried: a failed connect has done nothing, whereas retrying a statement
# after a timeout could repeat a write.
CONNECT_BACKOFF_S = (2, 4, 8, 16, 30)  # ~60 s in total
_sleep = time.sleep  # patched in tests


def _connect_once():
    # ActiveDirectoryDefault walks the azure-identity chain: the user-assigned managed identity in
    # Azure (selected by AZURE_CLIENT_ID), the az CLI login on a laptop.
    return mssql_python.connect(
        f"Server=tcp:{settings.sql_server},1433;Database={settings.sql_database};"
        "Authentication=ActiveDirectoryDefault;Encrypt=yes;TrustServerCertificate=no;"
    )


def connect():
    for attempt, delay in enumerate((*CONNECT_BACKOFF_S, None), start=1):
        try:
            return _connect_once()
        except mssql_python.OperationalError as e:  # transient: paused/resuming DB, network timeout
            if delay is None:
                raise
            log.warning("SQL connect attempt %d failed (%s); retrying in %ss (database may be resuming)",
                        attempt, str(e)[:120], delay)
            _sleep(delay)


def query(sql: str, *params) -> list[dict]:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params) if params else cur.execute(sql)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def execute(sql: str, *params) -> int:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        conn.commit()
        return cur.rowcount
