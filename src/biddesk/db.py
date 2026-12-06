"""Azure SQL access with Entra authentication (no SQL passwords exist: the server is Entra-only)."""
import mssql_python

from .config import settings


def connect():
    # ActiveDirectoryDefault walks the azure-identity chain: the user-assigned managed identity in
    # Azure (selected by AZURE_CLIENT_ID), the az CLI login on a laptop.
    return mssql_python.connect(
        f"Server=tcp:{settings.sql_server},1433;Database={settings.sql_database};"
        "Authentication=ActiveDirectoryDefault;Encrypt=yes;TrustServerCertificate=no;"
    )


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
