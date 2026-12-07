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
import { api, errorMessage } from '../../services/api';
import { date } from '../../services/format';
import type { RoleRequest } from '../../types/access';

type Decision = 'approved' | 'rejected' | 'revoked';
const VERB: Record<Decision, string> = {
  approved: 'Approve',
  rejected: 'Reject',
  revoked: 'Revoke',
};

export default function AccessPage() {
  const { busy, online, execute } = useDashboard();
  const [filter, setFilter] = useState<'pending' | 'all'>('pending');
  const [rows, setRows] = useState<RoleRequest[]>();
  const [error, setError] = useState('');
  const [confirm, setConfirm] = useState<{ request: RoleRequest; decision: Decision } | null>(null);
  const load = useCallback(
    () =>
      api<RoleRequest[]>(
        filter === 'pending' ? 'role-requests?status=pending' : 'role-requests',
      ).then(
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
  const decide = async () => {
    if (!confirm) return;
    const { request, decision } = confirm;
    const done = await execute(
      () => api(`role-requests/${request.id}/decision`, 'POST', { decision }),
      `${request.email}: ${request.role} access ${decision}.`,
    );
    if (done) setConfirm(null);
    await load();
  };
  const action = (request: RoleRequest, decision: Decision, variant: 'contained' | 'outlined') => (
    <Button
      size="small"
      variant={variant}
      disabled={busy || !online}
      onClick={() => setConfirm({ request, decision })}
    >
      {VERB[decision]}
    </Button>
  );
  return (
    <>
      <PageHeading
        eyebrow="People"
        title="Access requests"
        description="Signed-in people ask to drive or to run this dashboard. Approving grants the role to their account until you revoke it. Administrators listed in the deployment settings have access without a request."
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
              <ToggleButton value="pending">Pending</ToggleButton>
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
              rowKey={(row) => row.id}
              columns={[
                { label: 'Email', render: (row) => row.email },
                {
                  label: 'Role',
                  render: (row) => (row.role === 'admin' ? 'Administrator' : 'Driver'),
                },
                { label: 'Note', render: (row) => row.note || '—' },
                { label: 'Requested', render: (row) => date(row.created_at) },
                {
                  label: 'Status',
                  render: (row) => (
                    <Stack spacing={0.5} alignItems="flex-start">
                      <StatusChip label={row.status} />
                      {row.decided_by && (
                        <Typography variant="caption" color="text.secondary">
                          {row.decided_by} · {date(row.decided_at)}
                        </Typography>
                      )}
                    </Stack>
                  ),
                },
                {
                  label: 'Actions',
                  render: (row) => (
                    <Stack direction="row" gap={1}>
                      {row.status === 'pending' && (
                        <>
                          {action(row, 'approved', 'contained')}
                          {action(row, 'rejected', 'outlined')}
                        </>
                      )}
                      {row.status === 'approved' && action(row, 'revoked', 'outlined')}
                    </Stack>
                  ),
                },
              ]}
            />
          ) : (
            <EmptyState>
              {filter === 'pending' ? 'No pending requests.' : 'No requests yet.'}
            </EmptyState>
          )}
        </CardContent>
      </Card>
      <ConfirmDialog
        open={!!confirm}
        title={confirm ? `${VERB[confirm.decision]} ${confirm.request.role} access?` : ''}
        busy={busy}
        onClose={() => setConfirm(null)}
        onConfirm={() => void decide()}
      >
        {confirm &&
          (confirm.decision === 'approved'
            ? `${confirm.request.email} gets ${confirm.request.role === 'admin' ? 'full dashboard access, including approving others' : 'access to the driver app'} the next time they load Unter.`
            : confirm.decision === 'revoked'
              ? `${confirm.request.email} loses ${confirm.request.role} access on their next request.`
              : `${confirm.request.email} can ask again later.`)}
      </ConfirmDialog>
    </>
  );
}
