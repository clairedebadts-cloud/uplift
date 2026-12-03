"""CSV upload validation (synthetic files only)."""
import pytest

from uplift.generate_data import generate
from uplift.sources.csv_upload import InvalidUpload, validate


@pytest.fixture(scope="module")
def export():
    return generate().head(200)


def test_valid_export(tmp_path, export):
    p = tmp_path / "u.csv"
    export.to_csv(p, index=False)
    assert validate(p) == {"rows": 200}


def test_extra_column_refused(tmp_path, export):
    p = tmp_path / "u.csv"
    export.assign(phone="x").to_csv(p, index=False)
    with pytest.raises(InvalidUpload, match="not allowed: phone"):
        validate(p)


def test_missing_column_refused(tmp_path, export):
    p = tmp_path / "u.csv"
    export.drop(columns=["day"]).to_csv(p, index=False)
    with pytest.raises(InvalidUpload, match="missing columns: day"):
        validate(p)


def test_bad_values_refused_without_echoing_data(tmp_path, export):
    p = tmp_path / "u.csv"
    export.assign(channel="fax").to_csv(p, index=False)
    with pytest.raises(InvalidUpload) as exc:
        validate(p)
    assert "@" not in str(exc.value)
