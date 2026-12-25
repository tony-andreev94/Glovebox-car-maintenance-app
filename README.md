<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="app/static/logo-dark.svg">
    <img src="app/static/logo.svg" alt="Glovebox" width="360">
  </picture>
</p>

<p align="center">A self-hosted app for car maintenance, repairs, insurance and vignettes.</p>

# Glovebox

A small self-hosted web app for keeping track of your cars: odometer, last maintenance,
insurance and vignette expiry, with one-click reminders for Google Calendar and Apple/iOS Calendar.

Built with **Python (FastAPI)**, **SQLite**, server-rendered **Jinja** templates and **HTMX**.
It runs as a single Docker container and keeps all data in one SQLite file in `/data`.

## Features

- **Add car**: name (required), make, model, license plate (optional).
- **My fleet**: overview of every car with colour-coded status (green = OK, amber = within 30 days, red = expired).
  Each car also has its own page in the sidebar.
- **Per car**: a photo, odometer (km), last maintenance date, insurance valid until, vignette yes/no and its
  expiry date (greyed out when there is no vignette). Dates are shown and entered as DD-MM-YYYY.
  Photos are resized to at most 1600 px and stored in `/data/photos`.
- **Calendar reminders**: once maintenance, insurance and vignette details are filled in, the car page offers
  - an **"Add to Google Calendar"** link for each date (insurance, vignette, next maintenance), and
  - an **.ics file** for Apple/iOS Calendar (also works with Outlook) with all dates and alerts 7 days and 1 day before.
  The next maintenance is due at the last maintenance date plus the interval in months (12 by default), or at the
  last maintenance odometer reading plus the interval in km (10 000 by default), whichever comes first.
  Both intervals are set in Settings.
- **Service/repair log ("Обслужване/Ремонт")**: a subpage under each car to record services and repairs
  (date, odometer, what was done, cost in €, workshop) with a running total. Adding a service moves the car's
  "last maintenance" date forward and updates the odometer if the reading is higher.
- **Import from Excel/CSV**: on the Обслужване/Ремонт page, "Импорт от Excel/CSV" takes an .xlsx or .csv
  expense sheet, guesses which column is the date, km, description, cost, workshop and type, shows a preview,
  converts leva to euro if needed, and skips records that are already there.
- **Settings**: light/dark theme, maintenance interval, and **Export to CSV** (cars, and the service/repair history).
- **Language**: the interface is in Bulgarian.
- **Installable (PWA)**: on your phone, use "Add to Home Screen" to get an app icon.

## Run locally (Windows, macOS or Linux)

You need Python 3.11 or newer.

```powershell
cd C:\Users\tonya\Documents\car-maintenance
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open <http://localhost:8000>. Data is stored in `data\car-maintenance.db` inside the project folder
(set the `DATA_DIR` environment variable to put it somewhere else).

### Run the tests

```powershell
pip install -r requirements-dev.txt
pytest
```

## Run with Docker

```bash
docker compose up -d --build
```

Open <http://localhost:8000>. The database lives in `./data` on the host.

Or without Compose:

```bash
docker build -t car-maintenance .
docker run -d --name car-maintenance -p 8000:8000 -v "$(pwd)/data:/data" car-maintenance
```

## unRAID

Once the code is on GitHub, the included workflow (`.github/workflows/docker-publish.yml`) builds the image
and publishes it to `ghcr.io/tony-andreev94/glovebox-car-maintenance-app:latest` on every push to `main`.

In unRAID: **Docker → Add Container** and set

| Field | Value |
|---|---|
| Repository | `ghcr.io/tony-andreev94/glovebox-car-maintenance-app:latest` |
| Network type | `bridge` |
| Port | container `8000` → host e.g. `8000` |
| Path | container `/data` → host `/mnt/user/appdata/car-maintenance` |
| Variable (optional) | `TZ` = `Europe/Sofia` |

If the GitHub package is private, either make it public in the package settings on GitHub, or log in to
GHCR on the unRAID server with a personal access token that has `read:packages`.

**Backups:** copy the appdata folder (`car-maintenance.db` plus the `photos` folder), or use the CSV export.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATA_DIR` | `./data` (Docker: `/data`) | Where the SQLite database is stored |
| `PORT` | `8000` (Docker only) | Port the server listens on inside the container |

## Project layout

```
app/
  main.py          routes and pages
  db.py            SQLite storage
  reminders.py     Google Calendar links and .ics generation
  templates/       Jinja HTML templates
  static/          CSS, JS, HTMX, icons, PWA manifest and service worker
tests/             pytest tests
Dockerfile
docker-compose.yml
```

**Behind a reverse proxy with a login** (e.g. an nginx access list or basic auth): the app asks the browser to
send that login when it loads its manifest too, so "Install app" / "Add to Home Screen" works as a real app.

There is no login built in: run it on your home network (or behind your reverse proxy with authentication)
rather than exposing it directly to the internet.
