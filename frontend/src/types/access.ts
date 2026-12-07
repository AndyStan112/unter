export type AccessRole = 'driver' | 'admin';
export type RoleRequestStatus = 'pending' | 'approved' | 'rejected' | 'revoked';

export interface RoleRequest {
  id: string;
  subject: string;
  email: string;
  role: AccessRole;
  note: string | null;
  status: RoleRequestStatus;
  created_at: string;
  decided_at: string | null;
  decided_by: string | null;
}
