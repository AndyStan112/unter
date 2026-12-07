import { useEffect, useState } from 'react';
import { Alert, Button, Stack, TextField, Typography } from '@mui/material';
import { useAccount } from '../../app/AuthGate';
import { api, errorMessage } from '../../services/api';
import type { AccessRole, RoleRequest } from '../../types/access';

const LABELS: Record<AccessRole, string> = { driver: 'driver', admin: 'administrator' };

/** The latest request for each role: what decides whether someone can ask again. */
export function latestByRole(requests: RoleRequest[]) {
  const latest: Partial<Record<AccessRole, RoleRequest>> = {};
  for (const request of requests)
    if (!latest[request.role] || latest[request.role]!.created_at < request.created_at)
      latest[request.role] = request;
  return latest;
}

export function requestState(held: boolean, latest?: RoleRequest) {
  if (held) return 'granted';
  if (latest?.status === 'pending') return 'pending';
  if (latest?.status === 'approved') return 'approved';
  return latest?.status === 'rejected' ? 'rejected' : 'none';
}

/** Lets a signed-in person ask an administrator for driver or admin access. */
export function RoleRequestCard({ roles }: { roles: AccessRole[] }) {
  const account = useAccount();
  const [requests, setRequests] = useState<RoleRequest[]>();
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = () =>
    api<RoleRequest[]>('role-requests/mine').then(setRequests, (failure) =>
      setError(errorMessage(failure)),
    );
  useEffect(() => {
    if (account) void load();
  }, [account]);
  if (!account) return null;
  const latest = latestByRole(requests || []);
  const ask = async (role: AccessRole) => {
    setBusy(true);
    setError('');
    try {
      await api('role-requests', 'POST', { role, note: note.trim() });
      setNote('');
      await load();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };
  const open = roles.filter((role) =>
    ['none', 'rejected'].includes(requestState(account.roles.includes(role), latest[role])),
  );
  return (
    <Stack spacing={1.5} sx={{ width: '100%', maxWidth: 420 }}>
      {error && <Alert severity="error">{error}</Alert>}
      {roles.map((role) => {
        const state = requestState(account.roles.includes(role), latest[role]);
        if (state === 'granted')
          return (
            <Alert key={role} severity="success">
              You have {LABELS[role]} access.
            </Alert>
          );
        if (state === 'pending')
          return (
            <Alert key={role} severity="info">
              Your {LABELS[role]} request is waiting for an administrator.
            </Alert>
          );
        if (state === 'approved')
          return (
            <Alert
              key={role}
              severity="success"
              action={<Button onClick={() => window.location.reload()}>Reload</Button>}
            >
              Your {LABELS[role]} request was approved.
            </Alert>
          );
        if (state === 'rejected')
          return (
            <Alert key={role} severity="warning">
              Your last {LABELS[role]} request was declined. You can ask again.
            </Alert>
          );
        return null;
      })}
      {requests && open.length > 0 && (
        <>
          <TextField
            label="Note for the administrator (optional)"
            value={note}
            onChange={(event) => setNote(event.target.value.slice(0, 500))}
            multiline
            minRows={2}
            disabled={busy}
          />
          <Stack direction="row" gap={1} flexWrap="wrap">
            {open.map((role) => (
              <Button key={role} variant="contained" disabled={busy} onClick={() => void ask(role)}>
                Request {LABELS[role]} access
              </Button>
            ))}
          </Stack>
          <Typography variant="caption" color="text.secondary">
            Requests show your email address ({account.email || 'not available'}) to administrators.
          </Typography>
        </>
      )}
    </Stack>
  );
}
