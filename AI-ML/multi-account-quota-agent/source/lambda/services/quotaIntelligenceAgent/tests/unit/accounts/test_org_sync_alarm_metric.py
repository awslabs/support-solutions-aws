# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""OrgSyncFailedAlarm reads the OrgSyncFailed series WITHOUT a dimension.

An EMF line that names dimensions publishes only the dimensioned series (observability.metrics.emit_metric), so a sync that
ended in an error or partially must also print a line with an empty dimension set, or the alarm would never see a data point and
would stay in OK for ever (its missing data counts as not breaching).
"""

import json

from tests.unit.accounts.test_org_sync import audit, make_syncer, registered, run, syncer, verifier  # noqa: F401,F811  (fixtures)


def published_series(output):
    """metric name -> list of dimension-name tuples, one per series that the printed EMF lines publish."""
    series = {}
    for line in output.splitlines():
        if not line.startswith('{"_aws"'):
            continue
        for directive in json.loads(line)['_aws']['CloudWatchMetrics']:
            for dimensions in directive['Dimensions']:
                for metric in directive['Metrics']:
                    series.setdefault(metric['Name'], []).append(tuple(dimensions))
    return series


class Broken:
    def snapshot(self, known, **kwargs):
        raise RuntimeError('listing failed')


def test_a_failed_sync_publishes_the_failure_metric_with_and_without_the_organization_dimension(
        orgs, org, registered, audit, verifier, clock, capsys):
    syncer = make_syncer(orgs, org, audit, verifier, clock, directory_factory=lambda item, ctx: Broken())

    result = run(syncer, orgs, org.org_id)

    series = published_series(capsys.readouterr().out)
    assert result.status == 'error'
    assert () in series['OrgSyncFailed'], 'OrgSyncFailedAlarm has no dimension: it needs the undimensioned series'
    assert ('OrgId',) in series['OrgSyncFailed']


def test_a_partial_sync_publishes_the_undimensioned_failure_metric(orgs, org, registered, audit, verifier, clock, capsys,
                                                                  monkeypatch):
    monkeypatch.setenv('ORG_MAX_MEMBERS', '3')            # the cap forces a partial sync
    capped = make_syncer(orgs, org, audit, verifier, clock)

    result = run(capped, orgs, org.org_id, import_=True)

    series = published_series(capsys.readouterr().out)
    assert result.status == 'partial', result.status
    assert () in series['OrgSyncFailed'] and ('OrgId',) in series['OrgSyncFailed']


def test_a_clean_sync_publishes_no_failure_metric_at_all(orgs, org, registered, syncer, capsys):
    result = run(syncer, orgs, org.org_id, import_=True)

    series = published_series(capsys.readouterr().out)
    assert result.status == 'ok' and 'OrgSyncFailed' not in series
    assert series['OrgSyncDurationMs'] == [('OrgId',)]
