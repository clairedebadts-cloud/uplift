import pytest

from uplift import config, llm, publish
from uplift.generate_data import generate
from uplift.privacy import clean, find_pii, minimise


class _Res:
    def __init__(self, data):
        self.data = data


class FakeClient:
    """Records writes; system_state says paused."""

    def __init__(self, paused):
        self.paused, self.writes = paused, []

    def table(self, name):
        self._t = name
        return self

    def select(self, *_a, **_k):
        return self

    def eq(self, *_):
        return self

    def upsert(self, rows, **_):
        self.writes.append(self._t)
        return self

    def execute(self):
        return _Res([{"paused": self.paused}] if self._t == "system_state" else [])


@pytest.fixture(autouse=True)
def tmp_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    return tmp_path


def test_paused_means_no_model_call_no_write(monkeypatch, tmp_logs):
    client = FakeClient(paused=True)
    monkeypatch.setattr(publish, "supabase_client", lambda: client)
    called = []
    monkeypatch.setattr(llm, "_raw_call", lambda *a, **k: called.append(1))
    monkeypatch.setattr(publish.pipeline, "process", lambda *a, **k: called.append("process"))
    assert publish.run(use_models=True) == {"skipped": "paused"}
    assert called == [] and client.writes == []
    assert "skipped: paused" in (tmp_logs / "pipeline.log").read_text()


@pytest.fixture(scope="module")
def df():
    return minimise(clean(generate(), salt=b"test-salt")[0])


def test_build_tests_rows_and_payload_privacy(df):
    tests, daily = publish.build_tests(df)
    assert {t["test_id"] for t in tests} == {"test_1", "test_2"}
    assert daily[-1]["verdict"] in ("WINNER", "DEAD END")
    for v in daily:
        assert find_pii(publish.explain_payload_test(v)) == {}


def test_alert_payload_is_aggregate_only(df):
    feedback = df.loc[df["feedback_text"].notna(), ["day", "feedback_text"]]
    labels = feedback["feedback_text"].map(lambda _: "other")
    themes = publish.build_theme_daily(feedback, labels)
    alerts = publish.build_alerts(df, themes)
    assert alerts and alerts[0]["behaviour"] == "app_evening_purchase"
    assert alerts[0]["account_type"] == "private" and "private" in alerts[0]["alert_id"]
    assert find_pii(publish.explain_payload_alert(alerts[0])) == {}


def test_em_dash_guard():
    with pytest.raises(ValueError):
        publish.assert_no_em_dash([{"explanation": "B wins — ship it"}], "test_daily")
    publish.assert_no_em_dash([{"explanation": "B wins, ship it"}], "test_daily")


def test_context_scrubs_decision_reasons():
    ctx = publish.context_text({"goals_2027": "G1 grow repeat"},
                               [{"ref_type": "alert", "ref_id": "a1", "decision": "rejected",
                                 "reason": "ask anna@example.com first"}])
    assert "anna@example.com" not in ctx and "[EMAIL]" in ctx


def test_sample_preview_masks_cards_and_is_labelled_synthetic():
    raw = generate()
    cleaned, _ = clean(raw, salt=b"test-salt")
    rows = publish.sample_preview(raw, cleaned)
    assert len(rows) == 5
    for r in rows:
        assert r["synthetic"] and r["raw"]["_label"] == "synthetic"
        assert "\u2022\u2022\u2022\u2022 \u2022\u2022\u2022\u2022" in r["raw"]["card_id"]
        assert not find_pii(r["raw"]["card_id"])          # masked form is not a card number
        assert r["clean"]["card_token"].startswith("ctok_")


def test_supported_goal_only_accepts_known_goal_ids():
    from uplift.llm import CallResult, Explanation
    ctx = publish.parse_context()
    assert publish.goal_ids(ctx) == ["G1", "G2", "G3", "G4"]
    ok = lambda g: CallResult("m", "ok", Explanation(explanation="x", next_step="y", goal=g), "")
    assert publish.supported_goal(ok("G3"), ctx) == "G3"
    assert publish.supported_goal(ok("G3 Grow app revenue share"), ctx) == "G3"
    assert publish.supported_goal(ok("G9"), ctx) is None          # invented goal rejected
    assert publish.supported_goal(ok(None), ctx) is None
    assert publish.supported_goal(None, ctx) is None
