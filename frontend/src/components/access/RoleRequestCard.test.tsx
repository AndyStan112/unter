import { expect, it } from 'vitest';
import { latestByRole, requestState } from './RoleRequestCard';
import type { RoleRequest } from '../../types/access';

const base: RoleRequest = {
  id: 'r1',
  subject: 'user_1',
  email: 'a@example.com',
  role: 'driver',
  note: null,
  status: 'rejected',
  created_at: '2026-12-01T10:00:00Z',
  decided_at: null,
  decided_by: null,
};

it('keeps the newest request per role', () => {
  const newer = {
    ...base,
    id: 'r2',
    status: 'pending' as const,
    created_at: '2026-12-02T10:00:00Z',
  };
  const admin = { ...base, id: 'r3', role: 'admin' as const };
  const latest = latestByRole([newer, base, admin]);
  expect(latest.driver?.id).toBe('r2');
  expect(latest.admin?.id).toBe('r3');
});

it('lets people ask again only when nothing is open', () => {
  expect(requestState(true, undefined)).toBe('granted');
  expect(requestState(false, undefined)).toBe('none');
  expect(requestState(false, base)).toBe('rejected');
  expect(requestState(false, { ...base, status: 'pending' })).toBe('pending');
  expect(requestState(false, { ...base, status: 'approved' })).toBe('approved');
  expect(requestState(false, { ...base, status: 'revoked' })).toBe('none');
});
