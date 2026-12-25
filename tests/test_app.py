import csv
import io
import importlib
from datetime import date

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app import db, main
    importlib.reload(db)
    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


def add_car(client, **data):
    data = {"name": "Family car", "make": "Toyota", "model": "Corolla", "license_plate": "CA1234AB", **data}
    r = client.post("/cars", data=data, follow_redirects=False)
    assert r.status_code == 303
    return int(r.headers["location"].split("/")[2].split("?")[0])


def test_add_car_requires_name(client):
    r = client.post("/cars", data={"name": "  "})
    assert r.status_code == 422
    assert "Името на автомобила е задължително" in r.text


def test_add_car_and_see_it_in_fleet(client):
    car_id = add_car(client)
    r = client.get("/fleet")
    assert "Family car" in r.text
    assert f'href="/cars/{car_id}"' in r.text  # sidebar + fleet card


def test_update_details_and_reminders(client):
    car_id = add_car(client)
    page = client.get(f"/cars/{car_id}").text
    assert "Добави напомняния в календара" in page and "disabled" in page

    r = client.post(f"/cars/{car_id}", data={
        "name": "Family car", "odometer": "125000", "last_maintenance": "2026-03-15",
        "insurance_valid_until": "2027-01-31", "has_vignette": "yes", "vignette_valid_until": "2027-06-30",
    }, follow_redirects=False)
    assert r.status_code == 303

    page = client.get(f"/cars/{car_id}").text
    assert "calendar.google.com" in page
    assert f"/cars/{car_id}/reminders.ics" in page

    ics = client.get(f"/cars/{car_id}/reminders.ics")
    assert ics.headers["content-type"].startswith("text/calendar")
    body = ics.text
    assert body.count("BEGIN:VEVENT") == 3
    assert "DTSTART;VALUE=DATE:20270131" in body   # insurance
    assert "DTSTART;VALUE=DATE:20270630" in body   # vignette
    assert "DTSTART;VALUE=DATE:20270315" in body   # maintenance = last + 12 months
    assert "BEGIN:VALARM" in body


def test_no_vignette_clears_date(client):
    car_id = add_car(client)
    client.post(f"/cars/{car_id}", data={
        "name": "Family car", "last_maintenance": "2026-03-15", "insurance_valid_until": "2027-01-31",
        "has_vignette": "no", "vignette_valid_until": "2027-06-30",
    })
    page = client.get(f"/cars/{car_id}").text
    assert 'name="vignette_valid_until" type="text" class="datepicker" autocomplete="off" placeholder="ДД-ММ-ГГГГ" value=""' in page
    assert client.get(f"/cars/{car_id}/reminders.ics").text.count("BEGIN:VEVENT") == 2


def test_invalid_odometer(client):
    car_id = add_car(client)
    r = client.post(f"/cars/{car_id}", data={"name": "Family car", "odometer": "abc"})
    assert r.status_code == 422
    assert "цяло число" in r.text


def test_settings_and_csv_export(client):
    add_car(client)
    client.post("/settings", data={"theme": "dark", "maintenance_interval_months": "6"})
    assert 'data-theme="dark"' in client.get("/fleet").text

    r = client.get("/export.csv")
    assert r.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    assert rows[0]["name"] == "Family car"
    assert rows[0]["vignette"] == "no"


def test_delete_car(client):
    car_id = add_car(client)
    client.post(f"/cars/{car_id}/delete")
    assert client.get(f"/cars/{car_id}").status_code == 404


def test_add_months_end_of_month():
    from app.reminders import add_months
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2024, 2, 29), 12) == date(2025, 2, 28)


def test_dates_accept_and_show_dd_mm_yyyy(client):
    car_id = add_car(client)
    client.post(f"/cars/{car_id}", data={
        "name": "Family car", "last_maintenance": "15-03-2026", "insurance_valid_until": "2027-01-31",
        "has_vignette": "no",
    })
    page = client.get(f"/cars/{car_id}").text
    assert 'value="15-03-2026"' in page
    assert 'value="31-01-2027"' in page
    assert "15-03-2027" in page  # next maintenance shown as DD-MM-YYYY
    # Stored as ISO, so the CSV and calendar files stay sortable/standard.
    rows = list(csv.DictReader(io.StringIO(client.get("/export.csv").text.lstrip("\ufeff"))))
    assert rows[0]["last_maintenance"] == "2026-03-15"

    r = client.post(f"/cars/{car_id}", data={"name": "Family car", "last_maintenance": "31-02-2026"})
    assert r.status_code == 422 and "ДД-ММ-ГГГГ" in r.text


def make_image(fmt="PNG", size=(3000, 2000)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, fmt)
    return buf.getvalue()


def test_photo_upload_replace_and_remove(client, tmp_path):
    car_id = add_car(client)
    r = client.post(f"/cars/{car_id}/photo", files={"photo": ("car.png", make_image(), "image/png")},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get(f"/cars/{car_id}").text
    import re
    first = re.search(r'/photos/(car-\d+-[0-9a-f]{8}\.jpg)', page).group(1)
    img = client.get(f"/photos/{first}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    from PIL import Image
    assert max(Image.open(io.BytesIO(img.content)).size) == 1600  # resized

    client.post(f"/cars/{car_id}/photo", files={"photo": ("car.jpg", make_image("JPEG"), "image/jpeg")})
    second = re.search(r'/photos/(car-\d+-[0-9a-f]{8}\.jpg)', client.get(f"/cars/{car_id}").text).group(1)
    assert second != first
    assert client.get(f"/photos/{first}").status_code == 404  # old file cleaned up

    client.post(f"/cars/{car_id}/photo/delete")
    assert "/photos/" not in client.get(f"/cars/{car_id}").text
    assert client.get(f"/photos/{second}").status_code == 404


def test_photo_rejects_non_images_and_bad_names(client):
    car_id = add_car(client)
    r = client.post(f"/cars/{car_id}/photo", files={"photo": ("x.txt", b"hello", "text/plain")})
    assert r.status_code == 422 and "поддържано изображение" in r.text
    assert client.get("/photos/..%2Fcar-maintenance.db").status_code == 404


def test_add_car_with_photo(client):
    r = client.post("/cars", data={"name": "Van"}, files={"photo": ("v.png", make_image(size=(400, 300)), "image/png")},
                    follow_redirects=False)
    assert r.status_code == 303
    assert "/photos/car-" in client.get("/fleet").text


def test_old_database_gets_photo_column(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    conn = sqlite3.connect(tmp_path / "car-maintenance.db")
    conn.execute("CREATE TABLE cars (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, make TEXT, model TEXT, "
                 "license_plate TEXT, odometer INTEGER, last_maintenance TEXT, insurance_valid_until TEXT, "
                 "has_vignette INTEGER NOT NULL DEFAULT 0, vignette_valid_until TEXT, "
                 "created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute("INSERT INTO cars (name) VALUES ('Old car')")
    conn.commit(); conn.close()
    from app import db
    importlib.reload(db)
    db.init_db()
    assert db.get_car(1)["photo"] is None


def test_service_log_add_edit_delete(client):
    car_id = add_car(client)
    client.post(f"/cars/{car_id}", data={"name": "Family car", "license_plate": "CA1234AB", "odometer": "100000",
                                         "last_maintenance": "01-01-2026", "has_vignette": "no"})
    page = client.get(f"/cars/{car_id}/service").text
    assert "Обслужване/Ремонт" in page and "Все още няма записи" in page

    r = client.post(f"/cars/{car_id}/service", data={
        "kind": "service", "date": "10-06-2026", "odometer": "110 500",
        "description": "Смяна на масло и филтри", "cost": "120,50", "workshop": "Сервиз Иванов",
    }, follow_redirects=False)
    assert r.status_code == 303
    client.post(f"/cars/{car_id}/service", data={
        "kind": "repair", "date": "01-08-2026", "description": "Нов акумулатор", "cost": "200",
    })
    page = client.get(f"/cars/{car_id}/service").text
    assert "Смяна на масло и филтри" in page and "Нов акумулатор" in page
    assert "110 500 км" in page
    assert "320,50 €" in page  # total

    # The service moved "last maintenance" and the odometer forward; the repair did not.
    from app import db
    car = db.get_car(car_id)
    assert car["last_maintenance"] == "2026-06-10"
    assert car["odometer"] == 110500

    rec = db.list_records(car_id)[0]  # newest first: the repair
    assert rec["kind"] == "repair"
    assert 'value="200,00"' in client.get(f"/cars/{car_id}/service/{rec['id']}").text
    client.post(f"/cars/{car_id}/service/{rec['id']}", data={
        "kind": "repair", "date": "02-08-2026", "description": "Нов акумулатор Varta", "cost": "210",
    })
    assert "Нов акумулатор Varta" in client.get(f"/cars/{car_id}/service").text

    client.post(f"/cars/{car_id}/service/{rec['id']}/delete")
    assert "Нов акумулатор" not in client.get(f"/cars/{car_id}/service").text

    rows = list(csv.DictReader(io.StringIO(client.get("/export-service.csv").text.lstrip("\ufeff"))))
    assert rows == [{"car": "Family car", "license_plate": "CA1234AB", "type": "service", "date": "2026-06-10",
                     "odometer": "110500", "description": "Смяна на масло и филтри", "cost_eur": "120.50",
                     "workshop": "Сервиз Иванов"}]


def test_service_log_validation(client):
    car_id = add_car(client)
    r = client.post(f"/cars/{car_id}/service", data={"kind": "service", "date": "nope", "description": "",
                                                      "cost": "abc"})
    assert r.status_code == 422
    assert "валидна дата" in r.text and "Опишете какво е направено" in r.text and "Цената трябва" in r.text


def test_sidebar_has_service_subpage_and_delete_car_removes_records(client):
    car_id = add_car(client)
    client.post(f"/cars/{car_id}/service", data={"kind": "service", "date": "10-06-2026", "description": "x"})
    assert f'href="/cars/{car_id}/service"' in client.get("/fleet").text
    client.post(f"/cars/{car_id}/delete")
    from app import db
    assert db.list_all_records() == []


def test_km_interval_default_setting_and_status(client):
    from app import db
    assert db.get_settings()["maintenance_interval_km"] == "10000"

    car_id = add_car(client)
    client.post(f"/cars/{car_id}", data={"name": "Family car", "odometer": "129500",
                                         "last_maintenance": "15-03-2026", "last_maintenance_odometer": "120000",
                                         "insurance_valid_until": "10-01-2027", "has_vignette": "no"})
    page = client.get(f"/cars/{car_id}").text
    assert "или при 130 000 км" in page and "остават 500 км" in page
    assert 'class="pill soon">остават 500 км' in client.get("/fleet").text

    client.post("/settings", data={"theme": "light", "maintenance_interval_months": "12",
                                   "maintenance_interval_km": "15000"})
    assert "остават 5 500 км" in client.get(f"/cars/{car_id}").text
    assert "135000" in client.get(f"/cars/{car_id}/reminders.ics").text

    # Empty field falls back to the default.
    client.post("/settings", data={"theme": "light", "maintenance_interval_months": "12",
                                   "maintenance_interval_km": ""})
    assert db.get_settings()["maintenance_interval_km"] == "10000"

    client.post(f"/cars/{car_id}", data={"name": "Family car", "odometer": "131000",
                                         "last_maintenance_odometer": "120000", "has_vignette": "no"})
    assert "просрочено с 1 000 км" in client.get(f"/cars/{car_id}").text


def test_service_record_sets_last_maintenance_km(client):
    from app import db
    car_id = add_car(client)
    client.post(f"/cars/{car_id}/service", data={"kind": "service", "date": "10-06-2026", "odometer": "110000",
                                                  "description": "Масло"})
    car = db.get_car(car_id)
    assert car["last_maintenance_odometer"] == 110000 and car["last_maintenance"] == "2026-06-10"
    # A repair does not count as maintenance.
    client.post(f"/cars/{car_id}/service", data={"kind": "repair", "date": "10-07-2026", "odometer": "112000",
                                                  "description": "Гума"})
    car = db.get_car(car_id)
    assert car["last_maintenance_odometer"] == 110000 and car["odometer"] == 112000


def test_service_history_grouped_by_year(client):
    car_id = add_car(client)
    for d, kind, cost in (("10-02-2025", "service", "100"), ("10-06-2026", "service", "120,50"),
                          ("01-08-2026", "repair", "200")):
        client.post(f"/cars/{car_id}/service", data={"kind": kind, "date": d, "description": "x", "cost": cost})
    page = client.get(f"/cars/{car_id}/service").text
    assert page.index(">2026 <") < page.index(">2025 <")  # newest year first
    assert "320,50 €" in page and "100,00 €" in page and "420,50 €" in page
    assert 'class="pill kind-repair">Ремонт' in page


def make_xlsx(rows):
    from openpyxl import Workbook
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_xlsx_with_mapping_preview_and_leva(client):
    from datetime import datetime
    from app import db
    car_id = add_car(client)
    data = make_xlsx([
        ["Дата", "Пробег", "Описание", "Сума (лв)", "Сервиз", "Тип"],
        [datetime(2024, 5, 10), 150000, "Смяна на масло", 195.583, "Сервиз А", "обслужване"],
        [datetime(2025, 2, 1), 160000, "Ремонт съединител", "1 955,83", None, "ремонт"],
        [None, None, "ред без дата", 10, None, None],
    ])
    r = client.post(f"/cars/{car_id}/service/import",
                    files={"file": ("razhodi.xlsx", data,
                                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r.status_code == 200
    page = r.text
    assert "Импортирай 2 записа" in page and "Ред 4" in page  # row without date reported
    # Headers were matched automatically.
    assert '<option value="0" selected>Дата' in page and '<option value="3" selected>Сума (лв)' in page

    import re, html
    rows_json = html.unescape(re.search(r'name="rows_json" value="([^"]*)"', page).group(1))
    form = {"rows_json": rows_json, "filename": "razhodi.xlsx", "col_date": "0", "col_odometer": "1",
            "col_description": "2", "col_cost": "3", "col_workshop": "4", "col_kind": "5",
            "default_kind": "service", "currency": "bgn", "action": "import"}
    r = client.post(f"/cars/{car_id}/service/import/confirm", data=form, follow_redirects=False)
    assert r.status_code == 303 and "imported=2" in r.headers["location"]
    recs = sorted(db.list_records(car_id), key=lambda x: x["date"])
    assert [(x["date"], x["kind"], x["odometer"], x["cost"]) for x in recs] == [
        ("2024-05-10", "service", 150000, 100.0), ("2025-02-01", "repair", 160000, 1000.0)]
    assert db.get_car(car_id)["last_maintenance"] == "2024-05-10"

    # Importing the same file again skips duplicates.
    r = client.post(f"/cars/{car_id}/service/import/confirm", data=form, follow_redirects=False)
    assert "imported=0&duplicates=2" in r.headers["location"]
    assert "Пропуснати като дублирани: 2" in client.get(r.headers["location"]).text


def test_import_csv_semicolon_cp1251_and_errors(client):
    from app import db
    car_id = add_car(client)
    csv_bytes = "Дата;Какво е направено;Цена\r\n15.03.2026;Гуми;300,00\r\n".encode("cp1251")
    r = client.post(f"/cars/{car_id}/service/import", files={"file": ("a.csv", csv_bytes, "text/csv")})
    assert "Гуми" in r.text and "300,00 €" in r.text

    r = client.post(f"/cars/{car_id}/service/import", files={"file": ("old.xls", b"\xd0\xcf\x11\xe0", "x")})
    assert r.status_code == 422 and ".xls" in r.text
    r = client.post(f"/cars/{car_id}/service/import", files={"file": ("e.csv", b"only header\n", "text/csv")})
    assert r.status_code == 422

    # Without a date column nothing is imported.
    import json
    r = client.post(f"/cars/{car_id}/service/import/confirm", data={
        "rows_json": json.dumps([["a", "b"], ["1", "2"]]), "col_date": "", "action": "import"})
    assert r.status_code == 422 and "датата" in r.text
    assert db.list_records(car_id) == []
    assert client.get("/service-template.csv").status_code == 200


def test_theme_switch_saves_immediately(client):
    r = client.post("/settings/theme", data={"theme": "dark"})
    assert r.status_code == 204
    page = client.get("/settings").text
    assert 'data-theme="dark"' in page
    assert 'name="theme" value="dark" checked' in page
    assert client.post("/settings/theme", data={"theme": "pink"}).status_code == 400


def test_edit_car_details_keeps_dates_and_history(client):
    from app import db
    car_id = add_car(client)
    client.post(f"/cars/{car_id}", data={"odometer": "100000", "insurance_valid_until": "10-01-2027",
                                         "has_vignette": "no"})
    client.post(f"/cars/{car_id}/service", data={"kind": "service", "date": "10-06-2026", "description": "x"})
    assert db.get_car(car_id)["name"] == "Family car"  # main form no longer sends the name

    assert 'href="/cars/%d/edit"' % car_id in client.get(f"/cars/{car_id}").text
    r = client.post(f"/cars/{car_id}/edit", data={"name": "Семейна", "make": "Toyota", "model": "Yaris",
                                                  "license_plate": "СВ 9999 ВВ"},
                    files={"photo": ("p.png", make_image(size=(300, 200)), "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    car = db.get_car(car_id)
    assert (car["name"], car["model"], car["license_plate"]) == ("Семейна", "Yaris", "СВ 9999 ВВ")
    assert car["photo"] and car["insurance_valid_until"] == "2027-01-10" and car["odometer"] == 100000
    assert len(db.list_records(car_id)) == 1

    r = client.post(f"/cars/{car_id}/edit", data={"name": " "})
    assert r.status_code == 422 and "задължително" in r.text


def test_manifest_link_sends_credentials(client):
    # Behind a reverse proxy with a login, browsers only send the login for the manifest with this attribute.
    assert '<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">' in client.get("/fleet").text
    assert client.get("/manifest.webmanifest").status_code == 200


def test_other_record_kind(client):
    from app import db
    car_id = add_car(client)
    assert 'value="other"' in client.get(f"/cars/{car_id}/service").text
    client.post(f"/cars/{car_id}/service", data={"kind": "other", "date": "10-06-2026", "odometer": "123000",
                                                  "description": "Измиване", "cost": "20"})
    page = client.get(f"/cars/{car_id}/service").text
    assert 'class="pill kind-other">Друго' in page
    car = db.get_car(car_id)
    assert car["last_maintenance"] is None  # "Друго" is not maintenance
    assert car["odometer"] == 123000
    rows = list(csv.DictReader(io.StringIO(client.get("/export-service.csv").text.lstrip("\ufeff"))))
    assert rows[0]["type"] == "other"
    from app.importer import parse_kind
    assert parse_kind("Друго", "service") == "other"
