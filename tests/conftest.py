import pytest

from helpers import (FAR_AWAY, OFFICE, details_frame, export_frame, north_of, punch, site, write_export,
                     write_masters, write_xlsx)

HOME = FAR_AWAY
GANIT = north_of(OFFICE, 20_000)


@pytest.fixture
def month(tmp_path):
    """A synthetic November as files on disk: (clock-ins export, Details, master folder).

    The export is laid out as the HRMS writes it: a title line saying it covers
    01-Nov-2026 To 30-Nov-2026, the headings on row 3 and a footer. Two Acme
    employees, one at a client whose only office is still a candidate, one Acme
    employee with no punches, and a visitor who is not in Details.
    """
    rows = []
    for day in (2, 3, 4, 5, 6):
        stamp = f"{day:02d}-Nov-2026"
        rows += [punch("G1", f"{stamp} 09:30:00", "In", OFFICE), punch("G1", f"{stamp} 18:30:00", "Out", OFFICE)]
    rows += [
        punch("G2", "02-Nov-2026 09:40:00", "In", HOME),                        # remote day
        punch("G2", "03-Nov-2026 09:40:00", "In", HOME),                        # remote In ...
        punch("G2", "03-Nov-2026 17:00:00", "Out", OFFICE),                     # ... office later -> Review day
        punch("G2", "04-Nov-2026 09:40:00", "In", north_of(OFFICE, 800)),       # review band
        punch("G2", "05-Nov-2026 09:40:00", "In", GANIT),                       # Ganit office
        punch("G2", "06-Nov-2026 09:40:00", "In", None),                        # no location
        punch("G2", "06-Nov-2026 19:00:00", "In", OFFICE),
        punch("G2", "07-Nov-2026 00:10:00", "Out", HOME),                       # closes the 6th, not a new day
        punch("G3", "02-Nov-2026 09:00:00", "In", OFFICE),                      # client without a verified office
        punch("G1", "01-Dec-2026 09:30:00", "In", OFFICE),                      # outside the dates in the title
    ]
    rows += [punch("X9", f"{day:02d}-Nov-2026 10:00:00", "In", OFFICE) for day in (2, 3, 4)]  # not in Details
    clockins = write_export(export_frame(rows), tmp_path / "clockins.xlsx", ("01-Nov-2026", "30-Nov-2026"))
    details = write_xlsx(details_frame([
        ("G1", "Asha", "Pune", "Acme"), ("G2", "Bala", "Pune", "Acme-old name"),
        ("G3", "Chitra", "Mumbai", "Kite"), ("G4", "Dev", "Pune", "Acme", "Client Office", "2026-11-30"),
    ]), tmp_path / "details.xlsx")
    master = write_masters(
        tmp_path / "master",
        client_sites=[site("ACME-01", "Acme", OFFICE), site("KITE-01", "Kite", OFFICE, "candidate")],
        ganit_sites=[site("GANIT-A", "Ganit", GANIT)],
        aliases=[("Acme-old name", "Acme")],
    )
    return clockins, details, master
