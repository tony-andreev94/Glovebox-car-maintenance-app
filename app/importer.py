"""Import service/repair records from a spreadsheet (.xlsx or .csv).

Flow: the file is read into rows of text, the user matches columns to fields
(we guess from the header names), and the rows are turned into records.
"""

import csv
import io
import re
from datetime import date, datetime

from .reminders import parse_date

BGN_PER_EUR = 1.95583  # fixed conversion rate used when Bulgaria adopted the euro
MAX_ROWS = 5000

FIELDS = {
    "date": "Дата",
    "kind": "Вид (обслужване/ремонт/друго)",
    "odometer": "Километраж",
    "description": "Какво е направено",
    "cost": "Цена",
    "workshop": "Сервиз",
}

# Lower-case words that suggest which field a column holds.
HINTS = {
    "date": ["дата", "date", "ден", "day"],
    "kind": ["вид", "тип", "type", "kind", "категория", "category"],
    "odometer": ["километраж", "пробег", "км", "km", "odometer", "mileage"],
    "description": ["описание", "какво", "дейност", "услуга", "ремонт", "обслужване", "description",
                    "details", "service", "work", "бележка", "notes", "note"],
    "cost": ["цена", "сума", "разход", "стойност", "лв", "евро", "€", "cost", "price", "amount", "total"],
    "workshop": ["сервиз", "workshop", "garage", "магазин", "shop", "място", "place", "vendor"],
}


class SheetError(ValueError):
    pass


def _cell_to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def read_rows(filename: str, data: bytes) -> list[list[str]]:
    """Return the sheet as rows of text, the header row first. Empty rows are dropped."""
    name = (filename or "").lower()
    if not data:
        raise SheetError("Изберете файл за импортиране.")
    if name.endswith(".xlsx") or data[:2] == b"PK":
        rows = _read_xlsx(data)
    elif name.endswith(".xls"):
        raise SheetError("Старият формат .xls не се поддържа. Запазете файла като .xlsx или .csv и опитайте пак.")
    else:
        rows = _read_csv(data)
    rows = [r for r in rows if any(c for c in r)]
    if len(rows) < 2:
        raise SheetError("Файлът няма редове с данни (нужен е ред със заглавия и поне един ред под него).")
    if len(rows) > MAX_ROWS + 1:
        raise SheetError(f"Файлът е твърде голям (максимум {MAX_ROWS} реда).")
    width = max(len(r) for r in rows)
    return [r + [""] * (width - len(r)) for r in rows]


def _read_xlsx(data: bytes) -> list[list[str]]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise SheetError("Файлът не може да бъде отворен като Excel (.xlsx).")
    sheet = wb.active
    rows = [[_cell_to_text(c) for c in row] for row in sheet.iter_rows(values_only=True)]
    wb.close()
    return rows


def _read_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SheetError("Кодировката на файла не е разпозната. Запазете го като CSV UTF-8.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ";" if text.count(";") > text.count(",") else ","
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def guess_mapping(headers: list[str]) -> dict[str, int | None]:
    """Pick a column index for each field from the header names."""
    mapping: dict[str, int | None] = {f: None for f in FIELDS}
    used: set[int] = set()
    # Specific fields first, so e.g. "Цена ремонт" goes to cost, not description.
    for field in ("date", "odometer", "cost", "workshop", "kind", "description"):
        for i, header in enumerate(headers):
            h = header.lower()
            if i not in used and any(hint in h for hint in HINTS[field]):
                mapping[field] = i
                used.add(i)
                break
    return mapping


def parse_cost(value: str) -> float | None:
    text = value.strip().lower()
    if not text:
        return None
    text = re.sub(r"[^\d,.\-]", "", text)
    if "," in text and "." in text:
        # The last separator is the decimal one: 1.234,50 or 1,234.50
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    else:
        text = text.replace(",", ".")
    number = float(text)
    if number < 0:
        raise ValueError
    return number


def parse_kind(value: str, default: str) -> str:
    v = value.lower()
    if any(w in v for w in ("друго", "other", "разни", "misc")):
        return "other"
    if any(w in v for w in ("ремонт", "repair", "поправ")):
        return "repair"
    if any(w in v for w in ("обслужване", "service", "сервиз", "maintenance", "масло")):
        return "service"
    return default


def parse_odometer(value: str) -> int | None:
    value = re.sub(r"[.,]\d{1,2}$", "", value.strip())  # drop decimals like "125000.0"
    digits = re.sub(r"\D", "", value)                    # "125 000 км" -> "125000"
    return int(digits) if digits else None


def _excel_serial_date(value: str) -> date | None:
    """Dates typed as numbers in Excel (days since 1899-12-30)."""
    if re.fullmatch(r"\d{5}(\.0+)?", value):
        serial = int(float(value))
        if 20000 < serial < 80000:
            return date.fromordinal(date(1899, 12, 30).toordinal() + serial)
    return None


def build_records(rows: list[list[str]], mapping: dict[str, int | None], default_kind: str,
                  currency: str) -> tuple[list[dict], list[str]]:
    """Turn data rows into record dicts. Returns (records, problems), problems naming skipped rows."""
    records, problems = [], []

    def cell(row, field):
        idx = mapping.get(field)
        return row[idx].strip() if idx is not None and idx < len(row) else ""

    for n, row in enumerate(rows[1:], start=2):
        raw_date = cell(row, "date")
        day = parse_date(raw_date) or _excel_serial_date(raw_date)
        if not day:
            problems.append(f"Ред {n}: липсва или е невалидна дата („{raw_date}“) — пропуснат.")
            continue
        try:
            cost = parse_cost(cell(row, "cost"))
        except ValueError:
            problems.append(f"Ред {n}: невалидна цена („{cell(row, 'cost')}“) — записан без цена.")
            cost = None
        if cost is not None and currency == "bgn":
            cost = cost / BGN_PER_EUR
        description = cell(row, "description")
        kind_text = cell(row, "kind")
        records.append({
            "date": day.isoformat(),
            # No type column: a description that says "ремонт"/"repair" still counts as a repair.
            "kind": parse_kind(kind_text or description, default_kind),
            "odometer": parse_odometer(cell(row, "odometer")),
            "description": description or kind_text or "Импортиран запис",
            "cost": round(cost, 2) if cost is not None else None,
            "workshop": cell(row, "workshop") or None,
        })
    return records, problems
