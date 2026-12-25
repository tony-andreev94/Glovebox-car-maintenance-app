import csv
import io
import json
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db
from . import importer
from .photos import PhotoError, delete_photo, photo_path, save_photo
from .reminders import (
    build_ics,
    build_reminders,
    google_calendar_url,
    next_maintenance,
    next_maintenance_km,
    parse_date,
    reminders_ready,
    show_date,
)

BASE_DIR = Path(__file__).resolve().parent



@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Glovebox", docs_url=None, redoc_url=None, lifespan=lifespan)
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
        return {"days": days, "status": "expired", "text": f"просрочено с {plural_days(-days)}"}
    if days == 0:
        return {"days": 0, "status": "soon", "text": "днес"}
    status = "soon" if days <= SOON_DAYS else "ok"
    return {"days": days, "status": status, "text": f"след {plural_days(days)}"}


def plural_days(n: int) -> str:
    return f"{n} ден" if n == 1 else f"{n} дни"


def format_money(value: float | None) -> str:
    if value is None:
        return "—"
    text = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} €"


def format_km(value: int | None) -> str:
    return "—" if value is None else f"{value:,}".replace(",", " ") + " км"


def date_value(value: str | None) -> str:
    """Value for a date input: DD-MM-YYYY if it parses, otherwise what the user typed."""
    d = parse_date(value)
    return show_date(d) if d else (value or "")


templates.env.filters["fdate"] = format_date
templates.env.filters["dval"] = date_value
templates.env.filters["money"] = format_money
templates.env.filters["km"] = format_km
RECORD_KINDS = {"service": "Обслужване", "repair": "Ремонт", "other": "Друго"}
templates.env.globals["RECORD_KINDS"] = RECORD_KINDS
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


KM_SOON = 1000


def interval_km() -> int:
    try:
        return max(1, int(db.get_settings()["maintenance_interval_km"]))
    except (KeyError, ValueError):
        return 10000


def km_status(car: dict, km: int) -> dict | None:
    """Kilometres left until the next maintenance, coloured like the date badges."""
    due = next_maintenance_km(car, km)
    if due is None:
        return None
    current = car.get("odometer")
    if current is None:
        return {"due": due, "status": "ok", "text": f"при {format_km(due)}"}
    left = due - current
    if left < 0:
        return {"due": due, "status": "expired", "text": f"просрочено с {format_km(-left)}"}
    return {"due": due, "status": "soon" if left <= KM_SOON else "ok", "text": f"остават {format_km(left)}"}


def parse_km(raw: str | None) -> int | None:
    """Parse a kilometre value like "125 000". Raises ValueError for anything else."""
    value = clean(raw)
    if value is None:
        return None
    number = int(value.replace(" ", "").replace(",", "").replace(".", ""))
    if number < 0:
        raise ValueError
    return number


def interval_months() -> int:
    try:
        return max(1, int(db.get_settings()["maintenance_interval_months"]))
    except (KeyError, ValueError):
        return 12


def get_car_or_404(car_id: int) -> dict:
    car = db.get_car(car_id)
    if not car:
        raise HTTPException(status_code=404, detail="Автомобилът не е намерен")
    return car


# ---------- pages ----------

@app.get("/")
def index():
    return RedirectResponse("/fleet", status_code=303)


@app.get("/fleet")
def fleet(request: Request):
    months = interval_months()
    cars = db.list_cars()
    km = interval_km()
    for car in cars:
        car["next_maintenance"] = next_maintenance(car, months)
        car["km_status"] = km_status(car, km)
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
                      errors={"name": "Името на автомобила е задължително."}, status_code=422)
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
    km = interval_km()
    reminders = build_reminders(car, months, km)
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
        interval_km=km,
        km_status=km_status(car, km),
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
    name: str | None = Form(None),
    make: str | None = Form(None),
    model: str | None = Form(None),
    license_plate: str | None = Form(None),
    odometer: str = Form(""),
    last_maintenance: str = Form(""),
    last_maintenance_odometer: str = Form(""),
    insurance_valid_until: str = Form(""),
    has_vignette: str = Form("no"),
    vignette_valid_until: str = Form(""),
):
    car = get_car_or_404(car_id)
    errors: dict[str, str] = {}
    vignette = has_vignette == "yes"

    # The name/make/model/plate live on the edit page; keep them when this form doesn't send them.
    fields = {
        "name": clean(name) if name is not None else car["name"],
        "make": clean(make) if make is not None else car["make"],
        "model": clean(model) if model is not None else car["model"],
        "license_plate": clean(license_plate) if license_plate is not None else car["license_plate"],
        "has_vignette": 1 if vignette else 0,
    }

    if not fields["name"]:
        errors["name"] = "Името на автомобила е задължително."

    odo = clean(odometer)
    for key, raw in (("odometer", odometer), ("last_maintenance_odometer", last_maintenance_odometer)):
        try:
            fields[key] = parse_km(raw)
        except ValueError:
            errors[key] = "Километражът трябва да е цяло число (0 или повече)."

    for key, raw in (
        ("last_maintenance", last_maintenance),
        ("insurance_valid_until", insurance_valid_until),
        ("vignette_valid_until", vignette_valid_until if vignette else ""),
    ):
        value = clean(raw)
        parsed = parse_date(value)
        if value and not parsed:
            errors[key] = "Въведете валидна дата (ДД-ММ-ГГГГ)."
            fields[key] = value
        else:
            fields[key] = parsed.isoformat() if parsed else None

    if errors:
        # Show what the user typed, alongside the errors.
        draft = {**car, **fields, "odometer": odo,
                 "last_maintenance_odometer": clean(last_maintenance_odometer)}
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


@app.get("/cars/{car_id}/edit")
def edit_car_page(request: Request, car_id: int):
    car = get_car_or_404(car_id)
    return render(request, "edit_car.html", active=f"car-{car_id}", car=car, form=car, errors={})


@app.post("/cars/{car_id}/edit")
def edit_car(
    request: Request, car_id: int,
    name: str = Form(""), make: str = Form(""), model: str = Form(""), license_plate: str = Form(""),
    photo: UploadFile | None = File(None),
):
    car = get_car_or_404(car_id)
    form = {"name": name, "make": make, "model": model, "license_plate": license_plate}
    errors: dict[str, str] = {}
    if not clean(name):
        errors["name"] = "Името на автомобила е задължително."
    data = read_upload(photo)
    new_photo = None
    if data and not errors:
        try:
            new_photo = save_photo(car_id, data)
        except PhotoError as exc:
            errors["photo"] = str(exc)
    if errors:
        return render(request, "edit_car.html", active=f"car-{car_id}", car=car, form=form, errors=errors,
                      status_code=422)
    db.update_car(car_id, name=clean(name), make=clean(make), model=clean(model),
                  license_plate=clean(license_plate))
    if new_photo:
        db.update_car(car_id, photo=new_photo)
        delete_photo(car.get("photo"))
    return RedirectResponse(f"/cars/{car_id}?saved=1", status_code=303)


@app.post("/cars/{car_id}/delete")
def delete_car(car_id: int):
    car = get_car_or_404(car_id)
    db.delete_car(car_id)
    delete_photo(car.get("photo"))
    return RedirectResponse("/fleet", status_code=303)


@app.get("/cars/{car_id}/reminders.ics")
def car_ics(car_id: int):
    car = get_car_or_404(car_id)
    reminders = build_reminders(car, interval_months(), interval_km())
    if not reminders:
        raise HTTPException(status_code=404, detail="Все още няма дати за напомняне")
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
def save_settings(theme: str = Form("light"), maintenance_interval_months: str = Form("12"),
                  maintenance_interval_km: str = Form("")):
    if theme in ("light", "dark"):
        db.set_setting("theme", theme)
    try:
        months = int(maintenance_interval_months)
        if 1 <= months <= 120:
            db.set_setting("maintenance_interval_months", str(months))
    except ValueError:
        pass
    try:
        km = parse_km(maintenance_interval_km)
        # Left empty: back to the default of 10 000 km.
        db.set_setting("maintenance_interval_km", str(km if km and km <= 1_000_000 else 10000))
    except ValueError:
        pass
    return RedirectResponse("/settings?saved=1", status_code=303)


@app.post("/settings/theme")
def save_theme(theme: str = Form("")):
    """Called by the theme switch, so the choice is stored right away."""
    if theme not in ("light", "dark"):
        raise HTTPException(status_code=400)
    db.set_setting("theme", theme)
    return Response(status_code=204)


@app.get("/export.csv")
def export_csv():
    months = interval_months()
    km = interval_km()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "id", "name", "make", "model", "license_plate", "odometer",
        "last_maintenance", "last_maintenance_odometer", "next_maintenance", "next_maintenance_km",
        "insurance_valid_until",
        "vignette", "vignette_valid_until", "created_at",
    ])
    for car in db.list_cars():
        nxt = next_maintenance(car, months)
        writer.writerow([
            car["id"], car["name"], car["make"] or "", car["model"] or "", car["license_plate"] or "",
            "" if car["odometer"] is None else car["odometer"],
            car["last_maintenance"] or "",
            "" if car["last_maintenance_odometer"] is None else car["last_maintenance_odometer"],
            nxt.isoformat() if nxt else "",
            next_maintenance_km(car, km) or "",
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


# ---------- service & repair log ----------

def parse_record_form(kind: str, date_: str, odometer: str, description: str, cost: str,
                      workshop: str) -> tuple[dict, dict]:
    """Validate the service/repair form. Returns (fields, errors)."""
    errors: dict[str, str] = {}
    form = {"kind": kind, "date": date_, "odometer": odometer, "description": description,
            "cost": cost, "workshop": workshop}
    fields: dict = {"kind": kind if kind in RECORD_KINDS else "service",
                    "description": clean(description), "workshop": clean(workshop)}

    parsed = parse_date(clean(date_))
    if not parsed:
        errors["date"] = "Въведете валидна дата (ДД-ММ-ГГГГ)."
    fields["date"] = parsed.isoformat() if parsed else None

    if not fields["description"]:
        errors["description"] = "Опишете какво е направено."

    odo = clean(odometer)
    fields["odometer"] = None
    if odo:
        try:
            fields["odometer"] = int(odo.replace(" ", "").replace(",", ""))
            if fields["odometer"] < 0:
                raise ValueError
        except ValueError:
            errors["odometer"] = "Километражът трябва да е цяло число (0 или повече)."

    price = clean(cost)
    fields["cost"] = None
    if price:
        try:
            fields["cost"] = round(float(price.replace(" ", "").replace("€", "").replace(",", ".")), 2)
            if fields["cost"] < 0:
                raise ValueError
        except ValueError:
            errors["cost"] = "Цената трябва да е число, напр. 120,50."
    return fields, {**errors, "_form": form} if errors else {}


def sync_car_from_record(car: dict, fields: dict) -> None:
    """A newer service moves the car's last maintenance (date and km) forward; a higher reading updates the odometer."""
    updates = {}
    if fields["kind"] == "service" and fields["date"] and fields["date"] >= (car.get("last_maintenance") or ""):
        updates["last_maintenance"] = fields["date"]
        if fields["odometer"] is not None:
            updates["last_maintenance_odometer"] = fields["odometer"]
    if fields["odometer"] is not None and fields["odometer"] > (car.get("odometer") or -1):
        updates["odometer"] = fields["odometer"]
    if updates:
        db.update_car(car["id"], **updates)


def service_page(request: Request, car: dict, form: dict | None = None, errors: dict | None = None,
                 editing: dict | None = None, saved: bool = False, imported: dict | None = None,
                 status_code: int = 200):
    records = db.list_records(car["id"])  # newest first
    total = sum(r["cost"] or 0 for r in records)
    years: list[dict] = []
    for r in records:
        year = r["date"][:4]
        if not years or years[-1]["year"] != year:
            years.append({"year": year, "records": [], "total": 0.0})
        years[-1]["records"].append(r)
        years[-1]["total"] += r["cost"] or 0
    default_form = {"kind": "service", "date": show_date(date.today()), "odometer": "", "description": "",
                    "cost": "", "workshop": ""}
    return render(
        request, "service.html", status_code=status_code,
        active=f"service-{car['id']}", car=car, records=records, years=years, total=total,
        form=form or default_form, errors=errors or {}, editing=editing, saved=saved, imported=imported,
    )


@app.get("/cars/{car_id}/service")
def service_log(request: Request, car_id: int, saved: int = 0, imported: int | None = None, duplicates: int = 0):
    result = {"count": imported, "duplicates": duplicates} if imported is not None else None
    return service_page(request, get_car_or_404(car_id), saved=bool(saved), imported=result)


@app.post("/cars/{car_id}/service")
def add_record(
    request: Request, car_id: int,
    kind: str = Form("service"), date_: str = Form("", alias="date"), odometer: str = Form(""),
    description: str = Form(""), cost: str = Form(""), workshop: str = Form(""),
):
    car = get_car_or_404(car_id)
    fields, errors = parse_record_form(kind, date_, odometer, description, cost, workshop)
    if errors:
        return service_page(request, car, form=errors.pop("_form"), errors=errors, status_code=422)
    db.create_record(car_id, **fields)
    sync_car_from_record(car, fields)
    return RedirectResponse(f"/cars/{car_id}/service?saved=1", status_code=303)


@app.get("/cars/{car_id}/service/import")
def import_page(request: Request, car_id: int):
    car = get_car_or_404(car_id)
    return render(request, "import.html", active=f"service-{car_id}", car=car, step="upload", errors={})


@app.post("/cars/{car_id}/service/import")
def import_upload(request: Request, car_id: int, file: UploadFile | None = File(None)):
    car = get_car_or_404(car_id)
    try:
        rows = importer.read_rows(file.filename if file else "", read_upload(file))
    except importer.SheetError as exc:
        return render(request, "import.html", active=f"service-{car_id}", car=car, step="upload",
                      errors={"file": str(exc)}, status_code=422)
    return import_mapping_page(request, car, rows, importer.guess_mapping(rows[0]), "service", "eur",
                               filename=file.filename)


def import_mapping_page(request: Request, car: dict, rows: list[list[str]], mapping: dict, default_kind: str,
                        currency: str, filename: str = "", error: str = "", status_code: int = 200):
    records, problems = importer.build_records(rows, mapping, default_kind, currency)
    return render(
        request, "import.html", status_code=status_code, active=f"service-{car['id']}", car=car,
        step="map", rows=rows, rows_json=json.dumps(rows, ensure_ascii=False), headers=rows[0],
        mapping=mapping, fields=importer.FIELDS, default_kind=default_kind, currency=currency,
        preview=records[:10], record_count=len(records), problems=problems, filename=filename,
        error=error, errors={},
    )


@app.post("/cars/{car_id}/service/import/confirm")
async def import_confirm(request: Request, car_id: int):
    car = get_car_or_404(car_id)
    form = await request.form()
    try:
        rows = json.loads(form.get("rows_json") or "[]")
        assert isinstance(rows, list) and all(isinstance(r, list) for r in rows) and len(rows) >= 2
        rows = [[str(c) for c in r] for r in rows][: importer.MAX_ROWS + 1]
    except (ValueError, AssertionError):
        return RedirectResponse(f"/cars/{car_id}/service/import", status_code=303)

    mapping: dict[str, int | None] = {}
    for field in importer.FIELDS:
        value = form.get(f"col_{field}", "")
        mapping[field] = int(value) if str(value).isdigit() and int(value) < len(rows[0]) else None
    default_kind = form.get("default_kind") if form.get("default_kind") in RECORD_KINDS else "service"
    currency = form.get("currency") if form.get("currency") in ("eur", "bgn") else "eur"

    if form.get("action") != "import":  # "Обнови прегледа": re-render with the new choices
        return import_mapping_page(request, car, rows, mapping, default_kind, currency,
                                   filename=form.get("filename", ""))
    if mapping["date"] is None:
        return import_mapping_page(request, car, rows, mapping, default_kind, currency,
                                   filename=form.get("filename", ""),
                                   error="Изберете коя колона съдържа датата.", status_code=422)

    records, _ = importer.build_records(rows, mapping, default_kind, currency)
    existing = {(r["date"], r["description"], r["cost"]) for r in db.list_records(car_id)}
    imported = skipped = 0
    for rec in records:
        key = (rec["date"], rec["description"], rec["cost"])
        if key in existing:
            skipped += 1
            continue
        existing.add(key)
        db.create_record(car_id, **rec)
        sync_car_from_record(db.get_car(car_id), rec)
        imported += 1
    return RedirectResponse(f"/cars/{car_id}/service?imported={imported}&duplicates={skipped}", status_code=303)


@app.get("/service-template.csv")
def service_template():
    sample = "Дата;Вид;Километраж;Какво е направено;Цена;Сервиз\r\n15-03-2026;Обслужване;125000;Смяна на масло и филтри;120,50;Сервиз Иванов\r\n"
    return Response("\ufeff" + sample, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="service-import-template.csv"'})


@app.get("/cars/{car_id}/service/{record_id}")
def edit_record_page(request: Request, car_id: int, record_id: int):
    car = get_car_or_404(car_id)
    record = db.get_record(car_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Записът не е намерен")
    form = {**record, "date": date_value(record["date"]),
            "odometer": "" if record["odometer"] is None else record["odometer"],
            "cost": "" if record["cost"] is None else f"{record['cost']:.2f}".replace(".", ","),
            "workshop": record["workshop"] or ""}
    return service_page(request, car, form=form, editing=record)


@app.post("/cars/{car_id}/service/{record_id}")
def update_record(
    request: Request, car_id: int, record_id: int,
    kind: str = Form("service"), date_: str = Form("", alias="date"), odometer: str = Form(""),
    description: str = Form(""), cost: str = Form(""), workshop: str = Form(""),
):
    car = get_car_or_404(car_id)
    record = db.get_record(car_id, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Записът не е намерен")
    fields, errors = parse_record_form(kind, date_, odometer, description, cost, workshop)
    if errors:
        return service_page(request, car, form=errors.pop("_form"), errors=errors, editing=record,
                            status_code=422)
    db.update_record(car_id, record_id, **fields)
    sync_car_from_record(car, fields)
    return RedirectResponse(f"/cars/{car_id}/service?saved=1", status_code=303)


@app.post("/cars/{car_id}/service/{record_id}/delete")
def delete_record(car_id: int, record_id: int):
    get_car_or_404(car_id)
    db.delete_record(car_id, record_id)
    return RedirectResponse(f"/cars/{car_id}/service", status_code=303)


@app.get("/export-service.csv")
def export_service_csv():
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["car", "license_plate", "type", "date", "odometer", "description", "cost_eur", "workshop"])
    for r in db.list_all_records():
        writer.writerow([
            r["car_name"], r["car_plate"] or "", r["kind"] if r["kind"] in RECORD_KINDS else "service",
            r["date"], "" if r["odometer"] is None else r["odometer"], r["description"],
            "" if r["cost"] is None else f"{r['cost']:.2f}", r["workshop"] or "",
        ])
    filename = f"service-history-{date.today().isoformat()}.csv"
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
