from datetime import datetime
from io import BytesIO
from typing import Any

from fastapi import Response
from openpyxl import Workbook

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _strip_tzinfo(value: Any) -> Any:
    # openpyxl raises outright on a tz-aware datetime cell ("Excel does not
    # support timezones in datetimes"). Our DateTime(timezone=True) columns
    # come back tz-aware from Postgres (prod/local), but naive from SQLite
    # (tests) - so this only ever breaks against Postgres, which is why it
    # slipped past the test suite.
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.replace(tzinfo=None)
    return value


def xlsx_response(filename: str, headers: list[str], rows: list[list[Any]]) -> Response:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append([_strip_tzinfo(value) for value in row])

    buffer = BytesIO()
    workbook.save(buffer)
    buffer.seek(0)

    return Response(
        content=buffer.getvalue(),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
