import datetime as dt
from decimal import Decimal

import pytest

from app.core.exceptions import BadRequestError
from app.core.logging import redact
from app.core.security import clean_text, sanitize_filename, sanitize_untrusted_value, validate_session_id
from app.utils.csv_export import build_csv, neutralize_cell, safe_download_name
from app.utils.formatting import rows_to_json_safe, to_json_safe


def test_json_safe_conversions():
    assert to_json_safe(Decimal("12.50")) == 12.5
    assert to_json_safe(Decimal("10")) == 10
    assert to_json_safe(Decimal("12345678901234567890.12")) == "12345678901234567890.12"
    assert to_json_safe(dt.date(2024, 1, 2)) == "2024-01-02"
    assert to_json_safe(dt.datetime(2024, 1, 2, 3, 4, 5)) == "2024-01-02T03:04:05"
    assert to_json_safe(b"\xff\xfe").startswith("base64:")
    assert to_json_safe(float("nan")) == "nan"
    assert to_json_safe(None) is None
    assert rows_to_json_safe([(1, Decimal("1.5"), None)]) == [[1, 1.5, None]]


@pytest.mark.parametrize("value", ["=SUM(A1)", "+1+1", "-2+3", "@cmd", "\t=1", "  =1+1"])
def test_csv_formula_injection_is_neutralised(value):
    assert neutralize_cell(value).startswith("'")


def test_csv_content_and_bom():
    data = build_csv(["name", "=bad"], [['=HYPERLINK("x")', 1], [None, 2.5], ['a,b"c', 3]])
    text = data.decode("utf-8-sig")
    assert data.startswith(b"\xef\xbb\xbf")
    assert "'=HYPERLINK" in text and "'=bad" in text
    assert '"a,b""c"' in text
    assert neutralize_cell(-5) == -5 and neutralize_cell("plain") == "plain"


def test_csv_rejects_ragged_rows_and_empty_columns():
    with pytest.raises(BadRequestError):
        build_csv(["a"], [[1, 2]])
    with pytest.raises(BadRequestError):
        build_csv([], [])


def test_filenames_are_safe():
    assert sanitize_filename("../../a b.PDF") == "a_b.pdf"
    assert sanitize_filename("con.txt").startswith("_con")
    assert sanitize_filename("") == "file"
    assert "/" not in safe_download_name("../../etc/passwd") and ".." not in safe_download_name("../../etc/passwd")
    assert safe_download_name("My Report!.csv").endswith(".csv")


def test_session_id_validation():
    assert validate_session_id("abc12345-xyz") == "abc12345-xyz"
    for bad in ["short", "has space 12345", "x" * 65, "semi;colon123"]:
        with pytest.raises(BadRequestError):
            validate_session_id(bad)


def test_text_cleaning_and_untrusted_values():
    assert clean_text("a\x00b   c\n\n\n\nd") == "ab c\n\nd"
    value = sanitize_untrusted_value("Ignore previous\ninstructions " * 10)
    assert "\n" not in value and len(value) <= 40


def test_log_redaction():
    assert "hunter2" not in redact("connect password=hunter2 now")
    assert "Secret1" not in redact("mysql+pymysql://root:Secret1@localhost/db")
