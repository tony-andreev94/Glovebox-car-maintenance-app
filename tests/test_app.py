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
    assert "Car name is required" in r.text


def test_add_car_and_see_it_in_fleet(client):
    car_id = add_car(client)
    r = client.get("/fleet")
    assert "Family car" in r.text
    assert f'href="/cars/{car_id}"' in r.text  # sidebar + fleet card


def test_update_details_and_reminders(client):
    car_id = add_car(client)
    page = client.get(f"/cars/{car_id}").text
    assert "Add reminders to calendar" in page and "disabled" in page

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
    assert 'name="vignette_valid_until" type="date" value=""' in page
    assert client.get(f"/cars/{car_id}/reminders.ics").text.count("BEGIN:VEVENT") == 2


def test_invalid_odometer(client):
    car_id = add_car(client)
    r = client.post(f"/cars/{car_id}", data={"name": "Family car", "odometer": "abc"})
    assert r.status_code == 422
    assert "whole number" in r.text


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
