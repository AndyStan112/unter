import { useCallback, useEffect, useState } from 'react';
import {
  Button,
  Card,
  CardContent,
  Stack,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from '@mui/material';
import { useDashboard } from '../../hooks/DashboardProvider';
import { PageHeading } from '../../components/common/PageHeading';
import { EmptyState } from '../../components/common/EmptyState';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { DataTable } from '../../components/common/DataTable';
import { StatusChip } from '../../components/common/StatusChip';
import { money } from '../../components/ride/EarningsCard';
import { api, errorMessage } from '../../services/api';
import { date } from '../../services/format';
import type { RefundStatus } from '../../types/ride';

interface RefundItem {
  trip_id: string;
  rider_id: string;
  rider_name: string;
  zone: string;
  pickup_label: string | null;
  dropoff_label: string | null;
  trip_status: string;
  amount: number;
  stripe_session_id: string | null;
  paid_at: string | null;
  refund_status: RefundStatus;
  refund_requested_at: string | null;
  refunded_at: string | null;
  refunded_by: string | null;
}

export default function RefundsPage() {
  const { busy, online, execute } = useDashboard();
  const [filter, setFilter] = useState<'PENDING' | 'all'>('PENDING');
  const [rows, setRows] = useState<RefundItem[]>();
  const [error, setError] = useState('');
  const [confirm, setConfirm] = useState<RefundItem | null>(null);
  const load = useCallback(
    () =>
      api<RefundItem[]>(filter === 'PENDING' ? 'refunds?status=PENDING' : 'refunds').then(
        (value) => {
          setRows(value);
          setError('');
        },
        (failure) => setError(errorMessage(failure)),
      ),
    [filter],
  );
  useEffect(() => {
    void load();
  }, [load]);
  const markRefunded = async () => {
    if (!confirm) return;
    const item = confirm;
    const done = await execute(
      () => api(`refunds/${item.trip_id}/complete`, 'POST'),
      `Marked ${money(item.amount)} refund for ${item.rider_name} as refunded.`,
    );
    if (done) setConfirm(null);
    await load();
  };
  return (
    <>
      <PageHeading
        eyebrow="Payments"
        title="Refunds"
        description="Paid rides that were cancelled or could not find a driver are flagged here with their Stripe Checkout session so you can issue the refund and mark it complete."
      />
      <Card>
        <CardContent sx={{ p: 3 }}>
          <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 2 }}>
            <ToggleButtonGroup
              size="small"
              exclusive
              value={filter}
              onChange={(_, value) => value && setFilter(value)}
            >
              <ToggleButton value="PENDING">Pending</ToggleButton>
              <ToggleButton value="all">All</ToggleButton>
            </ToggleButtonGroup>
            <Button size="small" onClick={() => void load()} disabled={busy}>
              Refresh
            </Button>
          </Stack>
          {error ? (
            <Typography color="error">{error}</Typography>
          ) : !rows ? null : rows.length ? (
            <DataTable
              rows={rows}
              rowKey={(row) => row.trip_id}
              columns={[
                {
                  label: 'Rider',
                  render: (row) => (
                    <Stack spacing={0.25}>
                      <Typography variant="body2" fontWeight={600}>
                        {row.rider_name}
                      </Typography>
                      <Typography variant="caption" color="text.secondary" sx={{ fontFamily: 'monospace' }}>
                        {row.trip_id.slice(0, 8)}
                      </Typography>
                    </Stack>
                  ),
                },
                {
                  label: 'Trip',
                  render: (row) => (
                    <Stack spacing={0.25}>
                      <Typography variant="body2">
                        {row.dropoff_label || row.zone}
                      </Typography>
                      <Typography variant="caption" color="text.secondary">
                        {row.trip_status} · {row.zone}
                      </Typography>
                    </Stack>
                  ),
                },
                {
                  label: 'Amount',
                  render: (row) => (
                    <Typography variant="body2" fontWeight={600} sx={{ whiteSpace: 'nowrap' }}>
                      {money(row.amount)}
                    </Typography>
                  ),
                },
                {
                  label: 'Stripe session',
                  render: (row) => (
                    <Typography variant="caption" sx={{ fontFamily: 'monospace' }}>
                      {row.stripe_session_id || '—'}
                    </Typography>
                  ),
                },
                {
                  label: 'Flagged',
                  render: (row) => date(row.refund_requested_at),
                },
                {
                  label: 'Status',
                  render: (row) => (
                    <Stack spacing={0.5} alignItems="flex-start">
                      <StatusChip label={row.refund_status} />
                      {row.refunded_by && (
                        <Typography variant="caption" color="text.secondary">
                          {row.refunded_by} · {date(row.refunded_at)}
                        </Typography>
                      )}
                    </Stack>
                  ),
                },
                {
                  label: 'Action',
                  render: (row) =>
                    row.refund_status === 'PENDING' ? (
                      <Button
                        size="small"
                        variant="contained"
                        disabled={busy || !online}
                        onClick={() => setConfirm(row)}
                      >
                        Mark refunded
                      </Button>
                    ) : null,
                },
              ]}
            />
          ) : (
            <EmptyState>
              {filter === 'PENDING' ? 'No pending refunds.' : 'No refunds recorded yet.'}
            </EmptyState>
          )}
        </CardContent>
      </Card>
      <ConfirmDialog
        open={!!confirm}
        title={confirm ? `Mark ${money(confirm.amount)} refund as completed?` : ''}
        busy={busy}
        onClose={() => setConfirm(null)}
        onConfirm={() => void markRefunded()}
      >
        {confirm &&
          `Confirm that you have refunded ${money(confirm.amount)} to ${confirm.rider_name}${confirm.stripe_session_id ? ` (Stripe session ${confirm.stripe_session_id})` : ''}.`}
      </ConfirmDialog>
    </>
  );
}
