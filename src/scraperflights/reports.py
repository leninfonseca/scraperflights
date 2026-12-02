"""Atomic report files and one spreadsheet-safe CSV policy for all search types."""
import csv
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def atomic_text(path, text, encoding='utf-8'):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode='wb', dir=path.parent, suffix='.tmp', delete=False) as file:
            temporary = Path(file.name)
            file.write(text.encode(encoding))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def write_csv(path, rows, fields):
    buffer = StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        writer.writerow({key: "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')) else value
                         for key,value in row.items() if key in fields})
    atomic_text(path, buffer.getvalue(), encoding='utf-8-sig')
