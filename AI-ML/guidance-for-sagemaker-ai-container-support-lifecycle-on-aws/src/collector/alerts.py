# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Alert on band transitions into RUNWAY / PAST_EOL, not on every run.

An image is alertable when its band is RUNWAY or PAST_EOL *and* differs from the
band recorded for it on the previous run (a transition). Steady-state images in
the same band do not re-alert — that is the dedupe. All transitions in a run are
collected into a single SNS message rather than one message per image.

The new state is written only after the message is published. If the publish fails, the state
stays as it was, so the next run finds the same transitions and sends the alert again. An alert can
repeat after a failure, but it is never lost.

Containers that cannot be judged because the End of Life data is out of date are not alerts and do
not change the recorded state. One separate message tells you when the data goes out of date, so a
fleet that turns to "not judged" does not go quiet without a word.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from .inventory import latest_location

ALERT_BANDS = ("PAST_EOL", "RUNWAY")
# The reason a record carries when the End of Life data is older than MetadataMaxAgeDays.
STALE_REASON = "stale-metadata"
# State key for the data freshness, kept next to the image keys. No image key can equal it.
DATA_STATE_KEY = "eol-data-status"


def image_key(record: dict[str, Any]) -> str:
    """Stable identity for an image occurrence, used as the state key."""
    return "|".join(
        [
            str(record.get("target_account") or "self"),
            str(record.get("target_region") or record.get("region") or ""),
            str(record.get("source_type") or ""),
            str(record.get("source_name") or ""),
            str(record.get("image_uri") or ""),
        ]
    )


def detect_transitions(
    records: list[dict[str, Any]], previous: dict[str, str]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Return the records that just moved into an alert band, and the state to record afterwards.

    Records that are not judged because the data is out of date keep the band recorded for them. If
    they took the new "unknown" band instead, every container would alert again once the data is
    refreshed.
    """
    transitions: list[dict[str, Any]] = []
    new_state: dict[str, str] = {}
    for record in records:
        if record.get("reason") == STALE_REASON:
            continue
        key = image_key(record)
        band = record.get("band", "UNKNOWN")
        new_state[key] = band
        if band in ALERT_BANDS and previous.get(key) != band:
            transitions.append(record)
    return transitions, new_state


TOP_URGENT = 5
RULE = "=" * 64
THIN = "-" * 64
def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"
def _entry(number: int, record: dict[str, Any], *, new: bool = False) -> list[str]:
    """One container as a short block. The email is plain text, so emphasis is done with capitals."""
    days = record.get("days_to_eol")
    when = f"{-days} DAYS PAST EOP" if isinstance(days, int) and days < 0 else f"EOP IN {days} DAYS"
    move_to = record.get("recommended_image") or record.get("recommended_target")
    account = record.get("target_account") or "self"
    region = record.get("target_region") or record.get("region") or "?"
    lines = [
        f"{number}. [{record.get('band')}] {record.get('source_type')} {record.get('source_name')}"
        + ("  (NEW)" if new else ""),
        f"   Account {account}, {region}",
        f"   Current image: {record.get('image_uri')}",
        f"   {when}",
    ]
    if move_to:
        lines.append(f"   RECOMMENDATION: move to {move_to}")
    if record.get("caveat"):
        lines.append(f"   NOTE: {record['caveat']}")
    return lines + [""]
def _urgent(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (r for r in records if r.get("band") in ALERT_BANDS),
        key=lambda r: (ALERT_BANDS.index(r["band"]), r.get("days_to_eol") or 0),
    )[:TOP_URGENT]
def summarize(records: list[dict[str, Any]], report_location: str | None = None) -> list[str]:
    """The counts for the whole fleet, and the most urgent containers."""
    counts = {"PAST_EOL": 0, "RUNWAY": 0, "SUPPORTED": 0, "UNKNOWN": 0}
    for record in records:
        band = record.get("band", "UNKNOWN")
        counts[band] = counts.get(band, 0) + 1
    lines = [
        f"{_plural(len(records), 'image')} scanned: {counts['PAST_EOL']} past EOP, "
        f"{counts['RUNWAY']} approaching, {counts['SUPPORTED']} supported, {counts['UNKNOWN']} not judged.",
    ]
    return lines
def format_alert(
    transitions: list[dict[str, Any]],
    run_time: datetime,
    records: list[dict[str, Any]] | None = None,
    report_location: str | None = None,
) -> tuple[str, str]:
    """Build the SNS subject and body for a set of transitions.

    With ``records`` (the whole fleet), the body opens with the report location, then the counts, then the most
    urgent containers, each as its own block with its recommendation on its own line. SNS sends email as plain
    text, so bold and headings are not available; capitals and rules mark what matters.
    """
    past = sum(1 for t in transitions if t.get("band") == "PAST_EOL")
    runway = sum(1 for t in transitions if t.get("band") == "RUNWAY")
    subject = f"SageMaker AI container EOP: {past} past-EOP, {runway} approaching"[:100]
    ordered = sorted(transitions, key=lambda r: (r.get("band", ""), r.get("days_to_eol") or 0))
    if records is None:
        lines = [
            f"SageMaker AI container End of Patch alert ({run_time.date().isoformat()})",
            f"{len(transitions)} container(s) transitioned into an alert band.",
            "",
        ]
        for t in ordered:
            account = t.get("target_account") or "self"
            region = t.get("target_region") or t.get("region") or "?"
            lines.append(
                f"[{t.get('band')}] {t.get('image_uri')} "
                f"(account {account}, {region}, {t.get('source_type')} {t.get('source_name')}) "
                f"days_to_eol={t.get('days_to_eol')}, recommended={t.get('recommended_target')}"
                + (f", recommended_image={t['recommended_image']}" if t.get("recommended_image") else "")
            )
        return subject, "\n".join(lines)

    new_keys = {image_key(t) for t in transitions}
    urgent = _urgent(records)
    shown = {image_key(r) for r in urgent}
    lines = []
    if report_location:
        lines += [f"FULL REPORT (CSV): {report_location}", RULE, ""]
    lines += [
        f"SageMaker AI container End of Patch alert, {run_time.date().isoformat()}",
        *summarize(records),
        f"{_plural(len(transitions), 'container')} moved into an alert band in this run.",
        "",
    ]
    if urgent:
        lines += [f"MOST URGENT (up to {TOP_URGENT})", THIN]
        # When every listed container is new, a tag on each one says nothing.
        mark_new = any(image_key(r) not in new_keys for r in urgent)
        for number, record in enumerate(urgent, start=1):
            lines += _entry(number, record, new=mark_new and image_key(record) in new_keys)
    others = [t for t in ordered if image_key(t) not in shown]
    if others:
        lines += ["ALSO NEW IN THIS RUN", THIN]
        for number, record in enumerate(others, start=1):
            lines += _entry(number, record, new=True)
    return subject, "\n".join(lines).rstrip("\n")
def format_stale_notice(stale: list[dict[str, Any]], max_age_days: int, run_time: datetime) -> tuple[str, str]:
    """The message that says the End of Life data is out of date, and what to do about it."""
    snapshot = next((r.get("metadata_snapshot_date") for r in stale if r.get("metadata_snapshot_date")), "unknown")
    subject = "SageMaker AI container EOP: data is out of date, containers cannot be judged"
    lines = [
        f"SageMaker AI container End of Patch data warning, {run_time.date().isoformat()}",
        "",
        f"{_plural(len(stale), 'container')} could not be judged in this run, because the End of Patch data is older "
        f"than the {max_age_days}-day limit (data snapshot {snapshot}).",
        "Until the data is current, these containers are reported as UNKNOWN. A container that is past "
        "End of Patch is not flagged while the data is out of date.",
        "",
        "TO FIX: set EnableDataRefresh to true, or redeploy the stack from the latest release of this Guidance.",
        "You get this message once. It is sent again only after the data has been current and goes out of date again.",
    ]
    return subject, "\n".join(lines)


def process_alerts(
    records: list[dict[str, Any]],
    settings: Any,
    *,
    run_time: datetime,
    state_store: Any,
    sns_client: Any | None = None,
) -> list[dict[str, Any]]:
    """Detect transitions, publish the alerts, then record the new state.

    Publishes one SNS alert for the transitions, if any, and one notice when the End of Life data has
    just gone out of date. The state is written last, so a failed publish is retried on the next run.
    Returns the list of transitions (empty when nothing changed).
    """
    stale = [r for r in records if r.get("reason") == STALE_REASON]
    keys = [image_key(r) for r in records if r.get("reason") != STALE_REASON]
    previous = state_store.get_bands(keys + [DATA_STATE_KEY])
    transitions, new_state = detect_transitions(records, previous)
    data_status = "STALE" if stale else "CURRENT"
    if records:
        new_state[DATA_STATE_KEY] = data_status
    can_publish = bool(settings.alert_topic_arn and sns_client is not None)
    if transitions and can_publish:
        location = latest_location(settings.inventory_bucket) if settings.inventory_bucket else None
        subject, body = format_alert(transitions, run_time, records, location)
        sns_client.publish(TopicArn=settings.alert_topic_arn, Subject=subject, Message=body)
    if stale and previous.get(DATA_STATE_KEY) != "STALE" and can_publish:
        subject, body = format_stale_notice(stale, settings.metadata_max_age_days, run_time)
        sns_client.publish(TopicArn=settings.alert_topic_arn, Subject=subject, Message=body)
    if new_state:
        state_store.put_bands(new_state, run_time)
    return transitions
