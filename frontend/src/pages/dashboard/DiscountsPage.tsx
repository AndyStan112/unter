import { useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  FormControlLabel,
  InputAdornment,
  LinearProgress,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import { useDashboard } from '../../hooks/DashboardProvider';
import { PageHeading } from '../../components/common/PageHeading';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { EmptyState } from '../../components/common/EmptyState';
import { api } from '../../services/api';
import { date } from '../../services/format';
import {
  POLICY_FIELDS,
  month,
  policyBody,
  policyChanges,
  ron,
  toDraft,
  type FieldSpec,
  type PolicyDraft,
} from '../../services/discounts';
import type { DiscountPolicy, MonthBudget } from '../../types/dashboard';

const GROUPS: { group: FieldSpec['group']; title: string; note: string }[] = [
  {
    group: 'budget',
    title: 'Budget',
    note: 'The platform pays every discount; drivers earn the full fare.',
  },
  {
    group: 'winback',
    title: 'Win-back',
    note: 'For riders whose last completed trip was a while ago and who rode enough before.',
  },
  {
    group: 'loyalty',
    title: 'Loyalty',
    note: "For riders by last month's spend, before discounts. A rider gets at most one loyalty grant a month.",
  },
];

function BudgetCard({ budget }: { budget: MonthBudget }) {
  const used = budget.budget > 0 ? Math.min(100, (budget.reserved / budget.budget) * 100) : 0;
  return (
    <Card>
      <CardContent sx={{ p: 3 }}>
        <Stack spacing={2}>
          <Typography variant="h3" component="h2">
            {month(budget.month)} budget
          </Typography>
          <LinearProgress
            variant="determinate"
            value={used}
            aria-label="Share of the budget reserved"
          />
          <Box
            sx={{
              display: 'grid',
              gridTemplateColumns: {
                xs: 'repeat(2, minmax(0, 1fr))',
                sm: 'repeat(5, minmax(0, 1fr))',
              },
              gap: 2,
            }}
          >
            {(
              [
                ['Budget', budget.budget],
                ['Reserved', budget.reserved],
                ['Spent', budget.spent],
                ['Remaining', budget.remaining],
                ['Projected', budget.projected_spend],
              ] as const
            ).map(([label, value]) => (
              <Box key={label}>
                <Typography variant="caption" color="text.secondary">
                  {label}
                </Typography>
                <Typography variant="h6">{ron(value)}</Typography>
              </Box>
            ))}
          </Box>
          <Typography variant="caption" color="text.secondary">
            Reserved counts what active grants could still cost at most, plus what ended grants
            used. A grant is made only if it fits. Projected is this month's spending so far, scaled
            to the whole month.
          </Typography>
        </Stack>
      </CardContent>
    </Card>
  );
}

function PolicyForm({ policy }: { policy: DiscountPolicy }) {
  const { execute, busy, online } = useDashboard();
  const [draft, setDraft] = useState<PolicyDraft>(() => toDraft(policy));
  const [problem, setProblem] = useState('');
  const [confirm, setConfirm] = useState<ReturnType<typeof policyChanges> | null>(null);
  const checked = policyBody(draft);
  const set = (key: keyof PolicyDraft, value: string | boolean) => {
    setProblem('');
    setDraft((old) => ({ ...old, [key]: value }));
  };
  return (
    <Stack
      component="form"
      spacing={3}
      onSubmit={(event) => {
        event.preventDefault();
        if ('problem' in checked) return setProblem(checked.problem);
        const changes = policyChanges(policy, checked.body);
        if (!changes.length) return setProblem('Nothing changed.');
        setConfirm(changes);
      }}
    >
      <FormControlLabel
        control={
          <Switch
            checked={draft.enabled === true}
            onChange={(e) => set('enabled', e.target.checked)}
          />
        }
        label={draft.enabled ? 'Discounts on' : 'Discounts off: no new grants'}
      />
      {GROUPS.map(({ group, title, note }) => (
        <Stack key={group} spacing={2}>
          <Box>
            <Typography variant="h6" component="h3">
              {title}
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {note}
            </Typography>
          </Box>
          <Box
            sx={{
              display: 'grid',
              gridTemplateColumns: { xs: '1fr', sm: 'repeat(2, minmax(0, 1fr))' },
              gap: 2,
            }}
          >
            {POLICY_FIELDS.filter((f) => f.group === group).map((field) => (
              <TextField
                key={field.key}
                label={field.label}
                value={draft[field.key]}
                onChange={(e) => set(field.key, e.target.value)}
                helperText={field.help}
                required
                slotProps={{
                  htmlInput: { inputMode: field.decimals ? 'decimal' : 'numeric' },
                  input: {
                    endAdornment: <InputAdornment position="end">{field.unit}</InputAdornment>,
                  },
                }}
              />
            ))}
          </Box>
        </Stack>
      ))}
      {problem && <Alert severity="error">{problem}</Alert>}
      <Stack direction="row" gap={1}>
        <Button type="submit" variant="contained" disabled={busy || !online}>
          Save policy
        </Button>
        <Button disabled={busy} onClick={() => (setDraft(toDraft(policy)), setProblem(''))}>
          Undo changes
        </Button>
      </Stack>
      <ConfirmDialog
        open={!!confirm}
        title="Save a new discount policy?"
        busy={busy}
        onClose={() => setConfirm(null)}
        onConfirm={async () => {
          if ('problem' in checked) return;
          if (
            await execute(
              () => api('discount-policy', 'PUT', checked.body),
              'Discount policy saved.',
            )
          )
            setConfirm(null);
        }}
      >
        <Box component="ul" sx={{ pl: 2.5, my: 0 }}>
          {confirm?.map((change) => (
            <li key={change.key}>
              {change.label}: {change.from} → <strong>{change.to}</strong>
            </li>
          ))}
        </Box>
        <Box component="p" sx={{ mb: 0 }}>
          Grants already made keep their terms. New grants use these values from the job's next run,
          within 10 minutes.
        </Box>
      </ConfirmDialog>
    </Stack>
  );
}

export default function DiscountsPage() {
  const { policy, discountStats } = useDashboard();
  return (
    <>
      <PageHeading
        eyebrow="Riders"
        title="Discounts, within a budget."
        description="Core grants win-back and loyalty discounts automatically, within this policy and one monthly budget. Saving creates a new policy version."
      />
      <Stack spacing={3}>
        {discountStats ? (
          <BudgetCard budget={discountStats.budget.this_month} />
        ) : (
          <EmptyState>Loading the budget…</EmptyState>
        )}
        <Card>
          <CardContent sx={{ p: 3 }}>
            {policy ? (
              <Stack spacing={3}>
                <Box>
                  <Typography variant="h3" component="h2">
                    Policy
                  </Typography>
                  <Typography variant="caption" color="text.secondary">
                    Version {policy.id} · saved {date(policy.created_at)}
                  </Typography>
                </Box>
                <PolicyForm key={policy.id} policy={policy} />
              </Stack>
            ) : (
              <EmptyState>Loading the policy…</EmptyState>
            )}
          </CardContent>
        </Card>
      </Stack>
    </>
  );
}
