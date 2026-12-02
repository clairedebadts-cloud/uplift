import json

import pandas as pd
import pytest

from uplift import config
from uplift.generate_data import generate
from uplift.privacy import (ACTIONS, PrivacyBlocked, card_token, clean, find_pii, mask_card,
                            minimise, privacy_gate, pseudonymise, scrub_text)

SALT = b"test-salt"


@pytest.fixture(scope="module")
def raw():
    return generate()


@pytest.fixture(scope="module")
def cleaned(raw):
    return clean(raw, salt=SALT)


# ---- generator ------------------------------------------------------------------

def test_generator_shape_and_determinism(raw):
    assert raw.shape == (5000 * 14, 21)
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

def test_card_token_is_keyed_deterministic_and_format_independent():
    a = card_token("4970-1234-5678-0012", SALT)
    assert a == card_token("4970 1234 5678 0012", SALT) == card_token("4970123456780012", SALT)
    assert a != card_token("4970-1234-5678-0012", b"other-salt")        # keyed, not a plain hash
    assert a != card_token("4970-1234-5678-0013", SALT)
    import hashlib
    assert a[5:] not in hashlib.sha256(b"4970123456780012").hexdigest()  # not an unkeyed sha256
    assert a.startswith("ctok_") and len(a) == 21


def test_mask_card():
    assert mask_card("4970-1234-5678-0012") == "4970 \u2022\u2022\u2022\u2022 \u2022\u2022\u2022\u2022 0012"


def test_clean_tokenises_card_and_keeps_shared_cards_detectable(raw, cleaned):
    df, report = cleaned
    assert "card_id" not in df.columns
    assert df["card_token"].str.match(r"^ctok_[0-9a-f]{16}$").all()
    # one token per distinct raw card, same card -> same token
    assert df["card_token"].nunique() == raw["card_id"].nunique()
    pairs = pd.DataFrame({"raw": raw["card_id"], "tok": df["card_token"]}).drop_duplicates()
    assert pairs["raw"].is_unique and pairs["tok"].is_unique
    assert "card_token" in minimise(df).columns
    assert report["card_id"] == len(raw) and ACTIONS["card_id"] == "tokenised"
    # no raw card number survives anywhere in the clean frame
    sample = set(raw["card_id"].head(200))
    assert not any(v in sample for v in df.astype(str).to_numpy().ravel())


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
    assert set(report) <= set(ACTIONS)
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
    ({"cards": ["ctok_cfcd3443f7303e17"]}, "card_token"),
    ({"biz": "btok_0123456789abcdef"}, "business_token"),
    ("account BIZ-00012 converted", "business_id"),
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


@pytest.mark.parametrize("text", [
    "Tel. (0)30 1234567", "06 12 34 56 78", "0 151 2345 6789", "anna(at)example.com",
    "Anna.Mueller@gmx.de", "Anna.M\u00fcller@gmx.de", "IBAN DE89370400440532013000",
    "tok_3F2A9C0D1E2B4A5C", "x tok_3f2a9c0d1e2b4a5c_y", "CUST000123", "cust-000123",
])
def test_gate_catches_review_cases(text):
    assert find_pii(text)


def test_gate_passes_raw_stats_outputs():
    from uplift import stats
    v = stats.daily_verdict(5, 1000, 100, 1000, 140, required_n=5000).as_dict()
    assert find_pii(v) == {}
    assert find_pii({"p": 1 / 3, "share": 0.028666666666666667, "days": list(range(1, 15))}) == {}


def test_gate_passes_clean_aggregates(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    payload = {"test": "test_1", "users_a": 6313, "conv_a": 250, "users_b": 6485,
               "p_value": 0.0096, "uplift_pct": 23.7, "verdict": "WINNER",
               "feedback": "<feedback>Delivery was late again. Contact me at [EMAIL].</feedback>"}
    privacy_gate(payload, purpose="test")
    assert not (tmp_path / "privacy_gate.jsonl").exists()


# ---- business accounts and shared cards -------------------------------------------

def test_business_accounts_generated(raw):
    c = raw.drop_duplicates("customer_id")
    share = (c["account_type"] == "business").mean()
    assert 0.08 <= share <= 0.12
    assert set(c["account_type"]) == {"private", "business"}
    sizes = c[c["account_type"] == "business"].groupby("business_account_id").size()
    assert sizes.between(1, 5).all()
    assert c.loc[c["account_type"] == "private", "business_account_id"].isna().all()


def test_shared_card_gives_one_token_per_business(raw, cleaned):
    df, report = cleaned
    c = raw.drop_duplicates("customer_id").set_index("customer_id")
    multi = c[c["account_type"] == "business"].groupby("business_account_id").filter(lambda g: len(g) > 1)
    shared = multi.groupby("business_account_id")["card_id"].nunique()
    assert (shared == 1).sum() >= 10                         # many businesses share one card
    biz = shared[shared == 1].index[0]
    users = multi[multi["business_account_id"] == biz].index
    idx = raw.index[raw["customer_id"].isin(users)]
    assert df.loc[idx, "card_token"].nunique() == 1          # shared card stays detectable
    assert df.loc[idx, "customer_token"].nunique() == len(users)
    assert df.loc[idx, "business_token"].nunique() == 1
    assert df.loc[idx, "business_token"].iloc[0].startswith("btok_")
    assert report["business_account_id"] == raw["business_account_id"].notna().sum()


def test_business_id_tokenised_and_account_type_readable(cleaned):
    df, _ = cleaned
    m = minimise(df)
    assert "business_account_id" not in m.columns
    assert set(m["account_type"]) == {"private", "business"}
    biz = m.loc[m["account_type"] == "business", "business_token"]
    assert biz.str.match(r"^btok_[0-9a-f]{16}$").all()
    assert m.loc[m["account_type"] == "private", "business_token"].isna().all()
