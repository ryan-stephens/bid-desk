"""Additive schema changes for the LIVE database (seed_sql.py drops everything, including the bid calendar).

Run as the Entra admin from the laptop:  uv run python scripts/migrate_sql.py
Each step checks first, so running it twice is safe.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from biddesk.db import connect  # noqa: E402
from seed_sql import APP_IDENTITY, PENDING_APPROVAL_DDL, PENDING_APPROVAL_GRANTS  # noqa: E402


def main():
    with connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT OBJECT_ID('dbo.pending_approval')")
        if cur.fetchone()[0] is None:
            cur.execute(PENDING_APPROVAL_DDL)
            print("created dbo.pending_approval")
        else:
            print("dbo.pending_approval already exists")
        cur.execute(PENDING_APPROVAL_GRANTS)  # GRANT is idempotent
        conn.commit()
        cur.execute("SELECT permission_name FROM sys.database_permissions p "
                    "JOIN sys.database_principals u ON u.principal_id = p.grantee_principal_id "
                    "WHERE u.name = ? AND p.major_id = OBJECT_ID('dbo.pending_approval')", APP_IDENTITY)
        print(f"{APP_IDENTITY} on dbo.pending_approval:", sorted(r[0] for r in cur.fetchall()))


if __name__ == "__main__":
    main()
