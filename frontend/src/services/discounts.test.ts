import { describe, expect, it } from 'vitest';
import { POLICY } from './discounts.fixtures';
import { metricText, policyBody, policyChanges, toDraft, warningText } from './discounts';

const body = (changes: Record<string, string | boolean>) =>
  policyBody({ ...toDraft(POLICY), ...changes });

describe('policy form', () => {
  it('sends every field except id and created_at, as numbers', () => {
    const result = body({});
    expect(result).toEqual({ body: { ...POLICY, id: undefined, created_at: undefined } });
    expect(Object.keys('body' in result ? result.body : {})).not.toContain('id');
  });

  it.each([
    [{ monthly_budget_ron: '0' }, null],
    [{ monthly_budget_ron: '-1' }, 'Monthly budget must be at least 0'],
    [{ winback_percent: '0' }, 'Discount must be above 0'],
    [{ winback_percent: '50.01' }, 'at most 50'],
    [{ winback_max_ron: '2.555' }, 'at most 2 decimals'],
    [{ winback_trips: '1.5' }, 'a whole number'],
    [{ winback_max_days: '30' }, 'Inactive for at most must be at least 31'],
    [{ winback_max_days: '31' }, null],
    [{ winback_cooldown_days: '0' }, null],
    [{ tier2_spend_ron: '150' }, 'Tier 2 from must be above 150'],
    [{ tier2_spend_ron: '150.01' }, null],
    [{ loyalty_trips: '' }, 'Discounted trips a month'],
    [{ tier1_max_ron: 'ten' }, 'Tier 1 cap per trip'],
  ])('checks %j like core does', (changes, problem) => {
    const result = body(changes);
    if (problem === null) expect(result).toHaveProperty('body');
    else expect('problem' in result && result.problem).toContain(problem);
  });

  it('lists what a save changes, with units', () => {
    const result = body({ enabled: false, tier1_max_ron: '2.5', winback_valid_days: '21' });
    if (!('body' in result)) throw new Error('expected a valid policy');
    expect(policyChanges(POLICY, result.body)).toEqual([
      { key: 'enabled', label: 'Discounts', from: 'on', to: 'off' },
      { key: 'winback_valid_days', label: 'Valid for', from: '14 days', to: '21 days' },
      { key: 'tier1_max_ron', label: 'Tier 1 cap per trip', from: '3.00 RON', to: '2.50 RON' },
    ]);
    const same = body({ winback_percent: '15.00' });
    expect('body' in same && policyChanges(POLICY, same.body)).toEqual([]);
  });
});

describe('warning numbers', () => {
  it('reads as plain words, with shares as percentages and money in RON', () => {
    expect(
      warningText({
        id: 'budget_pace',
        metrics: { budget: 5000, reserved: 4500, reserved_share: 0.9, projected_spend: null },
      }),
    ).toBe('budget 5,000.00 RON, reserved 4,500.00 RON, reserved share 90%, projected spend —');
    expect(metricText('kind', 'winback')).toBe('win-back');
    expect(metricText('winback_eligible', 15)).toBe('win-back eligible riders 15');
  });
});
