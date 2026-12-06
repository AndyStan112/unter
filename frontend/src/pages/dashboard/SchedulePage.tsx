import { useState } from 'react';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  FormControlLabel,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import ExpandMoreRounded from '@mui/icons-material/ExpandMoreRounded';
import { useDashboard } from '../../hooks/DashboardProvider';
import { PageHeading } from '../../components/common/PageHeading';
import { RunReportButton } from '../../components/common/RunReportButton';
import { StatusChip } from '../../components/common/StatusChip';
import { EmptyState } from '../../components/common/EmptyState';
import { date } from '../../services/format';
import { api } from '../../services/api';
import type { ReportKind, Schedule } from '../../types/dashboard';

const KINDS: Record<
  ReportKind,
  {
    title: string;
    steps: string[];
    window: { label: string; max: number; key: 'window_hours' | 'window_days' };
  }
> = {
  zones: {
    title: 'Zone report',
    steps: [
      'Read zone metrics through the read-only MCP server.',
      'Use fixed rules to propose surge rates and driver bonuses.',
      'Write the reasons and a summary.',
      'Store the report and email the recipients. Nothing changes until you approve.',
    ],
    window: { label: 'Analysis window (hours)', max: 168, key: 'window_hours' },
  },
  riders: {
    title: 'Rider report',
    steps: [
      'Read rider groups, discounts and the budget through the read-only MCP server.',
      'Use fixed checks to raise warnings, each with its numbers.',
      'Write a summary.',
      'Store the report and email the recipients. Discounts change only on the Discounts page.',
    ],
    window: { label: 'Analysis window (days)', max: 93, key: 'window_days' },
  },
};
const kindLabel = (kind: ReportKind | undefined) => KINDS[kind ?? 'zones'].title;

function ScheduleForm({ kind, initial }: { kind: ReportKind; initial: Schedule }) {
  const { execute, busy, online, schedules } = useDashboard();
  const schedule = schedules[kind];
  const { window } = KINDS[kind];
  const [draft, setDraft] = useState(initial),
    [recipients, setRecipients] = useState(initial.recipients.join('\n'));
  const field = (key: keyof Schedule, value: string | number | boolean) =>
    setDraft((old) => ({ ...old, [key]: value }));
  return (
    <Stack
      component="form"
      spacing={2.5}
      onSubmit={(event) => {
        event.preventDefault();
        void execute(
          () =>
            api(kind === 'zones' ? 'schedule' : `schedule?kind=${kind}`, 'PUT', {
              cron: draft.cron,
              timezone: draft.timezone,
              enabled: draft.enabled,
              [window.key]: draft[window.key],
              recipients: recipients
                .split(/[\n,;]+/)
                .map((s) => s.trim())
                .filter(Boolean),
            }),
          `${KINDS[kind].title} schedule saved.`,
        );
      }}
    >
      <TextField
        label="Cron expression"
        value={draft.cron}
        onChange={(e) => field('cron', e.target.value)}
        required
        helperText="Minute · hour · day · month · weekday"
        inputProps={{ maxLength: 80 }}
      />
      <TextField
        label="Timezone"
        value={draft.timezone}
        onChange={(e) => field('timezone', e.target.value)}
        required
        inputProps={{ maxLength: 80 }}
      />
      <TextField
        type="number"
        label={window.label}
        value={draft[window.key]}
        onChange={(e) => field(window.key, Number(e.target.value))}
        required
        inputProps={{ min: 1, max: window.max, step: 1 }}
      />
      <TextField
        multiline
        minRows={3}
        label="Email recipients"
        value={recipients}
        onChange={(e) => setRecipients(e.target.value)}
        inputProps={{ maxLength: 5500 }}
        helperText="One per line, at most 20. Leave empty to only store reports."
      />
      <FormControlLabel
        control={
          <Switch checked={draft.enabled} onChange={(e) => field('enabled', e.target.checked)} />
        }
        label="Enable scheduled runs"
      />
      <Typography variant="body2" color="text.secondary">
        {schedule?.enabled
          ? `Next slot: ${date(schedule.next_at)}`
          : 'Schedule paused. Manual runs remain available.'}
      </Typography>
      <Button type="submit" variant="contained" disabled={busy || !online}>
        Save schedule
      </Button>
    </Stack>
  );
}

function KindBlock({ kind }: { kind: ReportKind }) {
  const { schedules } = useDashboard();
  const schedule = schedules[kind];
  return (
    <Card>
      <CardContent sx={{ p: 3 }}>
        <Stack spacing={2.5}>
          <Typography variant="h3" component="h2">
            {KINDS[kind].title}
          </Typography>
          {KINDS[kind].steps.map((step, i) => (
            <Typography key={step} variant="body2" color="text.secondary">
              <Box component="strong" color="primary.main" sx={{ mr: 1 }}>
                {String(i + 1).padStart(2, '0')}
              </Box>
              {step}
            </Typography>
          ))}
          <Box>
            <RunReportButton kind={kind} />
          </Box>
          {schedule ? (
            <ScheduleForm kind={kind} initial={schedule} />
          ) : (
            <EmptyState>Loading schedule…</EmptyState>
          )}
        </Stack>
      </CardContent>
    </Card>
  );
}

export default function SchedulePage() {
  const { schedules, runs } = useDashboard();
  return (
    <>
      <PageHeading
        eyebrow="Automation, at your pace"
        title="Reports on your schedule."
        description="For each report, choose when the agent analyses the data, which period it covers, and who gets the email."
      />
      <Box
        sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 3, mb: 2 }}
      >
        <KindBlock kind="zones" />
        <KindBlock kind="riders" />
      </Box>
      <Typography variant="caption" color="text.secondary" component="p" sx={{ mb: 4 }}>
        Both reports share {schedules.zones?.max_daily_runs ?? '—'} runs per UTC day, one run at a
        time, and 30 seconds between runs. A scheduled run that finds another one in progress waits
        for it.
      </Typography>
      <Typography variant="h3" component="h2" sx={{ mb: 2 }}>
        Execution history
      </Typography>
      {!runs.length && <EmptyState>No runs yet.</EmptyState>}
      {runs.map((run) => (
        <Accordion key={run.id} variant="outlined" disableGutters>
          <AccordionSummary expandIcon={<ExpandMoreRounded />}>
            <Stack direction="row" spacing={2} alignItems="center" flexWrap="wrap" useFlexGap>
              <StatusChip label={run.status} />
              <Chip size="small" variant="outlined" label={kindLabel(run.kind)} />
              <Typography variant="body2">
                {run.source === 'schedule' ? 'Scheduled' : 'Manual'} · {date(run.started_at)}
              </Typography>
            </Stack>
          </AccordionSummary>
          <AccordionDetails>
            <Typography variant="caption" color="text.secondary">
              {run.model} · {run.mode} · MCP: {run.tool_calls?.join(', ') || '—'}
            </Typography>
            {(run.result || run.error) && (
              <Box component="pre" sx={{ fontSize: 12, whiteSpace: 'pre-wrap' }}>
                {run.result || run.error}
              </Box>
            )}
          </AccordionDetails>
        </Accordion>
      ))}
    </>
  );
}
