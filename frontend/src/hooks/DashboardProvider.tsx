import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { api, errorMessage } from '../services/api';
import { useOnline } from './useOnline';
import type {
  ActivityEvent,
  DiscountPolicy,
  DiscountStats,
  Observation,
  Proposal,
  Report,
  ReportKind,
  RiderReport,
  Run,
  Schedule,
} from '../types/dashboard';
interface DashboardData {
  schedules: Record<ReportKind, Schedule | null>;
  observations: Observation[];
  /** Zone reports. */
  reports: Report[];
  riderReports: RiderReport[];
  runs: Run[];
  activity: ActivityEvent[];
  proposals: Proposal[];
  policy: DiscountPolicy | null;
  discountStats: DiscountStats | null;
}
interface DashboardContextValue extends DashboardData {
  loading: boolean;
  busy: boolean;
  online: boolean;
  message: string;
  clearMessage: () => void;
  refresh: () => Promise<void>;
  execute: (action: () => Promise<unknown>, success?: string) => Promise<boolean>;
  runReport: (kind?: ReportKind) => Promise<boolean>;
}
const initial: DashboardData = {
  schedules: { zones: null, riders: null },
  observations: [],
  reports: [],
  riderReports: [],
  runs: [],
  activity: [],
  proposals: [],
  policy: null,
  discountStats: null,
};
// What each part of the data is read from; the agent's endpoints take ?kind= (none means zones).
const SOURCES = [
  ['observations', 'observations'],
  ['reports', 'reports'],
  ['riderReports', 'reports?kind=riders'],
  ['runs', 'runs'],
  ['activity', 'activity'],
  ['proposals', 'proposals'],
  ['policy', 'discount-policy'],
  ['discountStats', 'stats/discounts'],
] as const;
const Context = createContext<DashboardContextValue | null>(null);
export function DashboardProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState(initial),
    [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false),
    [message, setMessage] = useState('');
  const lock = useRef(false),
    poll = useRef<Promise<void> | null>(null),
    mounted = useRef(true);
  const online = useOnline();
  const refresh = useCallback(async () => {
    if (!navigator.onLine) {
      setLoading(false);
      return;
    }
    try {
      const [zones, riders] = await Promise.all([
        api<Schedule>('schedule'),
        api<Schedule>('schedule?kind=riders'),
      ]);
      if (mounted.current) setData((old) => ({ ...old, schedules: { zones, riders } }));
      await Promise.all(
        SOURCES.map(async ([key, path]) => {
          try {
            const rows = await api<DashboardData[typeof key]>(path);
            if (mounted.current) setData((old) => ({ ...old, [key]: rows }));
          } catch (error) {
            if (mounted.current) setMessage(errorMessage(error));
          }
        }),
      );
    } catch (error) {
      if (mounted.current) setMessage(errorMessage(error));
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    mounted.current = true;
    const tick = () => {
      if (lock.current || poll.current) return;
      poll.current = refresh().finally(() => {
        poll.current = null;
      });
    };
    tick();
    const timer = window.setInterval(tick, 30000);
    window.addEventListener('online', tick);
    return () => {
      mounted.current = false;
      clearInterval(timer);
      window.removeEventListener('online', tick);
    };
  }, [refresh]);
  async function execute(action: () => Promise<unknown>, success = '') {
    if (lock.current) return false;
    lock.current = true;
    setBusy(true);
    setMessage('');
    try {
      if (poll.current) await poll.current;
      if (!navigator.onLine) throw new Error('Reconnect before making changes.');
      await action();
      await refresh();
      setMessage(success);
      return true;
    } catch (error) {
      setMessage(errorMessage(error));
      return false;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const runReport = (kind: ReportKind = 'zones') =>
    execute(
      async () => {
        const run = await api<Run>(kind === 'zones' ? 'run' : `run?kind=${kind}`, 'POST');
        if (run.status !== 'completed')
          throw new Error(run.error || `Report ${run.status}. See execution history.`);
      },
      kind === 'zones'
        ? 'Report ready. Review the proposals before approving any changes.'
        : 'Rider report ready. Read the warnings; discounts change only on the Discounts page.',
    );
  return (
    <Context.Provider
      value={{
        ...data,
        loading,
        busy,
        online,
        message,
        refresh,
        execute,
        runReport,
        clearMessage: () => setMessage(''),
      }}
    >
      {children}
    </Context.Provider>
  );
}
export function useDashboard() {
  const value = useContext(Context);
  if (!value) throw new Error('Missing DashboardProvider');
  return value;
}
