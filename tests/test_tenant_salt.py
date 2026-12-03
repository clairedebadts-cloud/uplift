"""Per-workspace salt: the same person gets unrelated tokens in two companies (synthetic data)."""
import pandas as pd

from uplift.privacy import card_token, clean, pseudonymise
from uplift.generate_data import generate

SALT_A, SALT_B = bytes.fromhex("aa" * 32), bytes.fromhex("bb" * 32)


def test_same_email_different_tokens_per_workspace():
    email = "anna.schmidt@example.com"
    assert pseudonymise(email, SALT_A) != pseudonymise(email, SALT_B)
    assert pseudonymise(email, SALT_A) == pseudonymise(email, SALT_A)   # stable inside a workspace
    assert card_token("4970 1234 5678 0012", SALT_A) != card_token("4970 1234 5678 0012", SALT_B)


def test_no_token_overlap_between_workspaces_on_the_same_export():
    raw = generate().head(500)
    a, _ = clean(raw, salt=SALT_A)
    b, _ = clean(raw, salt=SALT_B)
    for col in ["customer_token", "email_token", "name_token", "card_token"]:
        assert set(a[col].dropna()).isdisjoint(set(b[col].dropna())), col
