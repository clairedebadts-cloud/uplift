"""The Klaviyo seed script: refuses without confirmation, builds only synthetic, tagged events.
No network: only the payload builder and the argument guard are exercised."""
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import seed_klaviyo  # noqa: E402


def test_refuses_without_confirmation():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "seed_klaviyo.py")], capture_output=True, text=True)
    assert r.returncode != 0 and "--i-confirm-test-account" in r.stderr


def test_payloads_are_synthetic_tagged_and_backfilled():
    today = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
    payloads = seed_klaviyo.build_events(50, today)
    assert payloads
    for p in payloads:
        a = p["data"]["attributes"]
        assert p["data"]["type"] == "event" and a["backfill"] is True
        assert a["properties"]["uplift_synthetic"] is True
        prof = a["profile"]["data"]["attributes"]
        assert prof["properties"]["uplift_synthetic"] is True
        assert prof["email"].rsplit(".", 1)[0].endswith("@example")      # reserved example domains
        assert "2026-11-20" <= a["time"][:10] <= "2026-12-03"
    names = {p["data"]["attributes"]["metric"]["data"]["attributes"]["name"] for p in payloads}
    assert names <= {"Received Email", "Opened Email", "Clicked Email", "Placed Order", "Submitted Feedback"}


def test_profiles_carry_country_and_synthetic_tag():
    profiles = seed_klaviyo.build_profiles(50)
    assert len(profiles) == 50
    for p in profiles:
        a = p["data"]["attributes"]
        assert p["data"]["type"] == "profile" and a["properties"]["uplift_synthetic"] is True
        assert isinstance(a["location"]["country"], str) and set(a["location"]) == {"country"}
