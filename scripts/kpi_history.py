#!/usr/bin/env python3
"""Report daily as-of KPI values from downloaded Azure history envelopes."""

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import stat
import time

import kpi


RETENTION_DAYS = 180
APPROVED_PREFIX = "kpi-v1"
PUBLIC_PREFIX = "kpi-public-v1"
APPROVED_MODEL_PREFIX = "kpi-model-v1"
PUBLIC_MODEL_PREFIX = "kpi-public-model-v1"
SOURCE_LAYOUTS = {
    APPROVED_PREFIX: (32, 2), PUBLIC_PREFIX: (128, 3),
    APPROVED_MODEL_PREFIX: (32, 2), PUBLIC_MODEL_PREFIX: (128, 3),
}
MODEL_PREFIXES = (APPROVED_MODEL_PREFIX, PUBLIC_MODEL_PREFIX)
MAX_ENVELOPE_BYTES = kpi.MAX_UPLOAD_BYTES + 128


@dataclass(frozen=True)
class Archive:
    path: Path
    sequence: int
    digest: bytes


def file_kind(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise ValueError(f"Links are not allowed in KPI history: {path.name}")
    return stat.S_IFMT(info.st_mode)


def archive_paths(path):
    kind = file_kind(path)
    if kind == stat.S_IFREG:
        namespace = path.parent.parent.name
        if namespace not in SOURCE_LAYOUTS:
            namespace = APPROVED_PREFIX
        yield path, namespace, None, None
        return
    if kind != stat.S_IFDIR:
        raise ValueError("History input must be an existing envelope or directory")

    namespaces = (path.name,) if path.name in SOURCE_LAYOUTS else SOURCE_LAYOUTS
    for namespace in namespaces:
        prefix = path if path.name == namespace else path / namespace
        yield from prefix_paths(prefix, *SOURCE_LAYOUTS[namespace])


def prefix_paths(prefix, source_slots, width):
    prefix_kind = file_kind(prefix)
    if prefix_kind is None:
        return
    if prefix_kind != stat.S_IFDIR:
        raise ValueError(f"The {prefix.name} history prefix must be a directory")

    entries = [("latest.json", None)] + [(f"day-{slot:03d}.json", slot) for slot in range(RETENTION_DAYS)]
    for source_slot in range(source_slots):
        source = prefix / f"{source_slot:0{width}d}"
        source_kind = file_kind(source)
        if source_kind is None:
            continue
        if source_kind != stat.S_IFDIR:
            raise ValueError(f"History source must be a directory: {source.name}")
        for name, day_slot in entries:
            archive_path = source / name
            if file_kind(archive_path) is not None:
                yield archive_path, prefix.name, source_slot, day_slot


def utc_receipt_day(value):
    if not isinstance(value, str):
        raise ValueError("Historical receipt must be an ISO UTC timestamp")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    received = datetime.fromisoformat(value)
    if received.utcoffset() != timedelta(0):
        raise ValueError("Historical receipt must be an ISO UTC timestamp")
    return received.date()


def read_envelope(path, namespace):
    if file_kind(path) != stat.S_IFREG:
        raise ValueError(f"History envelope must be a regular file: {path.name}")
    with path.open("rb") as handle:
        data = handle.read(MAX_ENVELOPE_BYTES + 1)
    if len(data) > MAX_ENVELOPE_BYTES:
        raise ValueError(f"History envelope exceeds the supported size: {path.name}")

    envelope = json.loads(data, object_pairs_hook=kpi.CONFIG["unique_object"])
    if not isinstance(envelope, dict) or envelope.keys() != {"received_at", "snapshot"}:
        raise ValueError("Invalid history envelope fields")
    snapshot = envelope["snapshot"]
    validate = kpi.validate_model_snapshot if namespace in MODEL_PREFIXES else kpi.validate_snapshot
    validate(snapshot)
    day = utc_receipt_day(envelope["received_at"])
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return day, snapshot, hashlib.sha256(canonical).digest()


def check_receipt_day(day, slot, today, path):
    if slot is not None and slot != day.toordinal() % RETENTION_DAYS:
        raise ValueError(f"Receipt date does not match its history slot: {path.name}")
    if day > today:
        raise ValueError(f"History envelope has a future receipt date: {path.name}")


def archive_index(path, oldest, today):
    daily = {}
    seen = {}
    enrolled = {}
    for entry, namespace, source_slot, day_slot in archive_paths(path):
        day, snapshot, digest = read_envelope(entry, namespace)
        check_receipt_day(day, day_slot, today, entry)
        if day < oldest:
            continue

        source = (namespace, snapshot["source_id"])
        sequence = snapshot["sequence"]
        if source_slot is not None and enrolled.setdefault((namespace, source_slot), source) != source:
            raise ValueError(f"Conflicting sources in retained history slot {entry.parent.name}")
        if seen.setdefault((source, sequence), digest) != digest:
            raise ValueError(f"Conflicting history snapshots at {entry.name}")
        sources = daily.setdefault(day, {})
        previous = sources.get(source)
        if previous is None or sequence > previous.sequence:
            sources[source] = Archive(entry, sequence, digest)
    return daily


def summarize_day(snapshots):
    pooled = kpi.pool_groups(snapshots)
    return [kpi.summarize(pooled[label]) for label in sorted(pooled)]


def day_report(day, latest):
    workflows, models = {}, {}
    for source, snapshot in latest.items():
        target = models if source[0] in MODEL_PREFIXES else workflows
        target[source] = snapshot
    report = {"day": day.isoformat(), "sources": len(workflows), "groups": summarize_day(workflows.values())}
    public_sources = sum(namespace == PUBLIC_PREFIX for namespace, _ in workflows)
    if public_sources:
        report["public_sources"] = public_sources
    if models:
        report["model_sources"] = len(models)
        report["model_groups"] = kpi.pool_model_groups(models.values())
        public_model_sources = sum(namespace == PUBLIC_MODEL_PREFIX for namespace, _ in models)
        if public_model_sources:
            report["public_model_sources"] = public_model_sources
    return report


def daily_reports(index, start, end):
    latest = {}
    reports = []
    for ordinal in range(min(min(index, default=start), start).toordinal(), end.toordinal() + 1):
        day = date.fromordinal(ordinal)
        for source, archive in index.get(day, {}).items():
            previous = latest.get(source)
            if previous is not None and previous["sequence"] >= archive.sequence:
                continue
            actual_day, snapshot, digest = read_envelope(archive.path, source[0])
            if actual_day != day or digest != archive.digest:
                raise ValueError(f"History envelope changed during reporting: {archive.path.name}")
            latest[source] = snapshot
        if day >= start:
            reports.append(day_report(day, latest))
    return reports


def iso_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Dates must use YYYY-MM-DD")
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="A history envelope or authorized download directory")
    parser.add_argument("--from", dest="start", required=True, type=iso_date, metavar="YYYY-MM-DD")
    parser.add_argument("--to", dest="end", required=True, type=iso_date, metavar="YYYY-MM-DD")
    args = parser.parse_args()
    today = datetime.fromtimestamp(time.time(), tz=timezone.utc).date()
    oldest = today - timedelta(days=RETENTION_DAYS - 1)
    if not oldest <= args.start <= args.end <= today:
        parser.error(f"Select ordered UTC dates between {oldest} and {today}")
    try:
        index = archive_index(args.path, oldest, today)
        print(json.dumps({"days": daily_reports(index, args.start, args.end)}, indent=2))
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
