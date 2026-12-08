# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import datetime, timezone

from src.collector.alerts import format_alert, image_key, process_alerts
from src.collector.config import Settings
from src.collector.state import InMemoryStateStore

RUN = datetime(2026, 11, 3, tzinfo=timezone.utc)


def _rec(band, name, image="763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.36.0-lmi"):
    return {
        "band": band,
        "source_type": "endpoint",
        "source_name": name,
        "image_uri": image,
        "target_account": "111",
        "target_region": "us-east-1",
        "days_to_eol": 10,
        "recommended_target": "0.38.0",
    }


def _settings(topic="arn:aws:sns:us-east-1:111:eol"):
    return Settings(
        regions=("us-east-1",),
        spoke_role_arns=(),
        external_id=None,
        allowed_spoke_role_arn_pattern="",
        scan_self=True,
        metric_namespace="ns",
        metric_strategy="emf",
        alert_lead_days=90,
        metadata_max_age_days=30,
        alert_topic_arn=topic,
        max_retry_attempts=5,
        retry_mode="standard",
    )


class FakeSNS:
    def __init__(self):
        self.published = []

    def publish(self, **kwargs):
        self.published.append(kwargs)


def test_first_sighting_in_alert_band_is_a_transition():
    store, sns = InMemoryStateStore(), FakeSNS()
    recs = [_rec("PAST_EOL", "ep1"), _rec("RUNWAY", "ep2"), _rec("SUPPORTED", "ep3")]
    transitions = process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert {t["source_name"] for t in transitions} == {"ep1", "ep2"}
    assert len(sns.published) == 1
    assert "PAST_EOL" in sns.published[0]["Message"]


def test_no_realert_when_band_unchanged():
    store, sns = InMemoryStateStore(), FakeSNS()
    recs = [_rec("PAST_EOL", "ep1")]
    process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=sns)
    sns.published.clear()
    transitions = process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert transitions == []
    assert sns.published == []  # dedupe: steady state does not re-alert


def test_transition_into_worse_band_realerts():
    store, sns = InMemoryStateStore(), FakeSNS()
    process_alerts([_rec("RUNWAY", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    sns.published.clear()
    transitions = process_alerts(
        [_rec("PAST_EOL", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns
    )
    assert len(transitions) == 1 and transitions[0]["band"] == "PAST_EOL"
    assert len(sns.published) == 1


def test_recovery_then_regression_realerts():
    store, sns = InMemoryStateStore(), FakeSNS()
    process_alerts([_rec("PAST_EOL", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    process_alerts([_rec("SUPPORTED", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    sns.published.clear()
    transitions = process_alerts(
        [_rec("PAST_EOL", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns
    )
    assert len(transitions) == 1


def test_no_publish_without_topic_but_state_still_tracked():
    store, sns = InMemoryStateStore(), FakeSNS()
    transitions = process_alerts(
        [_rec("PAST_EOL", "ep1")], _settings(topic=None), run_time=RUN, state_store=store, sns_client=sns
    )
    assert len(transitions) == 1  # still detected and recorded
    assert sns.published == []  # but nothing published


def test_image_key_distinct_per_source():
    assert image_key(_rec("PAST_EOL", "ep1")) != image_key(_rec("PAST_EOL", "ep2"))
    assert image_key(_rec("PAST_EOL", "ep1")) == image_key(_rec("PAST_EOL", "ep1"))


def test_format_alert_subject_and_body():
    subject, body = format_alert([_rec("PAST_EOL", "ep1")], RUN)
    assert "past-EOP" in subject
    assert "ep1" in body


def test_shadow_and_production_variants_with_the_same_image_have_separate_state():
    from src.collector.alerts import image_key

    base = {"target_account": "123456789012", "target_region": "us-east-1", "source_name": "ep1", "image_uri": "x:1"}
    prod = image_key({**base, "source_type": "endpoint"})
    shadow = image_key({**base, "source_type": "endpoint-shadow"})
    assert prod != shadow
    # The production key is unchanged, so upgrading does not re-alert existing endpoints.
    assert prod == "123456789012|us-east-1|endpoint|ep1|x:1"


class FailingSNS:
    def publish(self, **kwargs):
        raise RuntimeError("publish failed")


def test_a_failed_publish_leaves_the_state_alone_so_the_alert_is_sent_on_the_next_run():
    import pytest

    store, sns = InMemoryStateStore(), FakeSNS()
    recs = [_rec("PAST_EOL", "ep1")]
    with pytest.raises(RuntimeError):
        process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=FailingSNS())
    assert store.get_bands([image_key(recs[0])]) == {}  # nothing recorded
    transitions = process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert len(transitions) == 1
    assert len(sns.published) == 1  # the alert was not lost


def _stale(name):
    return {**_rec("UNKNOWN", name), "reason": "stale-metadata", "metadata_snapshot_date": "2026-09-01"}


def test_stale_data_sends_one_notice_and_not_one_per_run():
    store, sns = InMemoryStateStore(), FakeSNS()
    recs = [_stale("ep1"), _stale("ep2")]
    assert process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=sns) == []
    assert len(sns.published) == 1
    notice = sns.published[0]
    assert "out of date" in notice["Subject"]
    assert "2 containers" in notice["Message"] and "2026-09-01" in notice["Message"]
    assert "EnableDataRefresh" in notice["Message"]
    process_alerts(recs, _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert len(sns.published) == 1  # the same condition does not repeat the notice


def test_a_failed_stale_notice_is_sent_again_on_the_next_run():
    import pytest

    store, sns = InMemoryStateStore(), FakeSNS()
    with pytest.raises(RuntimeError):
        process_alerts([_stale("ep1")], _settings(), run_time=RUN, state_store=store, sns_client=FailingSNS())
    process_alerts([_stale("ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert len(sns.published) == 1


def test_data_that_goes_out_of_date_again_sends_a_new_notice():
    store, sns = InMemoryStateStore(), FakeSNS()
    process_alerts([_stale("ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    process_alerts([_rec("SUPPORTED", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    process_alerts([_stale("ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert len(sns.published) == 2


def test_containers_that_were_already_alerted_do_not_alert_again_after_stale_data_is_refreshed():
    store, sns = InMemoryStateStore(), FakeSNS()
    process_alerts([_rec("PAST_EOL", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    process_alerts([_stale("ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    sns.published.clear()
    transitions = process_alerts([_rec("PAST_EOL", "ep1")], _settings(), run_time=RUN, state_store=store, sns_client=sns)
    assert transitions == [] and sns.published == []


def test_stale_data_without_a_topic_publishes_nothing():
    store, sns = InMemoryStateStore(), FakeSNS()
    process_alerts([_stale("ep1")], _settings(topic=None), run_time=RUN, state_store=store, sns_client=sns)
    assert sns.published == []


def test_an_empty_fleet_records_no_state():
    store, sns = InMemoryStateStore(), FakeSNS()
    assert process_alerts([], _settings(), run_time=RUN, state_store=store, sns_client=sns) == []
    assert store.get_bands(["eol-data-status"]) == {}
