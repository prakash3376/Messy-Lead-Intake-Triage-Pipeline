import csv
import io
from dataclasses import dataclass

from fastapi import HTTPException, Request
from pydantic import ValidationError
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .intake_models import IntakeSubmission

MAX_CSV_BYTES = 128 * 1024
MAX_REQUEST_BYTES = MAX_CSV_BYTES + 16 * 1024
MAX_CSV_ROWS = 100
REQUIRED_COLUMNS = {"source", "raw_text"}
ALLOWED_COLUMNS = REQUIRED_COLUMNS | {"external_id"}


class UploadTooLarge(MultiPartException):
    pass


async def read_upload(request: Request) -> bytes:
    content_type = request.headers.get("content-type", "").partition(";")[0].lower().strip()
    if content_type != "multipart/form-data":
        raise HTTPException(415, "Send a multipart form with one file field named file.")

    async def bounded_stream():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_REQUEST_BYTES:
                raise UploadTooLarge("The multipart request exceeds 144 KiB.")
            yield chunk

    try:
        form = await MultiPartParser(request.headers, bounded_stream(), max_files=1, max_fields=0).parse()
    except UploadTooLarge as error:
        raise HTTPException(413, str(error)) from None
    except (MultiPartException, MultipartParseError):
        raise HTTPException(400, "Send a valid multipart form with one file field named file.") from None
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(400, "A CSV file is required in the file field.")
        data = await upload.read(MAX_CSV_BYTES + 1)
        if len(data) > MAX_CSV_BYTES:
            raise HTTPException(413, "The CSV file exceeds 128 KiB.")
        return data
    finally:
        await form.close()


@dataclass(frozen=True)
class ParsedRow:
    row_number: int
    submission: IntakeSubmission | None = None
    error: str | None = None


def parse_csv(data: bytes) -> tuple[list[ParsedRow], str | None]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "The CSV file must be UTF-8 encoded.") from None

    physical_lines = list(io.StringIO(text, newline=""))
    reader = csv.reader(physical_lines, strict=True)
    try:
        columns = [name.strip() for name in next(reader, [])]
    except csv.Error:
        raise HTTPException(400, "The CSV header is malformed.") from None
    if (
        not REQUIRED_COLUMNS <= set(columns) <= ALLOWED_COLUMNS
        or len(set(columns)) != len(columns)
        or reader.line_num != 1
    ):
        raise HTTPException(400, "The header must contain source and raw_text, with optional external_id. Use each column once.")

    rows = []
    warning = None
    while True:
        number = reader.line_num + 1
        try:
            fields = next(reader)
        except StopIteration:
            break
        except csv.Error as error:
            if len(rows) == MAX_CSV_ROWS:
                raise HTTPException(413, f"The CSV file exceeds {MAX_CSV_ROWS} rows.") from None
            rows.append(ParsedRow(number, error="Malformed CSV quoting."))
            # Junk after a single closed quote pair on one line cannot leave another quoted field open.
            if (
                str(error).startswith("',' expected after") and reader.line_num == number
                and physical_lines[number - 1].count('"') == 2
            ):
                continue
            warning = f"Parsing stopped at line {number}. Malformed quoting makes subsequent row boundaries uncertain."
            break

        if len(rows) == MAX_CSV_ROWS:
            raise HTTPException(413, f"The CSV file exceeds {MAX_CSV_ROWS} rows.")
        if len(fields) != len(columns):
            rows.append(ParsedRow(number, error=f"Expected {len(columns)} fields, got {len(fields)}."))
            continue

        payload = dict(zip(columns, fields, strict=True))
        payload["source"] = payload["source"].strip()
        if "external_id" in payload and payload["external_id"] == "":
            del payload["external_id"]
        try:
            submission = IntakeSubmission.model_validate(payload)
        except ValidationError as error:
            messages = error.errors(include_input=False, include_url=False, include_context=False)
            detail = "; ".join(f"{item['loc'][0]}: {item['msg']}" for item in messages)
            rows.append(ParsedRow(number, error=detail))
        else:
            rows.append(ParsedRow(number, submission=submission))

    if not rows:
        raise HTTPException(400, "The CSV file must contain at least one data row.")
    return rows, warning
