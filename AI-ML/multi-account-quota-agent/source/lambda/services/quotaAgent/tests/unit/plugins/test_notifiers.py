# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import urllib.error

import pytest
from botocore.stub import ANY

from src.plugins import NotifyResult
from src.plugins.builtin.eventbridge_notifier import EventBridgeNotifier
from src.plugins.builtin.slack_notifier import SlackNotifier, post_json
from src.plugins.builtin.sns_notifier import SnsNotifier

TOPIC = 'arn:aws:sns:eu-west-1:111122223333:multi-account-quota-agent-alerts'
WEBHOOK = 'https://hooks.slack.com/services/T000/B000/SECRETSECRET'


# ---------------------------------------------------------------- SNS

def test_sns_publishes_summary_and_findings_with_severity_attribute(factory, finding_factory):
    sns = factory.add('sns', 'eu-west-1')
    sns.add_response('publish', {'MessageId': 'm-1'}, {
        'TopicArn': TOPIC, 'Subject': 'Multi-Account Quota Agent: 2 quota finding(s), highest ERROR', 'Message': ANY,
        'MessageAttributes': {'severity': {'DataType': 'String', 'StringValue': 'ERROR'}}})
    notifier = SnsNotifier({'topic_arn': TOPIC}, clients=factory.hub_client)

    result = notifier.notify([finding_factory(), finding_factory(severity='ERROR', utilization=95.0)],
                             'Two quotas need attention.')

    assert result == NotifyResult('sns_notifier', True, 'published 2 finding(s)')
    assert factory.calls == [('sns', '', 'eu-west-1')]  # client built in the topic's own region
    sns.assert_no_pending_responses()


def test_sns_message_lists_most_severe_first_and_caps_the_list(factory, finding_factory):
    sns = factory.add('sns', 'eu-west-1')
    sent = {}
    original = factory.clients['sns'].publish
    factory.clients['sns'].publish = lambda **kw: (sent.update(kw), original(**kw))[1]
    sns.add_response('publish', {'MessageId': 'm'})
    findings = [finding_factory(utilization=80.0 + i % 5, title=f't{i}') for i in range(60)]
    findings.append(finding_factory(severity='ERROR', utilization=99.0, title='worst'))

    SnsNotifier({'topic_arn': TOPIC}, clients=factory.hub_client).notify(findings, 'sum')

    body = sent['Message']
    assert body.index('worst') < body.index('t0')
    assert '... and 11 more' in body


def test_sns_topic_from_environment(monkeypatch, factory, finding_factory):
    monkeypatch.setenv('ALERT_TOPIC_ARN', TOPIC)
    factory.add('sns', 'eu-west-1').add_response('publish', {'MessageId': 'm'})
    assert SnsNotifier({}, clients=factory.hub_client).notify([finding_factory()], 's').delivered


def test_sns_without_topic_reports_not_delivered_and_unhealthy(monkeypatch, factory, finding_factory):
    monkeypatch.delenv('ALERT_TOPIC_ARN', raising=False)
    notifier = SnsNotifier({}, clients=factory.hub_client)
    with pytest.raises(ValueError, match='ALERT_TOPIC_ARN'):
        notifier.healthcheck()
    result = notifier.notify([finding_factory()], 's')
    assert not result.delivered and 'ALERT_TOPIC_ARN' in result.detail
    assert notifier.required_iam == []


def test_sns_publish_error_is_a_result_not_an_exception(factory, finding_factory):
    factory.add('sns', 'eu-west-1').add_client_error('publish', service_error_code='AuthorizationError',
                                                     http_status_code=403)
    result = SnsNotifier({'topic_arn': TOPIC}, clients=factory.hub_client).notify([finding_factory()], 's')
    assert result == NotifyResult('sns_notifier', False, 'SNS publish failed: AuthorizationError')


def test_sns_no_findings_sends_nothing(factory):
    result = SnsNotifier({'topic_arn': TOPIC}, clients=factory.hub_client).notify([], 's')
    assert not result.delivered and factory.calls == []


def test_sns_required_iam_is_scoped_to_the_topic():
    [statement] = SnsNotifier({'topic_arn': TOPIC}).required_iam
    assert statement['Action'] == ['sns:Publish'] and statement['Resource'] == TOPIC


# ---------------------------------------------------------------- EventBridge

def test_eventbridge_puts_summary_and_findings_in_batches_of_ten(factory, finding_factory):
    events = factory.add('events')
    for size in (10, 3):
        events.add_response('put_events', {'FailedEntryCount': 0, 'Entries': [{'EventId': 'e'}] * size},
                            {'Entries': ANY})
    sent = []
    original = factory.clients['events'].put_events
    factory.clients['events'].put_events = lambda **kw: (sent.append(kw['Entries']), original(**kw))[1]
    notifier = EventBridgeNotifier({'event_bus_name': 'quota-bus'}, clients=factory.hub_client)

    result = notifier.notify([finding_factory(quota_code=f'L-{i}') for i in range(12)], 'twelve findings')

    assert result == NotifyResult('eventbridge_notifier', True, 'put 13 events on bus quota-bus')
    assert [len(batch) for batch in sent] == [10, 3]
    first = sent[0][0]
    assert first['Source'] == 'multi-account-quota-agent' and first['DetailType'] == 'Multi-Account Quota Agent Scan Summary'
    assert first['EventBusName'] == 'quota-bus'
    assert json.loads(first['Detail'])['summary'] == 'twelve findings'
    finding_detail = json.loads(sent[0][1]['Detail'])
    assert finding_detail['quota_code'].startswith('L-') and finding_detail['links'] == []
    assert sent[0][1]['DetailType'] == 'Multi-Account Quota Agent Quota Finding'


def test_eventbridge_rejected_entries_are_reported(factory, finding_factory):
    factory.add('events').add_response('put_events', {'FailedEntryCount': 1, 'Entries': [
        {'EventId': 'e'}, {'ErrorCode': 'InternalFailure', 'ErrorMessage': 'x'}]}, {'Entries': ANY})
    result = EventBridgeNotifier({}, clients=factory.hub_client).notify([finding_factory()], 's')
    assert not result.delivered and '1 of 2 events were rejected' in result.detail


def test_eventbridge_api_error_is_a_result(factory, finding_factory):
    factory.add('events').add_client_error('put_events', service_error_code='ResourceNotFoundException',
                                           http_status_code=400)
    result = EventBridgeNotifier({'event_bus_name': 'missing'}, clients=factory.hub_client).notify(
        [finding_factory()], 's')
    assert result.detail == 'PutEvents failed: ResourceNotFoundException'


def test_eventbridge_defaults_and_iam():
    notifier = EventBridgeNotifier({})
    assert notifier.required_iam[0]['Resource'] == 'arn:aws:events:*:*:event-bus/default'
    assert notifier.required_iam[0]['Action'] == ['events:PutEvents']


# ---------------------------------------------------------------- Slack

class RecordingPost:
    def __init__(self, status=200, error=None):
        self.status, self.error, self.calls = status, error, []

    def __call__(self, url, body, timeout):
        self.calls.append((url, json.loads(body), timeout))
        if self.error:
            raise self.error
        return self.status


def _slack(factory, post=None, **kw):
    ssm = factory.add('ssm')
    ssm.add_response('get_parameter', {'Parameter': {'Name': '/qs/slack', 'Value': WEBHOOK}},
                     {'Name': '/qs/slack', 'WithDecryption': True})
    return SlackNotifier({'webhook_param': '/qs/slack'}, clients=factory.hub_client,
                         post=post or RecordingPost(), clock=kw.get('clock', lambda: 0.0)), ssm


def test_slack_posts_blocks_with_the_webhook_from_ssm(factory, finding_factory):
    post = RecordingPost()
    notifier, ssm = _slack(factory, post)

    result = notifier.notify([finding_factory(), finding_factory(
        severity='ERROR', title='Lambda <concurrency> & more', utilization=97.5,
        links=('https://console.aws.amazon.com/servicequotas', 'javascript:alert(1)'))],
        'Summary with <angle> & ampersand')

    assert result == NotifyResult('slack_notifier', True, 'posted 2 finding(s)')
    url, payload, timeout = post.calls[0]
    assert url == WEBHOOK and timeout == 5
    assert payload['text'] == 'Multi-Account Quota Agent: 2 quota finding(s), highest ERROR'
    types = [b['type'] for b in payload['blocks']]
    assert types[:3] == ['header', 'section', 'divider'] and types.count('section') == 3
    texts = json.dumps(payload)
    assert 'Summary with &lt;angle&gt; &amp; ampersand' in texts
    assert 'Lambda &lt;concurrency&gt; &amp; more' in texts
    assert '<https://console.aws.amazon.com/servicequotas|link>' in texts and 'javascript' not in texts
    assert payload['blocks'][3]['text']['text'].startswith(':rotating_light: *ERROR*')  # most severe first


def test_slack_caps_finding_blocks_and_notes_the_rest(factory, finding_factory):
    post = RecordingPost()
    notifier, _ = _slack(factory, post)
    notifier.notify([finding_factory(quota_code=f'L-{i}') for i in range(12)], 's')
    blocks = post.calls[0][1]['blocks']
    assert len(blocks) == 3 + 8 + 1
    assert 'and 4 more' in blocks[-1]['elements'][0]['text']


def test_slack_webhook_is_cached_then_refreshed(factory, finding_factory):
    now = [0.0]
    notifier, ssm = _slack(factory, clock=lambda: now[0])
    notifier.notify([finding_factory()], 's')
    notifier.notify([finding_factory()], 's')            # served from cache: no second SSM response queued
    ssm.assert_no_pending_responses()
    now[0] += 301
    ssm.add_response('get_parameter', {'Parameter': {'Name': '/qs/slack', 'Value': WEBHOOK}},
                     {'Name': '/qs/slack', 'WithDecryption': True})
    notifier.notify([finding_factory()], 's')
    ssm.assert_no_pending_responses()


@pytest.mark.parametrize('status, detail', [(404, 'Slack returned HTTP 404'), (500, 'Slack returned HTTP 500')])
def test_slack_non_200_is_not_delivered(factory, finding_factory, status, detail):
    notifier, _ = _slack(factory, RecordingPost(status=status))
    assert notifier.notify([finding_factory()], 's') == NotifyResult('slack_notifier', False, detail)


def test_slack_network_error_never_leaks_the_webhook(factory, finding_factory):
    error = urllib.error.URLError(f'cannot reach {WEBHOOK}')
    notifier, _ = _slack(factory, RecordingPost(error=error))
    result = notifier.notify([finding_factory()], 's')
    assert result == NotifyResult('slack_notifier', False, 'Slack request failed: URLError')
    assert 'SECRET' not in result.detail


def test_slack_parameter_errors_never_leak_and_are_results(factory, finding_factory):
    ssm = factory.add('ssm')
    ssm.add_client_error('get_parameter', service_error_code='ParameterNotFound', http_status_code=400)
    notifier = SlackNotifier({'webhook_param': '/qs/slack'}, clients=factory.hub_client, post=RecordingPost())
    result = notifier.notify([finding_factory()], 's')
    assert result == NotifyResult('slack_notifier', False, 'cannot read webhook parameter: ParameterNotFound')


@pytest.mark.parametrize('value', ['http://hooks.slack.com/services/x', 'https://evil.example.com/hook',
                                   'https://hooks.slack.com.evil.example.com/x', 'not a url'])
def test_slack_rejects_webhooks_outside_slack(factory, finding_factory, value):
    ssm = factory.add('ssm')
    ssm.add_response('get_parameter', {'Parameter': {'Name': '/qs/slack', 'Value': value}},
                     {'Name': '/qs/slack', 'WithDecryption': True})
    post = RecordingPost()
    notifier = SlackNotifier({'webhook_param': '/qs/slack'}, clients=factory.hub_client, post=post)
    with pytest.raises(ValueError, match='hooks.slack.com'):
        notifier.healthcheck()
    assert not notifier.notify([finding_factory()], 's').delivered and post.calls == []


def test_slack_without_parameter_setting_is_unhealthy(finding_factory):
    notifier = SlackNotifier({}, post=RecordingPost())
    with pytest.raises(ValueError, match='webhook_param'):
        notifier.healthcheck()
    assert notifier.required_iam == []
    assert not notifier.notify([finding_factory()], 's').delivered


def test_slack_healthcheck_reads_the_parameter(factory):
    notifier, ssm = _slack(factory)
    notifier.healthcheck()
    ssm.assert_no_pending_responses()


def test_slack_required_iam_names_the_parameter_and_kms_via_ssm():
    notifier = SlackNotifier({'webhook_param': '/multi-account-quota-agent/x/slack-webhook'})
    read, decrypt = notifier.required_iam
    assert read['Resource'] == 'arn:aws:ssm:*:*:parameter/multi-account-quota-agent/x/slack-webhook'
    assert decrypt['Action'] == ['kms:Decrypt']
    assert decrypt['Condition'] == {'StringLike': {'kms:ViaService': 'ssm.*.amazonaws.com'}}


def test_post_json_returns_status_and_maps_http_errors(monkeypatch):
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr('urllib.request.urlopen', lambda request, timeout: Response())
    assert post_json(WEBHOOK, b'{}', 5) == 200

    def raising(request, timeout):
        raise urllib.error.HTTPError(WEBHOOK, 403, 'forbidden', {}, None)

    monkeypatch.setattr('urllib.request.urlopen', raising)
    assert post_json(WEBHOOK, b'{}', 5) == 403


class _OkResponse:
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): return False


@pytest.mark.parametrize('url', [
    'http://hooks.slack.com/services/T/B/x',
    'file:///etc/passwd',
    'ftp://hooks.slack.com/x',
    'file://hooks.slack.com/x',
    'gopher://hooks.slack.com/x',
    'javascript:alert(1)',
    '',
    '   ',
    'hooks.slack.com/services/T/B/x',
    '//hooks.slack.com/x',
    'https://',
    'https:///services/T/B/x',
    None,
])
def test_post_json_refuses_anything_but_https_before_any_request(monkeypatch, url):
    calls = []
    monkeypatch.setattr('urllib.request.urlopen', lambda request, timeout: calls.append(request))
    with pytest.raises(urllib.error.URLError):
        post_json(url, b'{}', 5)
    assert calls == []


@pytest.mark.parametrize('url, expected', [
    (WEBHOOK, WEBHOOK),
    ('HTTPS://hooks.slack.com/services/T/B/x', 'HTTPS://hooks.slack.com/services/T/B/x'),
    ('  https://hooks.slack.com/services/T/B/x  ', 'https://hooks.slack.com/services/T/B/x'),
])
def test_post_json_accepts_https_and_sends_the_trimmed_url(monkeypatch, url, expected):
    seen = []
    monkeypatch.setattr('urllib.request.urlopen',
                        lambda request, timeout: (seen.append(request.full_url), _OkResponse())[1])
    assert post_json(url, b'{}', 5) == 200
    assert seen == [expected]


def test_slack_reports_a_refused_url_without_leaking_it(monkeypatch, factory, finding_factory):
    monkeypatch.setattr('urllib.request.urlopen',
                        lambda request, timeout: pytest.fail('urlopen must not be reached'))
    refused_url = 'file:///etc/passwd?key=LEAKCHECK'

    def post_other_url(url, body, timeout):
        return post_json(refused_url, body, timeout)

    notifier, _ = _slack(factory, post_other_url)
    result = notifier.notify([finding_factory()], 'summary')

    assert result == NotifyResult('slack_notifier', False, 'Slack request failed: URLError')
    assert 'LEAKCHECK' not in result.detail
