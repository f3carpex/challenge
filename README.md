# Carpex Points

The F3 Carpex points standings. Every night a GitHub Action pulls attendance from F3 Nation's BigQuery, adds the approved Google Form entries, rescores the whole year, and publishes the page on GitHub Pages.

```
scoring/config.yaml    every point value and rule (edit here, not in code)
scoring/score.py       the scorer
scoring/query.sql      the BigQuery pull
site/index.html        the dashboard page
site/data/leaderboard.json   generated nightly; the page reads it
data/admin_events.csv  local copy of the admin sheet (2026 test seeds)
data/submissions.csv   empty template of the form/approval columns
.github/workflows/nightly.yml
```

## One-time setup

### 1. GitHub
1. Push this folder to a new repo (public is fine: raw attendance is git-ignored and only F3 names + points are published).
2. **Settings → Pages → Source: GitHub Actions.**

### 2. BigQuery access for the Action
The Action needs its own login. Pick one:

- **A. Ask F3 Nation's data team** to give a service account read access to the F3 dataset, then point `query.sql` straight at the F3 tables.
- **B. Do it yourself (what this repo is set up for):** a nightly **scheduled query** in your own Google Cloud project (it runs under your login, which already has access) copies `scoring/scheduled_query.sql` into `your_project.carpex_points.carpex_points`. A service account in your project with `BigQuery Data Viewer` + `BigQuery Job User` reads that table.

Then in the repo: **Settings → Secrets and variables → Actions**
- Secret `GCP_SA_KEY` = the service account's JSON key
- Variable `BQ_TABLE_PREFIX` = `your_project.carpex_points` (the dataset holding `carpex_points`)

### 3. Google Form (challenges, CSAUP, Do Epic Shit)
Create a form with these questions. **Use these exact titles**; the scorer reads them by name.

| Question title | Type | Notes |
|---|---|---|
| F3 name | Short answer, required | As it appears in the F3 app |
| What are you submitting | Multiple choice, required | `Monthly challenge`, `CSAUP`, `Do Epic Shit` |
| Which month | Dropdown | January … December (only for challenges) |
| Date | Date | When it happened |
| Tell us what you did | Paragraph | Proof link, distance, photo link, etc. |

Link it to a Google Sheet. In the **Form Responses** tab, add three columns to the right: **Approved**, **Points**, **User ID**.
- **Approved**: a site Q types `Yes` to count it. Blank = pending.
- **Points**: only for Do Epic Shit (defaults to 1,000) or a one-off adjustment.
- **User ID**: only if the scorer reports it couldn't match a name (Actions log shows "Could not match…").

### 4. Admin sheet: event designations
In the same Sheet, add a tab **Event designations** with columns `event_id, designation, note`. Designations:

| designation | effect |
|---|---|
| `csaup` | everyone who attended gets 150 |
| `convergence` | everyone who attended gets 100 (tagged convergences are already detected) |
| `murph` | attending completes May |
| `timed_mile` | attending is part of June |
| `twelve_days` | attending is part of December |
| `exclude` / `include` | force an event out of / back into scoring |

Make the designation column a dropdown: select the column (below the header), then **Data → Data validation → Add rule → Dropdown** with the options `Murph`, `Timed Mile`, `12 Days`, `CSAUP`, `Convergence`, `Exclude`, `Include`. Friendly labels and the lowercase names above both work.

Find an event's ID in BigQuery:
```sql
SELECT id, start_date, ao_name, name FROM `project.dataset.event_info`
WHERE region_name = 'Carpex' AND start_date BETWEEN '2027-05-24' AND '2027-05-31'
```

### 4b. Admin sheet: PAX (rename or hide)
Add a tab **PAX** with columns `user_id, f3_name, display_name, hide`. One row per PAX you want to change:
- **display_name**: what the board shows instead of their F3 app name.
- **hide**: `Yes` removes them from the board and the monthly challenge lists.
- Identify the PAX by **f3_name** (their name as it shows on the board now) or by **user_id** (shown as "ID" when you tap a PAX on the board). Use user_id when two PAX share a name, or once you've renamed someone.

Changes show up after the next nightly run, or right away with **Actions → Run workflow**.

### 5. Publish the tabs as CSV
**File → Share → Publish to web**, pick the tab, choose **CSV**, copy the link. Add repo variables:
- `SUBMISSIONS_CSV_URL` = Form Responses tab link
- `ADMIN_EVENTS_CSV_URL` = Event designations tab link
- `PAX_ADMIN_CSV_URL` = PAX tab link

(Anyone with those links can read those tabs. Keep phone numbers and emails off the form.)

### 6. Run it
**Actions → Nightly points update → Run workflow.** After that it runs every night.

## Switching to 2027
Set `year: 2027` in `scoring/config.yaml`, clear the 2026 test rows from the Event designations tab, and run the workflow.

## Running locally
```
pip install -r requirements.txt
python scoring/score.py --attendance data/attendance_2026.csv \
  --admin-events data/admin_events.csv --submissions data/submissions.csv
cd site && python -m http.server   # open http://localhost:8000
```

## How scoring works

- **Post** 10 · **Q / co-Q** 50 instead of the 10 (anywhere) · optional **Q outside Carpex** bonus via `q_outside_bonus` (currently 0)
- **Milestones**: highest tier reached (`milestones.mode: cumulative` to add tiers instead). Qs count toward the post total.
- **New AO** 25 the first time a PAX posts at an AO in the year, any region.
- **Convergence / CSAUP** 100 / 150 on top of the post points; an event that is both pays 150.
- **Visitors** (home region ≠ Carpex) earn points only at Carpex events.
- 2ndF, 3rdF, QSource, Social and Book Study events don't earn post/Q points.
- Events marked "Exclude stats from PAX Vault" in the F3 app are skipped unless you mark them `include`.
- The `CARPEX` region account is ignored (`ignore_pax`).

### Duplicate logs
The same workout often appears more than once: a Carpex "Downrange – Peak City" backblast plus Peak City's own backblast, or a shared AO (Gran Torino, Full Metal Jacket) logged by both regions. For each PAX and day the scorer merges:
1. records at the same AO, or with the same event name;
2. a `Downrange – X` record into a real post in region X that day;
3. a `#downrange` / `Downrange` record into a post outside the region that logged it.

Two genuinely different workouts the same day (005 then Shakin not Stirred) both count. On the 2026 data this turned 7,700 rows into 7,292 posts.

### Monthly challenges
| Month | Scored from |
|---|---|
| Jan | data: 15 posts in January |
| May | data: attended an event marked `murph` |
| Jun | data: 2 posts at "Ovaltime" events + an event marked `timed_mile` |
| Aug | data: 5 posts of the low-impact types listed in config |
| Sep | data: 21 posts in September |
| Dec | data: 12-day posting streak + an event marked `twelve_days` |
| Feb, Mar, Apr, Jul, Oct, Nov | form only |

Any month can also be completed by an approved form entry.

### AO passport
Each PAX's panel shows every Carpex AO that held a workout this year as a stamp; it fills in yellow with the date of their first post there. Downrange AOs aren't shown. With `location_latitude` / `location_longitude` in the scheduled query, stamps sit in their map positions; without them, they're laid out as a passport page.
