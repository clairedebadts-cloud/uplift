import json

import pandas as pd
import pytest

from uplift import config
from uplift.generate_data import generate
from uplift.privacy import (PrivacyBlocked, clean, find_pii, minimise, privacy_gate,
                            pseudonymise, scrub_text)

SALT = b"test-salt"


@pytest.fixture(scope="module")
def raw():
    return generate()


@pytest.fixture(scope="module")
def cleaned(raw):
    return clean(raw, salt=SALT)


# ---- generator ------------------------------------------------------------------

def test_generator_shape_and_determinism(raw):
    assert raw.shape == (5000 * 14, 19)
    assert raw["customer_id"].nunique() == 5000
    assert 280 <= raw["feedback_text"].notna().sum() <= 320
    assert set(raw["feedback_label"].dropna()) == set(config.FEEDBACK_LABELS)
    pd.testing.assert_frame_equal(raw.head(500), generate().head(500))


def test_generator_plants_pii_in_feedback(raw):
    fb = raw["feedback_text"].dropna()
    assert fb.str.contains("@").sum() >= 5
    assert fb.str.contains(r"\+\d{2} ").sum() >= 5


# ---- scrubbing ------------------------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    ("Contact me at anna.mueller12@example.com.", "email"),
    ("Please call me on +49 151 234 5678.", "phone"),
    ("My number is 0165 2345678.", "phone"),
    ("Call +33 6 12 34 56 78 please", "phone"),
    ("Card 4123-4567-8901-2345 was charged twice", "card"),
])
def test_scrub_text_removes_pii(text, kind):
    out, counts = scrub_text(text)
    assert counts[kind] == 1
    assert find_pii(out) == {}


@pytest.mark.parametrize("text", [
    "My order took 7 days to arrive.",
    "Love browsing the app around 10pm, 22 Uhr, 21h.",
    "p_value 0.0123456 with 12505 users",
    "Order 2026-12-02 cost 49.90 EUR",
])
def test_scrub_text_keeps_normal_text(text):
    out, counts = scrub_text(text)
    assert out == text and sum(counts.values()) == 0


def test_pseudonymise_is_deterministic_and_salted():
    a = pseudonymise("anna@example.com", SALT)
    assert a == pseudonymise("anna@example.com", SALT)
    assert a != pseudonymise("anna@example.com", b"other-salt")
    assert a.startswith("tok_") and len(a) == 20


# ---- clean() --------------------------------------------------------------------

def test_clean_removes_direct_identifiers(cleaned):
    df, _ = cleaned
    for col in ["card_id", "email", "full_name", "street_address", "customer_id"]:
        assert col not in df.columns
    assert df["customer_token"].str.match(r"^tok_[0-9a-f]{16}$").all()
    assert df["customer_token"].nunique() == 5000
    assert "city" in df.columns


def test_clean_scrubs_all_feedback(cleaned):
    df, _ = cleaned
    for text in df["feedback_text"].dropna():
        assert find_pii(text) == {}, text


def test_clean_report_counts(raw, cleaned):
    _, report = cleaned
    n = len(raw)
    for field in ["card_id", "customer_id", "email", "full_name", "street_address"]:
        assert report[field] == n
    fb = raw["feedback_text"].dropna()
    assert report["feedback_text.email"] == fb.str.count(r"@").sum()
    assert report["feedback_text.phone"] >= 5


def test_minimise_keeps_only_analysis_columns(cleaned):
    df, _ = cleaned
    m = minimise(df)
    assert "email_token" not in m.columns and "name_token" not in m.columns
    assert list(m.columns)[0] == "customer_token"


# ---- privacy gate ---------------------------------------------------------------

@pytest.mark.parametrize("payload,kind", [
    ("mail me: x.y@example.org", "email"),
    ({"text": "ring 0151 23456789"}, "phone"),
    ({"rows": [{"note": "+49 30 1234567"}]}, "phone"),
    ("card 4000 1234 5678 9012", "card"),
    ({"segment": ["tok_3f2a9c0d1e2b4a5c"]}, "customer_token"),
    ("user CUST-000123 converted", "customer_id"),
])
def test_gate_blocks_and_logs(payload, kind, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    with pytest.raises(PrivacyBlocked):
        privacy_gate(payload, purpose="test")
    lines = (tmp_path / "privacy_gate.jsonl").read_text().splitlines()
    entry = json.loads(lines[-1])
    assert kind in entry["found"]
    # the log never contains the content itself
    assert "example.org" not in lines[-1] and "CUST-000123" not in lines[-1]


def test_gate_passes_clean_aggregates(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    payload = {"test": "test_1", "users_a": 6313, "conv_a": 250, "users_b": 6485,
               "p_value": 0.0096, "uplift_pct": 23.7, "verdict": "WINNER",
               "feedback": "<feedback>Delivery was late again. Contact me at [EMAIL].</feedback>"}
    privacy_gate(payload, purpose="test")
    assert not (tmp_path / "privacy_gate.jsonl").exists()
