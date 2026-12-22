# Client-office geofence attendance

Gives every remote clock-in exactly one label, from how far the punch was from the person's office: a client-deployed employee (in Details) is measured from that client's offices, and everyone else in the export, the **Ganit office staff**, from the Ganit offices, where any Ganit office counts. Runs on this computer only: no internet, no APIs, no cloud.

| Label | Rule |
|---|---|
| **Client office** | Within the radius (500 m) of any office of that employee's client |
| **Ganit office** | Within the radius of a Ganit office |
| **Review** | Up to 500 m beyond the radius of the nearest client office |
| **Remote** | Everything else |
| **Site unknown** | The client has no verified office yet |
| **No location** | The punch has no latitude/longitude |

Precedence is Client office, then Ganit office, then Review, then Remote.

## Before the first real run

A new row in `master/client_sites.xlsx` or `master/ganit_sites.xlsx` starts as `candidate`. **Only `verified` offices are used**: a client with no verified office gets *Site unknown* for every punch.

To verify an office:

1. Check it on a map. Paste its `lat, lon` into Google Maps, or right-click the real building and copy its coordinates.
2. Set `status` to `verified`, and fill in `verified_by` and `verified_on`. On the app's **Offices** page this is the *Confirmed* choice, and the date is filled in for you.

The client offices were confirmed on 11 Dec 2026: 13 rows are `verified`. Still open (see each row's `notes`):

- `PFL-01`, `NIVA-01`, `AVANSE-01` and `JANA-01` keep the position of the November 2026 clock-ins, because the pin in the office list was 0.5 to 1.9 km from the building those clock-ins name.
- `PFL-02`, `WIPRO-02`, `AVADA-02`, `AVADA-03` and `KISSHT-01` had no clock-ins nearby, so their pins are not checked against clock-ins. Check them on a map.
- `HDFC-02` (Vashi), `AVANSE-02` (J B Nagar) and `WIPRO-01` (Koramangala) are places where employees clock in that are not in the office list. They stay `candidate`. Verify one only if the client has an office there, or set it to `retired` to keep it but never use it.
- `AVADA-01` (Gurugram) has no address yet.
- Ganit has three offices, all `verified`: `GANIT-BLR` at Rockline Centre, MG Road, Bengaluru; `GANIT-NCR` at Iris Tech Park, Sector 48, Gurugram (the export's *Ganit Delhi NCR* staff work there); `GANIT-CHN` at Geeyam Tech Square, Perungudi, Chennai. There is no Mumbai office: the export's *Ganit Office Mumbai* staff are listed with their clock-ins and clock-outs, never judged at or outside an office (`ganit_staff.no_office` in `config/settings.yaml`).

To see what the candidate offices would give before verifying them, run with `--preview`, or press **Use unconfirmed offices** in the app. A preview report is named `..._PREVIEW.xlsx`, has red sheet tabs, and must not be shared as attendance.

## Setup (once)

Needs Python 3.11 and internet for the install only.

```
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Share the app (Windows and Mac)

Other people get a ready-to-run app: they unzip it and double-click it. They need no Python, no commands and no internet, and it runs on their computer only. Each zip has a `READ ME FIRST.txt` with the steps, including the one-time security prompt (the app is not signed with a paid certificate).

| Zip | For | Built on |
|---|---|---|
| `Client-office-attendance-<version>-Windows.zip` | Windows 10 and 11, 64-bit | Windows |
| `Client-office-attendance-<version>-Mac-Apple-silicon.zip` | Macs with an M1 or later chip, macOS 12 or later | GitHub (a Mac) |
| `Client-office-attendance-<version>-Mac-Intel.zip` | Macs with an Intel processor, macOS 12 or later | GitHub (a Mac) |

**The Windows zip, built here.** Once, set up the build environment:

```
py -3.11 -m venv .build-venv
.build-venv\Scripts\python -m pip install -r packaging\requirements-build.txt
```

Then for each version:

```
.build-venv\Scripts\python packaging\build.py --seed master
```

It builds the app, checks it end to end (`packaging/smoke_test.py`: the libraries, a first start, a 5-day export with title lines, the report, a second start, saving an office table, stopping) and writes the zip to `dist\`. `--seed master` packs your office tables in: they fill a new user's tables on the first start. Without it the app starts with empty tables. **A zip built with `--seed` holds the office tables, so share it only with people who may see them.**

**The Mac zips, built on GitHub.** A Mac app can only be built on a Mac. On GitHub, open **Actions**, then **Build the apps**, then **Run workflow** (or push a tag such as `v1.0.1`). It builds and checks all three zips, each on its own system, and puts them on the run's page under **Artifacts** for 30 days. These are built from git, which has no office tables, so they start empty: send the person your three office tables and they bring them in with **Import office tables…** in the app's window.

**Where the app keeps its data.** Office tables, their archive and a log (`app.log`) are kept per user, so a newer version keeps them:

- Windows: `%APPDATA%\Client-office attendance`
- Mac: `~/Library/Application Support/Client-office attendance`

A `settings.yaml` put in that folder overrides the packed settings. The app's small window has **Open in browser**, **Stop**, **Import office tables…** and **Open the folder**. Closing it stops the app. If the app is started again while it runs, the browser opens the running copy, and a newer version takes the older one's place.

**A new version.** Raise `__version__` in `geofence/__init__.py`, build again and share the new zips.

## Run a week or a month

**The files**

- The clock-ins export can be used as the HRMS writes it. Its column headings are found on any of its first 20 rows, so title lines above them (the company name, "Remote clock-ins - 01-Dec-2026 To 21-Dec-2026") are fine, and so is the "Generated on" line at the end. The same goes for Details.
- The export can cover any dates: a week, a fortnight, part of a month or a whole month, also across a month's end (28 November to 4 December is one period).
  - The dates come from the title line when it names them. Without a title line they run from the day of the first punch to the last working day with punches.
  - A punch outside those dates is left out. That is usually a clock-out just after midnight on the first day, which closes a working day before the export starts.
  - An export longer than a month is looked at one calendar month at a time: the month with the most punches first, the others from a Month list.


**Command line**

```
.venv\Scripts\python run.py --clockins "C:\path\Remote clock-ins.xlsx" --details "C:\path\Details.xlsx" --month 2026-11
.venv\Scripts\python run.py --clockins "C:\path\Remote clock-ins.xlsx" --details "C:\path\Details.xlsx" --leave "C:\path\Employees Leave Requests.xlsx"
```

The report is written next to the clock-ins file as `report_2026-11.xlsx` for a whole month, or with its dates, such as `report_2026-12-07_to_2026-12-11.xlsx` for a week.

| Option | What it does |
|---|---|
| `--month YYYY-MM` | Month to report from an export longer than a month. Default: the whole export when it covers a month or less, else the month with the most punches |
| `--out FOLDER` | Where to write the report. Default: the folder of the clock-ins file |
| `--preview` | Also use `candidate` offices |
| `--radius-m 300` | Override the default radius for this run |
| `--all-sheets` | Also write the working sheets after the two report sheets (see *The report*) |
| `--compare-radii 300,500,750` | Add a *Radius check* sheet: day statuses at each radius and how many days change |
| `--validation-sample 50` | Add a *Validation sample* sheet: random punches to label by hand on a map. The tool's own label is in hidden columns until you are done, and the sheet shows the agreement |
| `--master FOLDER`, `--config FILE` | Use office tables or settings from somewhere else |

**App (web pages on this computer)**

Double-click `run_app.bat`, or run `.venv\Scripts\python server.py`. Your browser opens at http://127.0.0.1:8765/. Keep the black window open while you work; close it to stop the app.

1. Choose the remote clock-ins export and the Details file, and if you have it the leave requests export (optional).
2. Press **Show attendance**. If a file is missing, the reason is written under its box. Once the files are read they fold into one line; **Change files** opens them again.

**Leave.** The leave requests export (Keka's *Employees Leave Requests*, headings on row 1 or under title lines) is matched to the clock-ins by *Employee Number*. Only **Approved** requests count; Cancelled, Rejected and Pending ones are ignored. A request covers the weekdays from its *From Date* to its *To Date*, as the export counts them (a request from Friday to Monday is two days).

- A **full day of leave** is purple and is not a working day: it is in neither the days at the office nor the days clocked in, even if the person clocked in that day (the day details still show that clock-in).
- A **half day** (a request starting in its *SecondHalf* or ending in its *FirstHalf*) with a clock-in is judged like any other day, with a purple foot on its square; a half day with no clock-in is purple. Two half-day requests on the same day make a full day.
- Without a leave file nothing is marked and nothing changes.

The **Dashboard** shows, for everyone in the clock-ins export, **how many of the days they clocked in were at their office**: the client office for client-deployed employees (those in Details), any Ganit office for everyone else (the Ganit office staff). Ganit staff whose location has no Ganit office (Mumbai) are not judged: their days show only that they clocked in.

- Three figures beside the heading: **Employees** (everyone in the export, the headcount), **Client office** (the client-deployed employees) and **Ganit office** (the Ganit office staff). The last two open a list: the clients with their confirmed offices, or the Ganit locations from the export (such as Ganit Office Chennai) with the Ganit offices they are measured from. The Employees figure always counts everyone.
- **By client**: each client with a bar and its days at the client office out of the days clocked in, lowest share first.
- **By Ganit office**: each Ganit location as the export names it, with its number of employees.
- Choosing a line in **By client** or **By Ganit office**, or a name in the Client office or Ganit office list, shows only its people in the Employees list. Choosing the same line again shows the whole group again.
- **Employees**: one row per person, lowest share first: a bar and the days at their office out of the days clocked in (no percentages). The squares are the days the export covers (a week shows five or seven, a month its thirty or so): green at their office, orange outside, grey-blue clocked in with no Ganit office to judge it by (Mumbai), purple on leave, light grey no clock-in (weekends lighter). Mumbai staff's rows read *N days clocked in*. With a leave file, a row also says how many days the person was on leave. Point at a square for that day's place and times.
- Open a row (the name) for every day the person clocked in: the date, the first clock-in, the last clock-out, where they were, and how far that was from the client office. A clock-out after midnight and before 04:00 closes the day before.
- **Show** above the list picks who is in it: *All employees*, *Client office employees*, *Ganit Bangalore and Gurugram* (Ganit Office Bengaluru and Ganit Delhi NCR, the Gurugram office's staff) or *Others: Chennai and Mumbai* (every other Ganit location). Which locations are which is set in `config/settings.yaml` (`ganit_staff`).
- Choosing one of the last three adds a second list next to it: **Client** (*All clients*, then each client) or **Ganit office** (*All*, then each Ganit location of that choice as the export names it). Choosing a line in By client or By Ganit office sets both lists to it.
- **Find an employee** searches what is shown by name, number, client or Ganit office. The column headings sort the list.
- A client employee's day counts as at the client office when the first clock-in is within 500 m (the radius) of one of the client's confirmed offices; days at a Ganit office and in the Review band count as outside. A Ganit office employee's day counts as at the office when the first clock-in is within the radius of any confirmed Ganit office.
- **Download Excel report** gives the two-sheet report described below: clock-ins per employee, and every clock-in in detail.

If the program's files change while the app is running, the next check says so. Start `run_app.bat` again: when an older copy of the app is still running, it stops that copy and starts the current one in its place, so the browser always gets the latest version. (`python server.py` on its own leaves a running copy alone; add `--replace-older` for the same behaviour.)

People whose client has no confirmed office cannot be checked, nor can the Ganit office staff while no Ganit office is confirmed. The page says how many, and offers **Confirm offices** or **Use unconfirmed offices** (the same as `--preview`). While some Ganit offices are confirmed and others are not, the page says so: the staff of an unconfirmed Ganit office are counted as outside until it is confirmed.

The **Offices** page lists the client offices and the Ganit offices, one line each: client (client offices only), office name, address, position, radius and status (*Not confirmed*, *Confirmed* or *Not used*; `candidate`, `verified` and `retired` in the Excel file).

- **Add a client office** and **Add a Ganit office** add a line. The address is for reading only; the position is what is measured from. The client box suggests the clients already known; if no one in the loaded Details works for the client you typed, it says so, because such an office is never used.
- The position takes `latitude, longitude` as Google Maps copies it, or a Google Maps link to the place.
- Leave the radius blank for the default (500 m), or give this office its own.
- The cross removes an office. The version being replaced is kept in `master/archive`.
- **Save offices** writes the tables. Going back to the Dashboard with changes not saved yet saves them first, and the dashboard is checked again with the same files, so a confirmed office shows in the figures at once. A line that cannot be saved keeps you on the page with its reason under the box it is about, and nothing is written.
- If the office tables are changed in Excel while the app is open, coming back to the browser checks the dashboard again.
- `project_aliases.xlsx` is edited in Excel.

The heading names the dates the export covers, such as *Attendance, 7–11 December 2026* or *Attendance, November 2026*. If the export covers more than a month, a Month list appears next to **Download Excel report**.

The pages are plain files in `web/` (`index.html`, `app.css`, `app.js`, `favicon.svg`) and follow the light or dark setting of the computer. They load nothing from the internet, so the text is set in the Windows font. They need `server.py` running to read the Excel files, so opening `index.html` directly from the folder shows a note and nothing else.

| Option | What it does |
|---|---|
| `--port 9000` | Use another port. Default 8765 |
| `--no-browser` | Do not open the browser |
| `--master FOLDER`, `--config FILE` | Use office tables or settings from somewhere else |

Uploaded files are read in memory for that one check. The app keeps nothing and writes nothing except the office tables when you save them.

## Inputs

| File | Columns used |
|---|---|
| HRMS remote clock-ins export (.xlsx) | Employee Number, Employee Name, Location, Time Stamp, Punch Status, Latitude, Longitude, Address |
| Details (.xlsx) | Employee Number, Full Name, Current Location, Project Name, Category (and DOJ if present) |

If one of these columns is missing, or a time stamp is not `DD-Mon-YYYY HH:MM:SS`, the run stops and says why. Nothing is labelled from a file it does not understand.

Cleaning: names and cities are trimmed (stray newlines included), text coordinates become numbers, blank rows and the export footer are dropped, and identical punches (same employee, time, status and position) are dropped. Only Details rows with Category `Client Office` are used. Time stamps are taken as IST, as exported.

## Master tables (`master/`)

| File | What it holds |
|---|---|
| `client_sites.xlsx` | One row per client office: `site_id, client, site_name, address, lat, lon, radius_m, status, source, verified_by, verified_on, notes` |
| `ganit_sites.xlsx` | Ganit's own offices, same columns |
| `project_aliases.xlsx` | `project_raw → client`, for example `Kissht-will leave → Kissht` |

- `status` is `candidate`, `verified` or `retired`.
- A client can have several offices. A punch inside any of them counts.
- Leave `radius_m` blank to use the default. Fill it in to give one office its own radius.
- Every time a table changes, a dated copy goes to `master/archive/`, so you can see which offices a past report used.
- A problem in a table (a verified office without coordinates, a repeated `site_id`, an unknown status) stops the run with the row numbers.

## The report

The report has two sheets and nothing else.

| Sheet | One row per | Columns |
|---|---|---|
| **Summary** | employee: client staff in Details, then the Ganit office staff | Employee name, Works at, Client or Ganit office, Total clock-ins, Clock-ins at their office, Clock-ins outside their office, Clock-ins with no clock-out, Days on leave (with a leave file) |
| **Clock-in details** | clock-in | Employee number, Employee name, Works at, Client or Ganit office, Date, Day, Clock-in, Clock-in counted as, Leave that day (with a leave file), Clocked in at, Clock-in address, Distance from their office (km), Office measured from, Clock-in latitude and longitude, Clock-out, Clocked out at, Clock-out address, Hours (clock-in to clock-out) |

*Their office* is the client's offices for client staff (*Works at* Client office), and any Ganit office for the Ganit office staff (*Works at* Ganit office: everyone in the export who is not a client-deployed employee in Details; *Client or Ganit office* is their Location in the export, such as Ganit Office Bengaluru).

- Both sheets count **clock-ins** (In punches), not days. Someone who clocks in twice in a day has two clock-ins, so these numbers can be a little higher than the days on the page.
- A client employee's clock-in is at their office when it is within 500 m (the radius) of one of that client's verified offices; a Ganit office employee's, when it is within the radius of any verified Ganit office. Every other clock-in with a location is outside. A client employee at a Ganit office is outside the client office.
- A clock-in's **clock-out** is the next punch of the same person on the same working day, when that punch is an Out. A clock-out after midnight and before 04:00 closes the day before (shown as "(next day)"). *Hours, clock-in to clock-out* in **Clock-in details** is the time between the two.
- A clock-in followed by another clock-in, or by nothing that day, has no clock-out and no hours. *Clock-ins with no clock-out* says how many there were.
- A clock-in with no location is in the total but in neither count; its row in **Clock-in details** reads *No location*.
- Every clock-in is one row of **Clock-in details**, so each count in **Summary** can be checked there with a filter on *Clock-in counted as*. A clock-out with no clock-in before it that day also gets a row, with the clock-in blank.
- **Summary** lists the client staff first, then the Ganit office staff, each with the most outside clock-ins first. Someone in Details with no clock-ins in the export has zeros.
- The counts are blank, and the client reads *(no confirmed office)*, when the client has no verified office to measure from; for the Ganit office staff, *(no confirmed Ganit office)* when no Ganit office is verified.
- Staff whose Location has no Ganit office (*Ganit Office Mumbai*, from `ganit_staff.no_office`) are listed, not judged: *Client or Ganit office* reads *Ganit Office Mumbai (no Ganit office)*, their at and outside counts are blank, and each clock-in reads *Clocked in (no Ganit office)* with no distance and no colour. Their total clock-ins, clock-outs and hours are as usual.
- With a leave file: *Days on leave* is each person's approved leave in the period (a half day is 0.5), and *Leave that day* names a clock-in's leave (*Full day: Privilege (Paid) Leave*, *Half day: ...*). A clock-in on a full day of leave reads *On leave that day* and is in neither count, only in the total. Without a leave file these columns are left out.
- Two people with the same name get their employee number after the name.
- The distance is measured to the nearest verified office of the employee's client, or for the Ganit office staff to the nearest verified Ganit office, named in *Office measured from*. Hours are shown as h:mm and add up in Excel.

**Working sheets**

`run.py --all-sheets` adds the tables the report is built from, for checking the tool and maintaining the office tables. The app's download never includes them.

| Sheet | One row per | What to look at |
|---|---|---|
| **Days by status** | employee | Days by status and % at client office |
| **Daily** | employee per working day | First In and Last Out times, status, nearest office, distance |
| **Punches** | punch | Label, nearest office, distance, HRMS address |
| **Exceptions** | issue | Everything to check by hand (below) |
| **Site health** | office | Punches inside, p50/p95 distance, whether the anchor still fits |
| **Proposed anchor updates** | office | Anchors that look more than 50 m off. Approve or reject each |
| **Office candidates** | cluster | Where a client's employees clock in on weekday mornings |
| **Run info** | | Files, counts and settings used |

"Days" are days with at least one remote clock-in, not working days. % at client office is blank when the client has no usable office or the employee has no punches.

Label cells in the working sheets are tinted: blue for Client office, aqua for Ganit office, orange for Review, grey for Remote.

**Exceptions**

| Type | Meaning |
|---|---|
| Client has no usable office | All of that client's punches are *Site unknown* |
| Possibly missing from Details | Someone not in Details has 3 or more punches inside a client office |
| Punches at another client's office | Someone in Details has 3 or more punches inside a different client's office |
| No punches | A Details employee with no remote clock-ins in the export |
| Day sent to Review | The first In was elsewhere but a later punch was at the client office |
| Punch in Review band | 500–1,000 m from the office. The coordinates are given so you can check on a map |
| No In punch | A day with only Out punches; its earliest punch decided the day |
| Punches without location | How many of an employee's punches had no coordinates |
| Listed twice in Details | The first row was used |

## Rules in brief

- **Working day.** Punches before `day_start` (04:00) belong to the previous day, so a clock-out a few minutes after midnight closes that day's shift instead of creating a new day. Set `day_start: "00:00"` for plain calendar days.
- **Day status.** `day_rule: first_in`: the earliest In punch decides the day. If it was not at the client office but a later punch that day was, the day is *Review*. `day_rule: any`: the day is *Client office* if any punch was.
- **Ganit office days** do not count towards % at client office unless `ganit_counts_as_present: true`.
- **Ganit office staff by Location.** `ganit_staff.main_offices` (Ganit Office Bengaluru, Ganit Delhi NCR) are the dashboard's *Ganit Bangalore and Gurugram*; every other Ganit location is under *Others*. `ganit_staff.no_office` (Ganit Office Mumbai) lists Locations with no Ganit office: their staff's clock-ins and clock-outs are listed, never judged. Names match whatever their case and spacing.
- **Anchor calibration.** For each office, the punches within 300 m are taken (at least 10 from 2 employees, or 15 when the client has one employee). If their median is more than 50 m from the anchor, the move is listed under *Proposed anchor updates*. Anchors are never changed automatically; copy an approved position into the office table yourself.
- **Finding offices.** Weekday In punches between 07:00 and 12:00 are grouped (DBSCAN, 150 m, at least 5 punches). Groups at a Ganit office are dropped. A group used by one employee may be a home: check it by hand before adding it.

All numbers above are in `config/settings.yaml`. Changing a setting needs no code change.

## Runbook

1. Export the week's or the month's remote clock-ins from the HRMS. The file can go in as it is.
2. Update Details for anyone who joined, left or changed client.
3. Run `run.py`, or double-click `run_app.bat` (or the packaged app) and choose the two files, plus the leave requests export if you have it.
4. Read the list on the page, or the **Summary** sheet of the report. Fix Details or the office tables where needed and run again.
5. Share the report. To check the tool itself, run `run.py --all-sheets` and go through **Exceptions** and **Proposed anchor updates**.

## Privacy

- Location history is personal data. Keep the export, Details and the reports on this machine and limit who can open them.
- The report is written next to the clock-ins file, not into this project. **If "no cloud" is a hard rule, keep those files, and ideally this project, outside OneDrive or any other synced folder.**
- `.gitignore` keeps exports, reports, the office tables and the built zips out of git. The office tables are excluded because an unverified candidate can turn out to be someone's home.
- The app listens on `127.0.0.1` only, so other computers on the network cannot reach it. It refuses requests that come from another website, its pages load nothing from the internet (no fonts, scripts or map tiles), and it sends no usage statistics.
- The export has no GPS accuracy column, so a weak fix cannot be told from a good one, and a fake-GPS app cannot be detected. That is what the Review band and the median anchors are for.

## Tests

```
.venv\Scripts\python -m pytest
```

The tests use synthetic data. The regression check against the real November 2026 files runs only when you point it at them:

```
$env:GEOFENCE_NOV_CLOCKINS = "C:\path\Remote clock-ins Nov.xlsx"
$env:GEOFENCE_NOV_DETAILS  = "C:\path\Details.xlsx"
.venv\Scripts\python -m pytest tests\test_regression.py
```

It compares the label counts with `tests/baseline/november_2026.json`, checks the anchors come back within 50 m, and checks the run takes under 10 seconds. If a change to the rules is intended, set `GEOFENCE_UPDATE_BASELINE=1` once to accept the new counts.

## Layout

```
config/settings.yaml      radius, review band, day rule, Ganit staff locations, calibration, discovery
master/                   office tables and project aliases, plus archive/
geofence/io.py            load, check columns, clean; read and write master tables
geofence/geo.py           haversine distance, choosing the office a punch is judged against
geofence/classify.py      punch labels, day status, summary, clock-in counts for the report
geofence/leave.py         the days on approved leave, from the leave requests export
geofence/anchors.py       site health, anchor calibration, finding offices
geofence/checks.py        exception checks
geofence/pipeline.py      the whole run, shared by run.py and server.py
geofence/report.py        Excel writer
run.py                    command line
server.py, run_app.bat    local web app (Python standard library only) and its launcher
desktop.py                the packaged app's start: server, browser, its small window, its own data folder
packaging/                build.py, the PyInstaller recipe, smoke_test.py, icons, READ ME FIRST files
.github/workflows/        build-apps.yml: builds and checks the Windows and Mac zips on GitHub
web/                      the pages: index.html, app.css, app.js, favicon.svg
tests/                    pytest suite
```
