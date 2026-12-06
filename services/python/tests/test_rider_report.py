import json
from datetime import datetime, timedelta, timezone
import httpx
import pytest
from unter import rider_report
from unter.rider_report import Summary
from test_rider_checks import QUIET, snapshot

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
WARNED = snapshot(**{'budget.this_month.reserved': 4500.0, 'policy.enabled': False})
GOOD = Summary(summary='Most riders are active. The budget is almost fully reserved and discounts are switched off.')


@pytest.fixture
def mcp(monkeypatch):
    """rider_snapshot answers with value['snapshot']; records every window it was asked for."""
    windows, value = [], {'snapshot': WARNED}
    async def read(start, end):
        windows.append((start, end))
        return value['snapshot']
    monkeypatch.setattr(rider_report, 'read_snapshot', read)
    return windows, value


@pytest.fixture
def model(monkeypatch):
    """The model's answer for the next build(); records every call."""
    calls, answer = [], {'value': GOOD}
    async def explain(snap, warnings, name):
        calls.append((snap, warnings, name))
        if isinstance(answer['value'], Exception):
            raise answer['value']
        return answer['value']
    monkeypatch.setattr(rider_report, 'explain', explain)
    return calls, answer


async def test_fake_mode_uses_the_template_and_no_model(mcp, model):
    built, tools = await rider_report.build('fake', 'gpt-test', NOW)
    assert tools == ['rider_snapshot'] and model[0] == []
    assert mcp[0] == [(NOW - timedelta(days=7), NOW)]
    assert built['kind'] == 'riders' and built['generated_at'] == '2026-12-05T12:00:00Z'
    assert built['explained_by'] == 'template' and built['model'] is None and 'fake' in built['note']
    assert [w['id'] for w in built['warnings']] == ['budget_pace', 'policy_off']
    assert built['window'] == WARNED['window'] and built['cohorts'] == WARNED['riders']
    assert built['discounts'] == WARNED['discounts'] and built['budget'] == WARNED['budget']
    assert built['policy'] == WARNED['policy'] and 'proposals' not in built, 'a rider report proposes nothing'


async def test_window_days_come_from_the_settings(mcp, model):
    await rider_report.build('fake', 'gpt-test', NOW, window_days=30)
    assert mcp[0] == [(NOW - timedelta(days=30), NOW)]


async def test_live_mode_uses_the_model_summary_and_keeps_the_numbers(mcp, model):
    built, _ = await rider_report.build('live', 'gpt-test', NOW)
    (seen, warnings, name), = model[0]
    assert seen == WARNED and name == 'gpt-test' and warnings == built['warnings']
    assert built['summary'] == GOOD.summary and built['explained_by'] == 'model' and built['model'] == 'gpt-test'
    assert built['note'] is None and built['budget'] == WARNED['budget']


@pytest.mark.parametrize('answer, note', [
    (Summary(summary='   '), 'non-blank'),
    (Summary(summary='x' * 2001), 'at most 2000'),
    (RuntimeError('secret request details'), 'RuntimeError'),
])
async def test_unusable_model_text_falls_back_to_the_template(mcp, model, answer, note):
    model[1]['value'] = answer
    built, _ = await rider_report.build('live', 'gpt-test', NOW)
    assert built['explained_by'] == 'template' and built['model'] is None
    assert built['summary'] == rider_report.template_summary(WARNED, built['warnings'])
    assert note in built['note'] and 'secret' not in built['note']


async def test_a_summary_of_exactly_2000_characters_is_kept(mcp, model):
    model[1]['value'] = Summary(summary='y' * 2000)
    built, _ = await rider_report.build('live', 'gpt-test', NOW)
    assert built['explained_by'] == 'model' and len(built['summary']) == 2000


def test_template_summary_states_the_totals_and_the_warnings():
    text = rider_report.template_summary(WARNED, [{'id': 'budget_pace', 'metrics': {}}, {'id': 'policy_off', 'metrics': {}}])
    assert text.startswith('200 riders: 100 active, 20 at risk, 15 eligible for a win-back discount, 25 gone.')
    assert 'Last month 100 riders rode; 20 reached Tier 1 and 10 Tier 2.' in text
    assert 'In the last 7 days: 6 win-back and 30 loyalty discounts granted, 50 discounted trips costing 100.00 RON.' in text
    assert "300.00 RON spent and 4,500.00 RON reserved of 5,000.00 RON, 3,500.00 RON left." in text
    assert 'Discounts are switched off.' in text
    assert text.endswith('Warnings: the monthly budget is filling up; discounts are switched off while riders qualify.')
    assert rider_report.template_summary(QUIET, []).endswith('No warnings.')


def test_template_names_a_repeated_warning_once():
    text = rider_report.template_summary(QUIET, [{'id': 'cap_binding', 'metrics': {}}] * 2)
    assert text.count('cap limits') == 1


def test_model_input_is_totals_and_warnings_only():
    warnings = [{'id': 'policy_off', 'metrics': {'winback_eligible': 15}}]
    sent = json.loads(rider_report.model_input(WARNED, warnings))
    assert set(sent) == {'window', 'riders', 'discounts', 'budget', 'policy', 'warnings'}
    assert sent['warnings'] == warnings and sent['riders'] == WARNED['riders']


def test_run_result_is_the_summary_with_a_pointer_to_the_report():
    built = {'summary': 'All quiet.', 'warnings': [{'id': 'policy_off', 'metrics': {}}], 'explained_by': 'template'}
    assert rider_report.run_result('r1', built) == 'All quiet.\n\nRider report r1: 1 warning(s), text by template.'


async def test_explain_makes_one_structured_call_without_tools(monkeypatch):
    """The real Agno path against a fake OpenAI endpoint: one request, JSON schema output, no tools."""
    sent = []
    def openai(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'id': 'c', 'object': 'chat.completion', 'created': 0, 'model': 'gpt-test',
                                         'choices': [{'index': 0, 'finish_reason': 'stop',
                                                      'message': {'role': 'assistant', 'content': GOOD.model_dump_json()}}],
                                         'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}})
    real = rider_report.CappedModel
    monkeypatch.setattr(rider_report, 'CappedModel', lambda **kw: real(
        **kw, api_key='test', http_client=httpx.AsyncClient(transport=httpx.MockTransport(openai))))
    assert await rider_report.explain(WARNED, [], 'gpt-test') == GOOD
    request, = sent
    assert request['model'] == 'gpt-test' and request['response_format']['type'] == 'json_schema'
    assert 'tools' not in request and '"lapsed_winback_eligible": 15' in request['messages'][-1]['content']
