import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  Box,
  Card,
  CardContent,
  Chip,
  Divider,
  Stack,
  Typography,
} from '@mui/material';
import ExpandMoreRounded from '@mui/icons-material/ExpandMoreRounded';
import { DataTable, type Column } from '../common/DataTable';
import { StatusChip } from '../common/StatusChip';
import { date, deliveryLabel, percent } from '../../services/format';
import { month, ron, warningText, warningTitle } from '../../services/discounts';
import type { KindTrips, MonthBudget, MonthSpend, RiderReport } from '../../types/dashboard';

const spendColumns: Column<MonthSpend>[] = [
  { label: 'Month', render: (m) => month(m.month) },
  { label: 'Rode', render: (m) => m.rode },
  { label: 'Below Tier 1', render: (m) => m.below_tier1 },
  { label: 'Near Tier 1', render: (m) => m.near_tier1 },
  { label: 'Tier 1', render: (m) => m.tier1 },
  { label: 'Near Tier 2', render: (m) => m.near_tier2 },
  { label: 'Tier 2', render: (m) => m.tier2 },
  { label: 'Spend', render: (m) => ron(m.total_spend) },
  { label: 'Median', render: (m) => ron(m.median_spend) },
];
const tripColumns: Column<[string, KindTrips]>[] = [
  { label: 'Kind', render: ([kind]) => kind },
  { label: 'Discounted trips', render: ([, t]) => t.discounted_trips },
  { label: 'Fares', render: ([, t]) => ron(t.fare_total) },
  { label: 'Discounts', render: ([, t]) => ron(t.discount_total) },
  { label: 'Average', render: ([, t]) => ron(t.avg_discount) },
  { label: 'Share of fares', render: ([, t]) => percent(t.discount_share) },
  { label: 'Cap hits', render: ([, t]) => `${t.cap_hits} (${percent(t.cap_hit_rate)})` },
];
const budgetColumns: Column<MonthBudget>[] = [
  { label: 'Month', render: (m) => month(m.month) },
  { label: 'Budget', render: (m) => ron(m.budget) },
  { label: 'Reserved', render: (m) => ron(m.reserved) },
  { label: 'Spent', render: (m) => ron(m.spent) },
  { label: 'Remaining', render: (m) => ron(m.remaining) },
  { label: 'Projected', render: (m) => ron(m.projected_spend) },
];

function Figures({ items }: { items: [string, React.ReactNode][] }) {
  return (
    <Box
      sx={{
        display: 'grid',
        gridTemplateColumns: { xs: 'repeat(2, minmax(0, 1fr))', sm: 'repeat(4, minmax(0, 1fr))' },
        gap: 2,
      }}
    >
      {items.map(([label, value]) => (
        <Box key={label}>
          <Typography variant="caption" color="text.secondary">
            {label}
          </Typography>
          <Typography variant="h6">{value}</Typography>
        </Box>
      ))}
    </Box>
  );
}

/** A rider report: totals and warnings. Nothing to approve; core applies discounts on its own. */
export function RiderReportCard({ row }: { row: RiderReport }) {
  const { report } = row;
  const { cohorts, discounts, budget, policy } = report;
  const groups = cohorts.riders;
  const outcome = discounts.winback_outcome;
  return (
    <Card>
      <CardContent sx={{ p: { xs: 2.5, md: 3 } }}>
        <Stack spacing={2.5}>
          <Stack
            direction="row"
            gap={1}
            justifyContent="space-between"
            alignItems="center"
            flexWrap="wrap"
          >
            <Typography variant="body2" fontWeight={600}>
              {date(report.window.from)} → {date(report.window.to)} · {report.window.days} days
            </Typography>
            <Stack direction="row" gap={1} flexWrap="wrap">
              <Chip
                size="small"
                variant="outlined"
                label={
                  report.explained_by === 'model' ? `Text by ${report.model}` : 'Template text'
                }
              />
              <StatusChip label={deliveryLabel(row)} />
            </Stack>
          </Stack>
          <Typography>{report.summary}</Typography>
          {report.warnings.length ? (
            <Stack spacing={1}>
              {report.warnings.map((warning, i) => (
                <Alert key={`${warning.id}-${i}`} severity="warning" variant="outlined">
                  <strong>{warningTitle(warning)}</strong>
                  <Typography variant="body2">{warningText(warning)}</Typography>
                </Alert>
              ))}
            </Stack>
          ) : (
            <Alert severity="success" variant="outlined">
              No warnings.
            </Alert>
          )}
          <Divider />
          <Figures
            items={[
              ['Riders', groups.total],
              ['Active', groups.active],
              ['At risk', groups.at_risk],
              ['Win-back eligible', groups.lapsed_winback_eligible],
              ['Win-back granted', discounts.granted.winback],
              [
                'Loyalty granted',
                discounts.granted.loyalty_tier1 + discounts.granted.loyalty_tier2,
              ],
              ['Spent this month', ron(budget.this_month.spent)],
              ['Budget left', ron(budget.this_month.remaining)],
            ]}
          />
          <Typography variant="caption" color="text.secondary">
            Policy version {policy.id} ({policy.enabled ? 'on' : 'off'}): win-back{' '}
            {policy.winback_percent}% up to {ron(policy.winback_max_ron)}, Tier 1{' '}
            {policy.tier1_percent}% up to {ron(policy.tier1_max_ron)}, Tier 2 {policy.tier2_percent}
            % up to {ron(policy.tier2_max_ron)}. Nothing to approve: change the policy on the
            Discounts page.
          </Typography>
          <Accordion disableGutters elevation={0} sx={{ '&::before': { display: 'none' } }}>
            <AccordionSummary expandIcon={<ExpandMoreRounded />}>
              <Typography variant="body2">
                Rider and discount figures · created {date(row.created_at)}
              </Typography>
            </AccordionSummary>
            <AccordionDetails sx={{ px: 0 }}>
              <Stack spacing={3}>
                <Figures
                  items={[
                    ['New (30 days)', groups.new_30d],
                    ['Never rode', groups.never_rode],
                    ['Lapsed, too few trips', groups.lapsed_too_few_trips],
                    ['Gone', groups.gone],
                  ]}
                />
                <Box>
                  <Typography variant="subtitle2">Spend by month, before discounts</Typography>
                  <DataTable
                    rows={[cohorts.last_month, cohorts.this_month]}
                    columns={spendColumns}
                    rowKey={(m) => m.month}
                  />
                </Box>
                <Box>
                  <Typography variant="subtitle2">Discounted trips in the window</Typography>
                  <DataTable
                    rows={[
                      ['Win-back', discounts.trips.winback],
                      ['Loyalty', discounts.trips.loyalty],
                    ]}
                    columns={tripColumns}
                    rowKey={([kind]) => kind}
                  />
                </Box>
                <Typography variant="body2" color="text.secondary">
                  Win-back grants that ended in the window: {outcome.ended}, used {outcome.used} (
                  {outcome.used_fully} fully), unused {outcome.unused}. Of {outcome.followed_up}{' '}
                  followed up, {outcome.rode_again_30d} rode again within 30 days.
                </Typography>
                <Box>
                  <Typography variant="subtitle2">Budget</Typography>
                  <DataTable
                    rows={[budget.this_month, budget.last_month]}
                    columns={budgetColumns}
                    rowKey={(m) => m.month}
                  />
                </Box>
                {row.delivery?.last_error && (
                  <Typography variant="caption" color="error">
                    {row.delivery.last_error}
                  </Typography>
                )}
              </Stack>
            </AccordionDetails>
          </Accordion>
        </Stack>
      </CardContent>
    </Card>
  );
}
