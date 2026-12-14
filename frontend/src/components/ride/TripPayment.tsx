import { useState } from 'react';
import { Alert, Button, Chip, Stack } from '@mui/material';
import { useAccount } from '../../app/AuthGate';
import { api, errorMessage } from '../../services/api';
import type { Trip } from '../../types/ride';

export function TripPayment({ trip, disabled }: { trip: Trip; disabled?: boolean }) {
  const account = useAccount();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  if (trip.refund_status === 'PENDING')
    return <Chip label="Refund pending" size="small" color="warning" variant="outlined" />;
  if (trip.refund_status === 'REFUNDED')
    return <Chip label="Refunded" size="small" color="info" variant="outlined" />;
  if (trip.paid) return <Chip label="Paid" size="small" color="success" variant="outlined" />;
  if (!account || trip.status !== 'AWAITING_PAYMENT') return null;
  if (trip.price == null || trip.price <= 0) return null;

  async function pay() {
    setPending(true);
    setError('');
    try {
      const { url } = await api<{ url: string }>(`trips/${trip.id}/checkout`, 'POST');
      window.location.assign(url);
    } catch (failure) {
      setError(errorMessage(failure));
      setPending(false);
    }
  }

  return (
    <Stack spacing={1}>
      {error && <Alert severity="info">{error}</Alert>}
      <Button variant="contained" disabled={disabled || pending} onClick={() => void pay()}>
        {pending ? 'Opening Checkout…' : 'Pay with Stripe'}
      </Button>
    </Stack>
  );
}
