"""Exercise the KPI intake rules against an in-memory conditional blob store."""

from base64 import urlsafe_b64encode
import hashlib
import json
import runpy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest


RECEIVER = Path(__file__).parents[1] / "cloud/kpi-intake/receiver.py"
SOURCE = "420d9be6-9825-47d4-a9ba-d482313a2755"
OTHER_SOURCE = "bce03fb0-741b-4fd8-91ac-282e475b3400"
FIXTURE_KEY = "synthetic-receiver-test-key"
UTC_START = datetime(2026, 1, 3, 23, 58, tzinfo=timezone.utc)
LATEST = "kpi-v1/31/latest.json"
MAX_BODY = 256 * 1024
PUBLIC_ADMISSIONS = "kpi-public-admission-v1.json"
PUBLIC_LATEST = "kpi-public-v1/000/latest.json"


def public_key(number=0):
    return urlsafe_b64encode(number.to_bytes(32, "big")).rstrip(b"=").decode("ascii")


def public_body(number=0, sequence=1):
    digest = hashlib.sha256(b"kiss-kpi-v1\0" + public_key(number).encode("ascii")).digest()
    return body(sequence, source=str(UUID(bytes=digest[:16], version=4)))


def registration(token=FIXTURE_KEY, slot=31):
    return {"slot": slot, "key_sha256": hashlib.sha256(token.encode()).hexdigest()}


def body(sequence=1, *, source=SOURCE, workflow="direct"):
    snapshot = {
        "schema_version": 1,
        "source_id": source,
        "sequence": sequence,
        "groups": [{
            "workflow": workflow, "plugin_version": "0.2.2", "started": 1,
            "verified": 1, "failed": 0, "pending": 0, "unknown": 0,
            "late": 0, "evaluated": 1, "reworked": 0, "intervened": 0,
            "interventions": 0, "feedback_yes": 0, "feedback_no": 0,
            "duration_minutes": {"5": 1},
        }],
    }
    return json.dumps(snapshot).encode()


def model_body(sequence=1, *, source=SOURCE, category="feature", model="gpt-6.2-sol", reasoning="high"):
    snapshot = {
        "schema_version": 1, "source_id": source, "sequence": sequence,
        "groups": [{
            "task_category": category, "model": model, "reasoning": reasoning,
            "started": 1, "pending": 0, "completed": 1, "passed": 1, "failed": 0,
            "first_pass": 1, "corrected": 0, "escalated": 0, "escalation_targets": [],
        }],
    }
    return json.dumps(snapshot).encode()


class ConditionalStore:
    def __init__(self):
        self.blobs = {}
        self.reads = 0
        self.writes = 0
        self.on_put = None

    def get(self, path):
        self.reads += 1
        return self.blobs.get(path)

    def put(self, path, content, expected_etag):
        if self.on_put is not None:
            self.on_put(path)
        present = self.blobs.get(path)
        if (present[1] if present else None) != expected_etag:
            return False
        self.writes += 1
        self.blobs[path] = (content, f"etag-{self.writes}")
        return True


@pytest.fixture(scope="module")
def receiver_type():
    assert RECEIVER.is_file(), "The independent KPI receiver does not exist yet"
    return runpy.run_path(str(RECEIVER))["Receiver"]


@pytest.fixture
def intake(receiver_type):
    store = ConditionalStore()
    now = [UTC_START]
    receiver = receiver_type(store, {SOURCE: registration()}, lambda: now[0])
    return receiver, store, now


def saved(store, path):
    return json.loads(store.blobs[path][0])


def day_path(day):
    return f"kpi-v1/31/day-{day.toordinal() % 180:03d}.json"


def accepted(result):
    assert result in ((200, None), (202, None))


@pytest.mark.parametrize(("token", "payload", "expected"), [
    (None, body(), 401),
    ("wrong-key", body(), 401),
    (FIXTURE_KEY, body(source=OTHER_SOURCE), 403),
    (FIXTURE_KEY, b"\xff", 400),
    (FIXTURE_KEY, b"{", 400),
    (FIXTURE_KEY, body().replace(b'"sequence": 1', b'"sequence": 1, "sequence": 1'), 400),
    (FIXTURE_KEY, body().replace(b'"schema_version": 1', b'"schema_version": 2'), 400),
    (FIXTURE_KEY, body().replace(b'"verified": 1', b'"verified": 2'), 400),
    (FIXTURE_KEY, body() + b" " * MAX_BODY, 413),
])
def test_invalid_or_unenrolled_posts_never_touch_blob_storage(intake, token, payload, expected):
    receiver, store, _ = intake
    assert receiver.submit(token, payload) == (expected, None)
    assert store.reads == store.writes == 0
    assert not store.blobs


@pytest.mark.parametrize(("payload", "expected"), [
    (model_body().replace(b'"schema_version": 1', b'"schema_version": 1, "unexpected": true'), 400),
    (model_body(category="private-task-label"), 400),
    (model_body(reasoning="infinite"), 400),
    (model_body(model="UpperCase"), 400),
    (model_body().replace(b'"started": 1', b'"started": -1'), 400),
])
def test_invalid_model_snapshots_never_touch_storage(intake, payload, expected):
    receiver, store, _ = intake
    assert receiver.submit_model(FIXTURE_KEY, payload) == (expected, None)
    assert store.reads == store.writes == 0
    assert not store.blobs


def test_model_snapshots_authenticate_source_and_write_independent_prefix(intake):
    receiver, store, _ = intake
    assert receiver.submit_model(FIXTURE_KEY, model_body()) == (202, None)
    assert set(store.blobs) == {"kpi-model-v1/31/latest.json"}
    assert saved(store, "kpi-model-v1/31/latest.json")["snapshot"] == json.loads(model_body())
    writes = store.writes
    assert receiver.submit_model(FIXTURE_KEY, model_body(source=OTHER_SOURCE)) == (403, None)
    assert store.writes == writes


@pytest.mark.parametrize("registry", [
    {SOURCE: registration(slot=-1)},
    {SOURCE: registration(slot=32)},
    {SOURCE: registration(slot=True)},
    {SOURCE: registration(), OTHER_SOURCE: registration("other-key")},
    {SOURCE: registration(), OTHER_SOURCE: registration(slot=1)},
])
def test_enrollment_rejects_invalid_slots_or_shared_keys(receiver_type, registry):
    with pytest.raises(ValueError):
        receiver_type(ConditionalStore(), registry, lambda: UTC_START)


def test_same_snapshot_retry_does_not_write_and_stale_or_conflicting_sequences_fail(intake):
    receiver, store, now = intake
    original = body(2)
    at_limit = original.ljust(MAX_BODY)
    accepted(receiver.submit(FIXTURE_KEY, at_limit))
    stored = saved(store, LATEST)
    assert set(stored) == {"received_at", "snapshot"}
    assert datetime.fromisoformat(stored["received_at"]) == UTC_START
    assert stored["snapshot"] == json.loads(original)

    equivalent = json.dumps(json.loads(original), sort_keys=True, indent=2).encode()
    accepted(receiver.submit(FIXTURE_KEY, equivalent))
    assert receiver.submit(FIXTURE_KEY, body(1)) == (409, None)
    assert receiver.submit(FIXTURE_KEY, body(2, workflow="stack")) == (409, None)
    assert receiver.submit(FIXTURE_KEY, body(3)) == (429, 60)
    assert store.writes == 1
    assert saved(store, LATEST) == stored

    now[0] += timedelta(seconds=59)
    assert receiver.submit(FIXTURE_KEY, body(3)) == (429, 1)
    now[0] += timedelta(seconds=1)
    accepted(receiver.submit(FIXTURE_KEY, body(3)))
    assert store.writes == 2
    assert saved(store, LATEST)["snapshot"]["sequence"] == 3


def test_utc_days_archive_the_final_snapshot_and_recycle_a_fixed_ring(intake):
    receiver, store, now = intake
    accepted(receiver.submit(FIXTURE_KEY, body()))
    now[0] += timedelta(minutes=1)
    accepted(receiver.submit(FIXTURE_KEY, body(2)))
    first_day = now[0].date()
    assert set(store.blobs) == {LATEST}

    for day in range(1, 182):
        now[0] = UTC_START + timedelta(days=day)
        accepted(receiver.submit(FIXTURE_KEY, body(day + 2)))
        if day == 1:
            previous = saved(store, day_path(first_day))
            assert previous["snapshot"]["sequence"] == 2
            assert datetime.fromisoformat(previous["received_at"]).date() == first_day

    assert len(store.blobs) == 181
    assert set(store.blobs) == {LATEST, *(f"kpi-v1/31/day-{slot:03d}.json" for slot in range(180))}
    assert saved(store, day_path(first_day))["snapshot"]["sequence"] == 182
    assert saved(store, LATEST)["snapshot"]["sequence"] == 183


def test_concurrent_newer_publication_wins_instead_of_being_overwritten(intake):
    receiver, store, _ = intake

    def concurrent_publish(path):
        assert path == LATEST
        store.on_put = None
        concurrent = {"received_at": UTC_START.isoformat(), "snapshot": json.loads(body(2))}
        assert store.put(LATEST, json.dumps(concurrent).encode(), None)

    store.on_put = concurrent_publish
    assert receiver.submit(FIXTURE_KEY, body(1)) == (409, None)
    assert store.writes == 1
    assert saved(store, LATEST)["snapshot"]["sequence"] == 2


def test_failed_rollover_keeps_previously_accepted_data_and_can_retry(intake):
    receiver, store, now = intake
    accepted(receiver.submit(FIXTURE_KEY, body()))
    before = saved(store, LATEST)
    now[0] += timedelta(days=1)

    def unavailable(path):
        if path == LATEST:
            raise OSError("simulated cloud failure")

    store.on_put = unavailable
    assert receiver.submit(FIXTURE_KEY, body(2))[0] == 503
    assert saved(store, LATEST) == before
    assert saved(store, day_path(UTC_START.date())) == before

    store.on_put = None
    accepted(receiver.submit(FIXTURE_KEY, body(2)))
    assert saved(store, day_path(UTC_START.date())) == before
    assert saved(store, LATEST)["snapshot"]["sequence"] == 2


@pytest.fixture(scope="module")
def public_receiver_type():
    receiver = runpy.run_path(str(RECEIVER)).get("PublicReceiver")
    assert receiver is not None, "Missing public KPI receiver"
    return receiver


@pytest.fixture
def public_intake(public_receiver_type):
    store = ConditionalStore()
    now = [UTC_START]
    return public_receiver_type(store, lambda: now[0]), store, now


def test_public_first_upload_registers_and_saves_then_reuses_the_slot(public_intake):
    receiver, store, now = public_intake
    original = public_body()
    assert receiver.submit(public_key(), original.ljust(MAX_BODY)) == (202, None)
    assert set(store.blobs) == {PUBLIC_ADMISSIONS, PUBLIC_LATEST}
    assert saved(store, PUBLIC_LATEST)["snapshot"] == json.loads(original)
    admission = store.blobs[PUBLIC_ADMISSIONS]
    assert public_key().encode("ascii") not in admission[0]
    assert all(public_key().encode("ascii") not in data for data, _ in store.blobs.values())

    assert receiver.submit(public_key(), original) == (200, None)
    assert receiver.submit(public_key(), public_body(sequence=2)) == (429, 60)
    assert store.writes == 2
    now[0] += timedelta(seconds=60)
    assert receiver.submit(public_key(), public_body(sequence=2)) == (202, None)
    assert receiver.submit(public_key(), original) == (409, None)
    assert store.blobs[PUBLIC_ADMISSIONS] == admission
    now[0] += timedelta(days=1)
    assert receiver.submit(public_key(), public_body(sequence=3)) == (202, None)
    day_slot = UTC_START.date().toordinal() % 180
    assert saved(store, f"kpi-public-v1/000/day-{day_slot:03d}.json")["snapshot"] == json.loads(public_body(sequence=2))


def test_public_model_snapshot_uses_independent_prefix_and_same_key_identity(public_intake):
    receiver, store, _ = public_intake
    payload = model_body(source=str(UUID(bytes=hashlib.sha256(
        b"kiss-kpi-v1\0" + public_key().encode("ascii")).digest()[:16], version=4)))
    assert receiver.submit_model(public_key(), payload) == (202, None)
    assert "kpi-public-model-v1/000/latest.json" in store.blobs
    assert "kpi-public-v1/000/latest.json" not in store.blobs
    assert saved(store, "kpi-public-model-v1/000/latest.json")["snapshot"] == json.loads(payload)


@pytest.mark.parametrize(("key", "payload", "expected"), [
    (None, public_body(), 401),
    ("A" * 42 + "!", public_body(), 401),
    (public_key(1), public_body(), 403),
    (public_key(), b"{", 400),
    (public_key(), public_body().replace(b'"sequence": 1', b'"sequence": 1, "sequence": 1'), 400),
    (public_key(), public_body().replace(b'"verified": 1', b'"verified": 2'), 400),
    (public_key(), public_body().ljust(MAX_BODY + 1), 413),
])
def test_invalid_public_posts_do_not_consult_storage(public_intake, key, payload, expected):
    receiver, store, _ = public_intake
    assert receiver.submit(key, payload) == (expected, None)
    assert store.reads == store.writes == 0


def test_daily_admission_cas_preserves_concurrent_winner_and_resets_at_utc_day(public_intake):
    receiver, store, now = public_intake
    for source in range(15):
        assert receiver.submit(public_key(source), public_body(source)) == (202, None)

    def occupy_final_daily_slot(path):
        assert path == PUBLIC_ADMISSIONS
        store.on_put = None
        assert receiver.submit(public_key(15), public_body(15)) == (202, None)

    store.on_put = occupy_final_daily_slot
    assert receiver.submit(public_key(16), public_body(16))[0] == 429
    assert receiver.submit(public_key(15), public_body(15)) == (200, None)
    assert len(store.blobs) == 17

    now[0] += timedelta(minutes=2)
    assert receiver.submit(public_key(16), public_body(16)) == (202, None)
    assert saved(store, "kpi-public-v1/016/latest.json")["snapshot"] == json.loads(public_body(16))


def test_total_public_capacity_stays_bounded_across_utc_days(public_intake):
    receiver, store, now = public_intake
    for source in range(128):
        now[0] = UTC_START + timedelta(days=source // 16)
        assert receiver.submit(public_key(source), public_body(source)) == (202, None)

    now[0] += timedelta(days=1)
    assert receiver.submit(public_key(128), public_body(128))[0] == 429
    assert set(store.blobs) == {
        PUBLIC_ADMISSIONS, *(f"kpi-public-v1/{source:03d}/latest.json" for source in range(128)),
    }
    assert receiver.submit(public_key(), public_body(sequence=2)) == (202, None)


def test_corrupt_public_admissions_fail_closed(public_intake):
    receiver, store, _ = public_intake
    store.blobs[PUBLIC_ADMISSIONS] = (b"not JSON", "initial")
    assert receiver.submit(public_key(), public_body())[0] == 503
    assert store.writes == 0
