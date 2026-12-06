import { Button } from '@mui/material';
import AutoAwesomeRounded from '@mui/icons-material/AutoAwesomeRounded';
import { useNavigate } from 'react-router';
import { useDashboard } from '../../hooks/DashboardProvider';
import type { ReportKind } from '../../types/dashboard';
export function RunReportButton({ kind = 'zones' }: { kind?: ReportKind }) {
  const { busy, online, loading, runReport } = useDashboard();
  const navigate = useNavigate();
  return (
    <Button
      variant="contained"
      startIcon={<AutoAwesomeRounded />}
      disabled={busy || !online || loading}
      onClick={async () => {
        if (await runReport(kind))
          navigate(kind === 'zones' ? '/reports' : `/reports?kind=${kind}`);
      }}
    >
      {kind === 'zones' ? 'Run report now' : 'Run rider report now'}
    </Button>
  );
}
