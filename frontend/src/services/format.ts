import type { Delivery, Proposal } from '../types/dashboard';
export const date = (value: string | null) =>
  value
    ? new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    : '—';
export const percent = (value: number | null) =>
  value == null ? '—' : `${Math.round(value * 100)}%`;
export const amount = (proposal: Proposal) =>
  proposal.type === 'surge'
    ? `Surge ×${proposal.params.multiplier}`
    : proposal.type === 'incentive'
      ? `Driver bonus ${proposal.params.bonus_per_trip} RON / trip`
      : 'Test proposal';
const deliveryLabels: Record<string, string> = {
  sent: 'Emailed',
  sending: 'Sending email',
  failed: 'Email failed, retrying',
  parked: 'Email failed',
  skipped: 'No recipients',
  not_configured: 'Email not configured',
};
/** A report's email state, or whether its report.ready event was published yet. */
export const deliveryLabel = (row: { delivery?: Delivery; published: boolean }) =>
  row.delivery
    ? deliveryLabels[row.delivery.status] || row.delivery.status
    : row.published
      ? 'Published'
      : 'Publishing…';
