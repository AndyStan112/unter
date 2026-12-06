import { Box, Stack, Typography } from '@mui/material';
import LocalOfferRounded from '@mui/icons-material/LocalOfferRounded';
import { money } from './EarningsCard';
import type { RiderDiscount } from '../../types/ride';

const percent = (value: number) => `${Number(value)}%`;
/** "15% off your next 2 rides" */
export const discountTitle = (d: RiderDiscount) =>
  `${percent(d.percent)} off your next ${d.trips_left === 1 ? 'ride' : `${d.trips_left} rides`}`;
/** "Welcome back · up to 10.00 RON a ride · until 19 Dec" */
export function discountDetail(d: RiderDiscount) {
  // The last day it can be used: a loyalty grant ends at midnight on the 1st, which is "until 31 Dec".
  const until = new Date(Date.parse(d.ends_at) - 1).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'short',
    timeZone: 'Europe/Bucharest',
  });
  const why = d.kind === 'winback' ? 'Welcome back' : 'Thanks for riding with us';
  return `${why} · up to ${money(d.max_discount)} a ride · until ${until}`;
}

/** The rider's usable discounts. Core applies the largest one to each ride on its own. */
export function DiscountBanner({ discounts }: { discounts: RiderDiscount[] }) {
  if (!discounts.length) return null;
  return (
    <Stack spacing={1} aria-label="Your discounts">
      {discounts.map((d) => (
        <Stack
          key={d.id}
          direction="row"
          spacing={1.5}
          alignItems="center"
          sx={{ bgcolor: '#FFF1F8', color: '#8A0050', borderRadius: '16px', px: 1.5, py: 1.25 }}
        >
          <LocalOfferRounded />
          <Box sx={{ minWidth: 0 }}>
            <Typography fontWeight={750}>{discountTitle(d)}</Typography>
            <Typography variant="body2" sx={{ opacity: 0.85 }}>
              {discountDetail(d)}
            </Typography>
          </Box>
        </Stack>
      ))}
      {discounts.length > 1 && (
        <Typography variant="caption" color="text.secondary">
          Each ride uses the discount worth the most on its fare.
        </Typography>
      )}
    </Stack>
  );
}
