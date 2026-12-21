import csv
import io
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db
from .photos import PhotoError, delete_photo, photo_path, save_photo
from .reminders import (
    build_ics,
    build_reminders,
    google_calendar_url,
    next_maintenance,
    parse_date,
    reminders_ready,
    show_date,
)

BASE_DIR = Path(__file__).resolve().parent



@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Car Maintenance", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

SOON_DAYS = 30


# ---------- template helpers ----------

def format_date(value: str | date | None) -> str:
    d = parse_date(value) if isinstance(value, str) or value is None else value
    return show_date(d) if d else "—"


def date_status(value: str | date | None) -> dict | None:
    """Days left until a date, plus a status used for colouring: ok, soon or expired."""
    d = parse_date(value) if isinstance(value, str) or value is None else value
    if not d:
        return None
    days = (d - date.today()).days
    if days < 0:
        return {"days": days, "status": "expired", "text": f"expired {abs(days)} day{'s' if days != -1 else ''} ago"}
    if days == 0:
        return {"days": 0, "status": "soon", "text": "today"}
    status = "soon" if days <= SOON_DAYS else "ok"
    return {"days": days, "status": status, "text": f"in {days} day{'s' if days != 1 else ''}"}


def date_value(value: str | None) -> str:
    """Value for a date input: DD-MM-YYYY if it parses, otherwise what the user typed."""
    d = parse_date(value)
    return show_date(d) if d else (value or "")


templates.env.filters["fdate"] = format_date
templates.env.filters["dval"] = date_value
templates.env.globals["date_status"] = date_status


def render(request: Request, name: str, status_code: int = 200, **context):
    settings = db.get_settings()
    context.setdefault("active", "")
    return templates.TemplateResponse(
        request,
        name,
        {"cars": db.list_cars(), "settings": settings, **context},
        status_code=status_code,
    )


def clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def interval_months() -> int:
    try:
        return max(1, int(db.get_settings()["maintenance_interval_months"]))
    except (KeyError, ValueError):
        return 12


def get_car_or_404(car_id: int) -> dict:
    car = db.get_car(car_id)
    if not car:
        raise HTTPException(status_code=404, detail="Car not found")
    return car


# ---------- pages ----------

@app.get("/")
def index():
    return RedirectResponse("/fleet", status_code=303)


@app.get("/fleet")
def fleet(request: Request):
    months = interval_months()
    cars = db.list_cars()
    for car in cars:
        car["next_maintenance"] = next_maintenance(car, months)
    return render(request, "fleet.html", active="fleet", fleet=cars)


@app.get("/cars/new")
def new_car(request: Request):
    return render(request, "add_car.html", active="add", form={}, errors={})


@app.post("/cars")
def create_car(
    request: Request,
    name: str = Form(""),
    make: str = Form(""),
    model: str = Form(""),
    license_plate: str = Form(""),
    photo: UploadFile | None = File(None),
):
    form = {"name": name, "make": make, "model": model, "license_plate": license_plate}
    if not clean(name):
        return render(request, "add_car.html", active="add", form=form,
                      errors={"name": "Car name is required."}, status_code=422)
    data = read_upload(photo)
    car_id = db.create_car(clean(name), clean(make), clean(model), clean(license_plate))
    if data:
        try:
            db.update_car(car_id, photo=save_photo(car_id, data))
        except PhotoError as exc:
            return car_page(request, db.get_car(car_id), errors={"photo": str(exc)}, created=True,
                            status_code=422)
    return RedirectResponse(f"/cars/{car_id}?created=1", status_code=303)


def read_upload(upload: UploadFile | None) -> bytes:
    """Read an optional uploaded file (sync endpoints run in a worker thread)."""
    if upload is None or not upload.filename:
        return b""
    return upload.file.read(MAX_READ)


MAX_READ = 25 * 1024 * 1024 + 1


def car_page(request: Request, car: dict, errors: dict | None = None, saved: bool = False,
             created: bool = False, status_code: int = 200):
    months = interval_months()
    reminders = build_reminders(car, months)
    return render(
        request,
        "car.html",
        status_code=status_code,
        active=f"car-{car['id']}",
        car=car,
        errors=errors or {},
        saved=saved,
        created=created,
        next_maintenance=next_maintenance(car, months),
        interval_months=months,
        ready=reminders_ready(car),
        reminders=[{"r": r, "google": google_calendar_url(r)} for r in reminders],
    )


@app.get("/cars/{car_id}")
def show_car(request: Request, car_id: int, saved: int = 0, created: int = 0):
    return car_page(request, get_car_or_404(car_id), saved=bool(saved), created=bool(created))


@app.post("/cars/{car_id}")
def update_car(
    request: Request,
    car_id: int,
    name: str = Form(""),
    make: str = Form(""),
    model: str = Form(""),
    license_plate: str = Form(""),
    odometer: str = Form(""),
    last_maintenance: str = Form(""),
    insurance_valid_until: str = Form(""),
    has_vignette: str = Form("no"),
    vignette_valid_until: str = Form(""),
):
    car = get_car_or_404(car_id)
    errors: dict[str, str] = {}
    vignette = has_vignette == "yes"

    fields = {
        "name": clean(name),
        "make": clean(make),
        "model": clean(model),
        "license_plate": clean(license_plate),
        "has_vignette": 1 if vignette else 0,
    }

    if not fields["name"]:
        errors["name"] = "Car name is required."

    odo = clean(odometer)
    if odo is None:
        fields["odometer"] = None
    else:
        try:
            fields["odometer"] = int(odo.replace(" ", "").replace(",", ""))
            if fields["odometer"] < 0:
                raise ValueError
        except ValueError:
            errors["odometer"] = "Odometer must be a whole number (0 or more)."

    for key, raw in (
        ("last_maintenance", last_maintenance),
        ("insurance_valid_until", insurance_valid_until),
        ("vignette_valid_until", vignette_valid_until if vignette else ""),
    ):
        value = clean(raw)
        parsed = parse_date(value)
        if value and not parsed:
            errors[key] = "Enter a valid date (DD-MM-YYYY)."
            fields[key] = value
        else:
            fields[key] = parsed.isoformat() if parsed else None

    if errors:
        # Show what the user typed, alongside the errors.
        draft = {**car, **fields, "odometer": odo}
        return car_page(request, draft, errors=errors, status_code=422)

    db.update_car(car_id, **fields)
    return RedirectResponse(f"/cars/{car_id}?saved=1", status_code=303)


@app.post("/cars/{car_id}/photo")
def upload_photo(request: Request, car_id: int, photo: UploadFile | None = File(None)):
    car = get_car_or_404(car_id)
    try:
        name = save_photo(car_id, read_upload(photo))
    except PhotoError as exc:
        return car_page(request, car, errors={"photo": str(exc)}, status_code=422)
    old = car.get("photo")
    db.update_car(car_id, photo=name)
    delete_photo(old)
    return RedirectResponse(f"/cars/{car_id}?saved=1", status_code=303)


@app.post("/cars/{car_id}/photo/delete")
def remove_photo(car_id: int):
    car = get_car_or_404(car_id)
    db.update_car(car_id, photo=None)
    delete_photo(car.get("photo"))
    return RedirectResponse(f"/cars/{car_id}?saved=1", status_code=303)


@app.get("/photos/{name}")
def get_photo(name: str):
    path = photo_path(name)
    if not path:
        raise HTTPException(status_code=404)
    # File names change on every upload, so they can be cached forever.
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.post("/cars/{car_id}/delete")
def delete_car(car_id: int):
    car = get_car_or_404(car_id)
    db.delete_car(car_id)
    delete_photo(car.get("photo"))
    return RedirectResponse("/fleet", status_code=303)


@app.get("/cars/{car_id}/reminders.ics")
def car_ics(car_id: int):
    car = get_car_or_404(car_id)
    reminders = build_reminders(car, interval_months())
    if not reminders:
        raise HTTPException(status_code=404, detail="No dates to remind about yet")
    safe_name = "".join(c if c.isalnum() else "-" for c in car["name"]).strip("-") or "car"
    return Response(
        build_ics(car, reminders),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}-reminders.ics"'},
    )


@app.get("/settings")
def settings_page(request: Request, saved: int = 0):
    return render(request, "settings.html", active="settings", saved=bool(saved))


@app.post("/settings")
def save_settings(theme: str = Form("light"), maintenance_interval_months: str = Form("12")):
    if theme in ("light", "dark"):
        db.set_setting("theme", theme)
    try:
        months = int(maintenance_interval_months)
        if 1 <= months <= 120:
            db.set_setting("maintenance_interval_months", str(months))
    except ValueError:
        pass
    return RedirectResponse("/settings?saved=1", status_code=303)


@app.get("/export.csv")
def export_csv():
    months = interval_months()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "id", "name", "make", "model", "license_plate", "odometer",
        "last_maintenance", "next_maintenance", "insurance_valid_until",
        "vignette", "vignette_valid_until", "created_at",
    ])
    for car in db.list_cars():
        nxt = next_maintenance(car, months)
        writer.writerow([
            car["id"], car["name"], car["make"] or "", car["model"] or "", car["license_plate"] or "",
            "" if car["odometer"] is None else car["odometer"],
            car["last_maintenance"] or "", nxt.isoformat() if nxt else "",
            car["insurance_valid_until"] or "",
            "yes" if car["has_vignette"] else "no", car["vignette_valid_until"] or "",
            car["created_at"],
        ])
    filename = f"car-maintenance-{date.today().isoformat()}.csv"
    # BOM so Excel opens UTF-8 (e.g. Cyrillic names) correctly.
    return Response(
        "\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------- PWA + health ----------

@app.get("/sw.js")
def service_worker():
    # Served from the root so its scope covers the whole app.
    return FileResponse(BASE_DIR / "static" / "sw.js", media_type="application/javascript")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(BASE_DIR / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok")
