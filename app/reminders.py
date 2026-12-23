"""Calendar reminders: Google Calendar "add event" links and .ics files (Apple/iOS, Outlook, ...)."""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

# Alarms put into the .ics file: days before the event.
ALARM_DAYS_BEFORE = (7, 1)


@dataclass
class Reminder:
    kind: str          # insurance | vignette | maintenance
    title: str
    day: date
    description: str


DISPLAY_FORMAT = "%d-%m-%Y"


def parse_date(value: str | None) -> date | None:
    """Accept ISO (YYYY-MM-DD, how dates are stored) or DD-MM-YYYY (how they are shown)."""
    if not value:
        return None
    value = value.strip()
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    for fmt in (DISPLAY_FORMAT, "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def show_date(d: date) -> str:
    return d.strftime(DISPLAY_FORMAT)


def add_months(d: date, months: int) -> date:
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def next_maintenance(car: dict, interval_months: int) -> date | None:
    last = parse_date(car.get("last_maintenance"))
    return add_months(last, interval_months) if last else None


def next_maintenance_km(car: dict, interval_km: int) -> int | None:
    last = car.get("last_maintenance_odometer")
    return last + interval_km if last is not None else None


def car_label(car: dict) -> str:
    label = car["name"]
    if car.get("license_plate"):
        label += f" ({car['license_plate']})"
    return label


def reminders_ready(car: dict) -> bool:
    """True once maintenance, insurance and vignette details have all been filled in."""
    if not car.get("last_maintenance") or not car.get("insurance_valid_until"):
        return False
    if car.get("has_vignette") and not car.get("vignette_valid_until"):
        return False
    return True


def build_reminders(car: dict, interval_months: int, interval_km: int | None = None) -> list[Reminder]:
    label = car_label(car)
    reminders: list[Reminder] = []

    insurance = parse_date(car.get("insurance_valid_until"))
    if insurance:
        reminders.append(Reminder(
            "insurance",
            f"Изтича застраховка: {label}",
            insurance,
            f"Застраховката на {label} е валидна до {show_date(insurance)}. Подновете я преди това.",
        ))

    vignette = parse_date(car.get("vignette_valid_until")) if car.get("has_vignette") else None
    if vignette:
        reminders.append(Reminder(
            "vignette",
            f"Изтича винетка: {label}",
            vignette,
            f"Винетката на {label} е валидна до {show_date(vignette)}. Купете нова преди това.",
        ))

    maintenance = next_maintenance(car, interval_months)
    if maintenance:
        due_km = next_maintenance_km(car, interval_km) if interval_km else None
        odo = f" Километраж при последната проверка: {car['odometer']} км." if car.get("odometer") is not None else ""
        if due_km is not None:
            odo += f" Обслужването се дължи и при {due_km} км, ако стигнете дотам по-рано."
        reminders.append(Reminder(
            "maintenance",
            f"Предстоящо обслужване: {label}",
            maintenance,
            f"Последното обслужване на {label} е било на {show_date(parse_date(car['last_maintenance']))}.{odo}",
        ))

    return reminders


def google_calendar_url(reminder: Reminder) -> str:
    start = reminder.day.strftime("%Y%m%d")
    end = (reminder.day + timedelta(days=1)).strftime("%Y%m%d")
    query = urlencode({
        "action": "TEMPLATE",
        "text": reminder.title,
        "dates": f"{start}/{end}",
        "details": reminder.description,
    })
    return f"https://calendar.google.com/calendar/render?{query}"


def _ics_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Fold lines longer than 75 octets, as RFC 5545 requires."""
    out, current = [], ""
    for ch in line:
        if len((current + ch).encode()) > 75:
            out.append(current)
            current = " " + ch
        else:
            current += ch
    out.append(current)
    return "\r\n".join(out)


def build_ics(car: dict, reminders: list[Reminder]) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//car-maintenance//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for r in reminders:
        lines += [
            "BEGIN:VEVENT",
            f"UID:car-{car['id']}-{r.kind}-{r.day.strftime('%Y%m%d')}@car-maintenance",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{r.day.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(r.day + timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{_ics_escape(r.title)}",
            f"DESCRIPTION:{_ics_escape(r.description)}",
            "TRANSP:TRANSPARENT",
        ]
        for days in ALARM_DAYS_BEFORE:
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_ics_escape(r.title)}",
                # All-day events start at 00:00, so "N-1 days and 15 hours before"
                # fires at 09:00 N days before the event.
                f"TRIGGER:-P{days - 1}DT15H",
                "END:VALARM",
            ]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
