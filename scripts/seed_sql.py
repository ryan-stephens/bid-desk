"""Create the schema and load SYNTHETIC data into Azure SQL. Idempotent (drops and recreates).

Run as the Entra admin from the laptop:  uv run python scripts/seed_sql.py
Scenario: a fictional pavement-marking contractor formed by acquiring three regional
companies. Each acquired company kept its own item codes, so the canonical catalog plus an
alias table is the "normalize data from acquisitions" part of the story.
"""
import datetime as dt
import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biddesk.db import connect  # noqa: E402

APP_IDENTITY = os.environ.get("APP_IDENTITY_NAME", "id-biddesk-app")

# Proposals awaiting human approval (biddesk.approvals). Shared with migrate_sql.py, which adds it to a
# live database without the drop-and-recreate above.
PENDING_APPROVAL_DDL = """CREATE TABLE dbo.pending_approval (
  run_id VARCHAR(40) PRIMARY KEY, itb_id VARCHAR(20) NOT NULL, requested_by NVARCHAR(120) NOT NULL,
  backend VARCHAR(20) NOT NULL, proposed_json NVARCHAR(MAX) NOT NULL, snapshot_json NVARCHAR(MAX) NOT NULL,
  created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
  resolved_at DATETIME2 NULL, approved BIT NULL, resolved_by NVARCHAR(120) NULL, result_json NVARCHAR(MAX) NULL);
"""
# Insert the proposal, update it once when decided. Still no DELETE anywhere for the app.
PENDING_APPROVAL_GRANTS = f"""GRANT INSERT, UPDATE ON dbo.pending_approval TO [{APP_IDENTITY}];
"""
rng = random.Random(7)

OPCOS = [
    (1, "Bluestem Striping (fictional)", "NE", "Excel workbooks"),
    (2, "Cedar Valley Markings (fictional)", "IA", "Desktop database"),
    (3, "Lakeshore Traffic Lines (fictional)", "MN", "Cloud accounting export"),
]

# code, description, unit, crew_type, base unit price (USD)
PAY_ITEMS = [
    ("PM-101", '4" solid line, waterborne paint', "LF", "paint", 0.18),
    ("PM-102", '4" broken line, waterborne paint', "LF", "paint", 0.20),
    ("PM-111", '4" solid line, epoxy', "LF", "epoxy", 0.42),
    ("PM-112", '4" broken line, epoxy', "LF", "epoxy", 0.46),
    ("PM-121", '6" wet reflective preformed tape', "LF", "tape", 3.10),
    ("PM-131", "Grooving for recessed pavement markings", "LF", "grooving", 0.95),
    ("PM-141", "Crosswalk marking, thermoplastic", "SF", "thermo", 7.50),
    ("PM-142", '24" stop bar, thermoplastic', "LF", "thermo", 9.00),
    ("PM-151", "Pavement symbol or arrow, thermoplastic", "EA", "thermo", 210.00),
    ("PM-152", "Pavement symbol, paint", "EA", "paint", 45.00),
    ("PM-161", "Raised pavement marker", "EA", "rpm", 28.00),
    ("PM-171", "Pavement marking removal, grinding", "LF", "grinding", 0.55),
    ("PM-181", "Temporary pavement marking tape", "LF", "tape", 0.70),
    ("PM-191", "Mobilization, pavement marking", "LS", "none", 4500.00),
]

# Each acquired company's legacy codes for the same items.
ALIASES = {
    1: {"PM-101": "WB4-SOL", "PM-102": "WB4-BRK", "PM-111": "EP4-SOL", "PM-112": "EP4-BRK", "PM-142": "TH-STOP24",
        "PM-151": "TH-SYM", "PM-121": "TAPE6-WR", "PM-181": "TMP-TAPE", "PM-191": "MOB"},
    2: {"PM-101": "2527-PNT-S", "PM-102": "2527-PNT-B", "PM-111": "2527-EPX-S", "PM-112": "2527-EPX-B",
        "PM-141": "2527-XWALK", "PM-142": "2527-STOP", "PM-151": "2527-SYM", "PM-171": "2527-REM", "PM-191": "MOBIL"},
    3: {"PM-101": "LTL-P4S", "PM-102": "LTL-P4B", "PM-111": "LTL-E4S", "PM-141": "LTL-XW", "PM-152": "LTL-PSYM",
        "PM-161": "LTL-RPM", "PM-171": "LTL-GRND", "PM-181": "LTL-TT", "PM-191": "LTL-MOB"},
}

STATE_FACTOR = {"NE": 1.00, "IA": 0.97, "MN": 1.08}

# crew id, opco, home state, crew type, night capable
CREWS = [
    (1, 1, "NE", "paint", True), (2, 1, "NE", "tape", True), (3, 1, "NE", "thermo", False),
    (4, 2, "IA", "paint", False), (5, 2, "IA", "epoxy", True), (6, 2, "IA", "thermo", False),
    (7, 3, "MN", "paint", True), (8, 3, "MN", "tape", True), (9, 3, "MN", "grinding", True),
    (10, 1, "NE", "rpm", True), (11, 2, "IA", "grinding", False),
]

BOOKINGS = [  # crew, start, end, job
    (2, "2027-04-05", "2027-04-30", "Booked: NE-2 urban tape program (fictional)"),
    (8, "2027-04-19", "2027-05-28", "Booked: MN trunk highway tape (fictional)"),
    (5, "2027-07-12", "2027-07-23", "Booked: IA county epoxy (fictional)"),
    (1, "2027-05-03", "2027-05-14", "Booked: Omaha arterial restripe (fictional)"),
    (4, "2027-05-24", "2027-06-11", "Booked: IA secondary roads paint (fictional)"),
]

PROFILE = {
    "company": "Prairie Line Group (fictional roll-up of three marking contractors)",
    "service_states": ["NE", "IA", "MN", "SD", "KS"],
    "min_job_value_usd": 15000,
    "min_bid_prep_days": 5,
    "dbe_certified": False,
    "self_performed_crew_types": sorted({c[3] for c in CREWS}),
    "notes": "No grooving equipment owned; grooving must be subcontracted.",
}

SCHEMA = f"""
IF OBJECT_ID('dbo.pending_approval') IS NOT NULL DROP TABLE dbo.pending_approval;
IF OBJECT_ID('dbo.bid_calendar') IS NOT NULL DROP TABLE dbo.bid_calendar;
IF OBJECT_ID('dbo.crew_booking') IS NOT NULL DROP TABLE dbo.crew_booking;
IF OBJECT_ID('dbo.crew') IS NOT NULL DROP TABLE dbo.crew;
IF OBJECT_ID('dbo.bid_history') IS NOT NULL DROP TABLE dbo.bid_history;
IF OBJECT_ID('dbo.pay_item_alias') IS NOT NULL DROP TABLE dbo.pay_item_alias;
IF OBJECT_ID('dbo.pay_item') IS NOT NULL DROP TABLE dbo.pay_item;
IF OBJECT_ID('dbo.opco') IS NOT NULL DROP TABLE dbo.opco;
IF OBJECT_ID('dbo.company_profile') IS NOT NULL DROP TABLE dbo.company_profile;

CREATE TABLE dbo.opco (id INT PRIMARY KEY, name NVARCHAR(100), state CHAR(2), legacy_system NVARCHAR(60));
CREATE TABLE dbo.pay_item (code VARCHAR(10) PRIMARY KEY, description NVARCHAR(120), unit VARCHAR(4), crew_type VARCHAR(20));
CREATE TABLE dbo.pay_item_alias (opco_id INT REFERENCES dbo.opco(id), legacy_code VARCHAR(20), code VARCHAR(10) REFERENCES dbo.pay_item(code),
  PRIMARY KEY (opco_id, legacy_code));
CREATE TABLE dbo.bid_history (id INT IDENTITY PRIMARY KEY, opco_id INT REFERENCES dbo.opco(id), legacy_code VARCHAR(20), state CHAR(2),
  letting_date DATE, customer NVARCHAR(100), quantity DECIMAL(12,2), unit_price DECIMAL(12,2), won BIT);
CREATE TABLE dbo.crew (id INT PRIMARY KEY, opco_id INT REFERENCES dbo.opco(id), home_state CHAR(2), crew_type VARCHAR(20), night_capable BIT);
CREATE TABLE dbo.crew_booking (id INT IDENTITY PRIMARY KEY, crew_id INT REFERENCES dbo.crew(id), start_date DATE, end_date DATE, job NVARCHAR(120));
CREATE TABLE dbo.company_profile (id INT PRIMARY KEY, profile_json NVARCHAR(MAX));
CREATE TABLE dbo.bid_calendar (id INT IDENTITY PRIMARY KEY, itb_id VARCHAR(20), due_date DATE, estimator NVARCHAR(60),
  markup_pct DECIMAL(5,2), notes NVARCHAR(400), approved_by NVARCHAR(120), run_id VARCHAR(40), created_at DATETIME2 DEFAULT SYSUTCDATETIME(),
  CONSTRAINT ck_markup CHECK (markup_pct BETWEEN 0 AND 40));
""" + PENDING_APPROVAL_DDL

# Least privilege inside the database: the app can read reference data and INSERT into the
# bid calendar. It cannot update, delete, or touch anything else.
GRANTS = f"""
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = '{APP_IDENTITY}')
  CREATE USER [{APP_IDENTITY}] FROM EXTERNAL PROVIDER;
GRANT SELECT ON SCHEMA::dbo TO [{APP_IDENTITY}];
GRANT INSERT ON dbo.bid_calendar TO [{APP_IDENTITY}];
""" + PENDING_APPROVAL_GRANTS


def bid_history_rows():
    customers = ["County highway dept (fictional)", "City public works (fictional)", "GC: Ridgeline Builders (fictional)",
                 "State DOT letting (fictional)", "GC: Northfield Paving (fictional)"]
    rows = []
    start = dt.date(2023, 3, 1)
    for opco_id, _, state, _ in OPCOS:
        aliases = ALIASES[opco_id]
        for n in range(45):
            letting = start + dt.timedelta(days=rng.randint(0, 1330))
            won = rng.random() < 0.36
            items = rng.sample(sorted(aliases), k=min(len(aliases), rng.randint(3, 6)))
            if "PM-191" not in items:
                items.append("PM-191")
            for code in items:
                _, _, unit, _, base = next(p for p in PAY_ITEMS if p[0] == code)
                qty = 1 if unit == "LS" else round(rng.uniform(0.2, 1.0) * {"LF": 60000, "SF": 3000, "EA": 400}[unit])
                drift = 1 + 0.04 * (letting.year - 2023)  # material and labor inflation
                price = base * STATE_FACTOR[state] * drift * rng.uniform(0.85, 1.18) * (0.95 if won else 1.04)
                rows.append((opco_id, aliases[code], state, letting, rng.choice(customers), qty, round(price, 2), int(won)))
    return rows


def main():
    with connect() as conn:
        cur = conn.cursor()
        for stmt in [s for s in SCHEMA.split(";\n") if s.strip()]:
            cur.execute(stmt)
        cur.executemany("INSERT INTO dbo.opco VALUES (?,?,?,?)", OPCOS)
        cur.executemany("INSERT INTO dbo.pay_item VALUES (?,?,?,?)", [p[:4] for p in PAY_ITEMS])
        cur.executemany("INSERT INTO dbo.pay_item_alias VALUES (?,?,?)",
                        [(o, legacy, code) for o, m in ALIASES.items() for code, legacy in m.items()])
        hist = bid_history_rows()
        cur.executemany("INSERT INTO dbo.bid_history (opco_id, legacy_code, state, letting_date, customer, quantity, unit_price, won) "
                        "VALUES (?,?,?,?,?,?,?,?)", hist)
        cur.executemany("INSERT INTO dbo.crew VALUES (?,?,?,?,?)", [(a, b, c, d, int(e)) for a, b, c, d, e in CREWS])
        cur.executemany("INSERT INTO dbo.crew_booking (crew_id, start_date, end_date, job) VALUES (?,?,?,?)", BOOKINGS)
        cur.execute("INSERT INTO dbo.company_profile VALUES (1, ?)", json.dumps(PROFILE))
        for stmt in [s for s in GRANTS.split(";\n") if s.strip()]:
            cur.execute(stmt)
        conn.commit()
        print(f"seeded: {len(PAY_ITEMS)} pay items, {len(hist)} bid history rows, {len(CREWS)} crews, grants for {APP_IDENTITY}")


if __name__ == "__main__":
    main()
