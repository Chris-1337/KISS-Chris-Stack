"""Accept bounded KPI snapshots and archive their last UTC-day state."""

from datetime import date, datetime, time, timezone
from hashlib import sha256
from hmac import compare_digest
import json
from math import ceil
from pathlib import Path
import re
import runpy
from uuid import UUID


MAX_BODY = 256 * 1024
MAX_STORED = MAX_BODY + 128
SOURCE_SLOTS = 32
PUBLIC_SOURCE_SLOTS = 128
PUBLIC_DAILY_ADMISSIONS = 16
PUBLIC_ADMISSIONS_PATH = "kpi-public-admission-v1.json"
MAX_ADMISSION_BYTES = 8 * 1024
PUBLIC_KEY = re.compile(r"[A-Za-z0-9_-]{43}")
HISTORY_DAYS = 180
SECONDS_BETWEEN_UPDATES = 60
CAS_ATTEMPTS = 4

ROOT = next(path for path in Path(__file__).resolve().parents if (path / "scripts/kpi.py").is_file())
KPI = runpy.run_path(str(ROOT / "scripts/kpi.py"))
UNIQUE_KEYS = KPI["CONFIG"]["unique_object"]
VALIDATE_WORKFLOW = KPI["validate_snapshot"]
VALIDATE_MODEL = KPI["validate_model_snapshot"]


def load_json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=UNIQUE_KEYS)


def enrollment(registry):
    if not isinstance(registry, dict) or len(registry) > SOURCE_SLOTS:
        raise ValueError("Invalid KPI enrollment registry")
    slots = set()
    digests = set()
    entries = []
    for source, item in registry.items():
        if not isinstance(source, str) or str(UUID(source)) != source:
            raise ValueError("Invalid enrolled source")
        if not isinstance(item, dict) or item.keys() != {"slot", "key_sha256"}:
            raise ValueError("Invalid KPI enrollment")
        slot, digest = item["slot"], item["key_sha256"]
        if type(slot) is not int or not 0 <= slot < SOURCE_SLOTS or slot in slots:
            raise ValueError("Invalid or duplicate source slot")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or digest in digests:
            raise ValueError("Invalid or duplicate enrollment digest")
        entries.append((source, slot, digest))
        slots.add(slot)
        digests.add(digest)
    return entries


def stored(raw, source, validate):
    try:
        if len(raw) > MAX_STORED:
            raise ValueError("Stored snapshot exceeds the size limit")
        entry = load_json(raw)
        if not isinstance(entry, dict) or entry.keys() != {"received_at", "snapshot"}:
            raise ValueError("Invalid stored snapshot envelope")
        when = datetime.fromisoformat(entry["received_at"])
        if when.utcoffset() != timezone.utc.utcoffset(when):
            raise ValueError("Invalid stored receipt time")
        snapshot = entry["snapshot"]
        validate(snapshot)
        if snapshot["source_id"] != source:
            raise ValueError("Stored snapshot belongs to a different source")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise OSError("Invalid stored KPI data") from exc
    return when, snapshot


def compare_latest(previous, snapshot, elapsed):
    if snapshot["sequence"] == previous["sequence"] and snapshot == previous:
        return 200, None
    if snapshot["sequence"] <= previous["sequence"]:
        return 409, None
    if elapsed < SECONDS_BETWEEN_UPDATES:
        retry = min(SECONDS_BETWEEN_UPDATES, ceil(SECONDS_BETWEEN_UPDATES - elapsed))
        return 429, retry
    return None


def load_snapshot(raw, validate):
    snapshot = load_json(raw)
    validate(snapshot)
    return snapshot


def archive_snapshot(store, prefix, then, previous, raw, validate):
    day = then.date()
    path = f"{prefix}/day-{day.toordinal() % HISTORY_DAYS:03d}.json"
    order = (day, previous["sequence"])
    for _ in range(CAS_ATTEMPTS):
        found = store.get(path)
        etag = None
        if found is not None:
            archive, etag = found
            earlier_at, earlier = stored(archive, previous["source_id"], validate)
            archived_order = (earlier_at.date(), earlier["sequence"])
            if archived_order == order and earlier != previous:
                raise OSError("Conflicting archived KPI sequence")
            if archived_order >= order:
                return
        if store.put(path, raw, etag):
            return
    raise OSError("KPI history publication contention")


def publish_snapshot(store, clock, prefix, snapshot, validate):
    source = snapshot["source_id"]
    latest = f"{prefix}/latest.json"
    for _ in range(CAS_ATTEMPTS):
        now = clock().astimezone(timezone.utc)
        current = store.get(latest)
        etag = None
        if current is not None:
            raw, etag = current
            then, previous = stored(raw, source, validate)
            response = compare_latest(previous, snapshot, (now - then).total_seconds())
            if response is not None:
                return response
            age = (now.date() - then.date()).days
            if 0 < age < HISTORY_DAYS:
                archive_snapshot(store, prefix, then, previous, raw, validate)
        entry = {"received_at": now.isoformat(), "snapshot": snapshot}
        data = json.dumps(entry, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if store.put(latest, data, etag):
            return 202, None
    return 503, None


class Receiver:
    def __init__(self, store, registry, clock):
        self.store = store
        self.enrollments = enrollment(registry)
        self.clock = clock

    def submit(self, token, raw_bytes):
        return self._submit(token, raw_bytes, "kpi-v1", VALIDATE_WORKFLOW)

    def submit_model(self, token, raw_bytes):
        return self._submit(token, raw_bytes, "kpi-model-v1", VALIDATE_MODEL)

    def _submit(self, token, raw_bytes, prefix, validate):
        accepted = self._match(token)
        if accepted is None:
            return 401, None
        if len(raw_bytes) > MAX_BODY:
            return 413, None
        try:
            snapshot = load_snapshot(raw_bytes, validate)
        except (ValueError, RecursionError):
            return 400, None
        source, slot = accepted
        if snapshot["source_id"] != source:
            return 403, None
        try:
            return publish_snapshot(self.store, self.clock, f"{prefix}/{slot:02d}", snapshot, validate)
        except OSError:
            return 503, None

    def _match(self, token):
        if not isinstance(token, str) or not 1 <= len(token) <= 256 or not token.isascii():
            return None
        key_digest = sha256(token.encode("ascii")).hexdigest()
        return next(((source, slot) for source, slot, digest in self.enrollments
                     if compare_digest(key_digest, digest)), None)


def public_admissions(raw, today):
    if len(raw) > MAX_ADMISSION_BYTES:
        raise ValueError("Public KPI admissions exceed their size limit")
    entry = load_json(raw)
    if not isinstance(entry, dict) or entry.keys() != {"day", "admitted", "sources"}:
        raise ValueError("Invalid public KPI admissions")
    day = date.fromisoformat(entry["day"])
    sources, count = entry["sources"], entry["admitted"]
    if (day > today or day.isoformat() != entry["day"] or not isinstance(sources, dict)
            or len(sources) > PUBLIC_SOURCE_SLOTS or type(count) is not int
            or not 0 <= count <= min(PUBLIC_DAILY_ADMISSIONS, len(sources))):
        raise ValueError("Invalid public KPI admission limits")
    slots = set()
    for source, slot in sources.items():
        if (str(UUID(source, version=4)) != source or type(slot) is not int
                or not 0 <= slot < PUBLIC_SOURCE_SLOTS or slot in slots):
            raise ValueError("Invalid public KPI source slot")
        slots.add(slot)
    return sources, slots, count if day == today else 0


def reserve_public_slot(store, clock, source):
    for _ in range(CAS_ATTEMPTS):
        current = store.get(PUBLIC_ADMISSIONS_PATH)
        now = clock().astimezone(timezone.utc)
        today = now.date()
        sources, slots, count, etag = {}, set(), 0, None
        if current is not None:
            raw, etag = current
            sources, slots, count = public_admissions(raw, today)
        if source in sources:
            return sources[source], None
        if len(slots) == PUBLIC_SOURCE_SLOTS:
            return None, None
        if count == PUBLIC_DAILY_ADMISSIONS:
            midnight = datetime.combine(today, time.min, timezone.utc)
            return None, ceil(86400 - (now - midnight).total_seconds())

        # A slot stays assigned for the pilot so its retained history keeps one source.
        slot = next(slot for slot in range(PUBLIC_SOURCE_SLOTS) if slot not in slots)
        sources[source] = slot
        updated = {"day": today.isoformat(), "admitted": count + 1, "sources": sources}
        if store.put(PUBLIC_ADMISSIONS_PATH, json.dumps(updated, separators=(",", ":")).encode("ascii"), etag):
            return slot, None
    raise OSError("Public KPI admission contention")


class PublicReceiver:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock

    def submit(self, token, raw_bytes):
        return self._submit(token, raw_bytes, "kpi-public-v1", VALIDATE_WORKFLOW)

    def submit_model(self, token, raw_bytes):
        return self._submit(token, raw_bytes, "kpi-public-model-v1", VALIDATE_MODEL)

    def _submit(self, token, raw_bytes, prefix, validate):
        if not isinstance(token, str) or not PUBLIC_KEY.fullmatch(token):
            return 401, None
        if len(raw_bytes) > MAX_BODY:
            return 413, None
        try:
            snapshot = load_snapshot(raw_bytes, validate)
        except (ValueError, RecursionError):
            return 400, None
        digest = sha256(b"kiss-kpi-v1\0" + token.encode("ascii")).digest()
        source = str(UUID(bytes=digest[:16], version=4))
        if not compare_digest(snapshot["source_id"], source):
            return 403, None
        try:
            slot, retry_after = reserve_public_slot(self.store, self.clock, source)
            if slot is None:
                return 429, retry_after
            return publish_snapshot(self.store, self.clock, f"{prefix}/{slot:03d}", snapshot, validate)
        except (OSError, TypeError, ValueError, RecursionError):
            return 503, None
