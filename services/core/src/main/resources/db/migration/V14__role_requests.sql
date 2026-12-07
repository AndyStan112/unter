-- People ask for driver or admin access; an admin approves or rejects. Approved rows grant the role
-- to that Clerk account until revoked. At most one pending or approved request per account and role.
CREATE TABLE role_requests (
  id uuid PRIMARY KEY,
  clerk_subject text NOT NULL,
  email text NOT NULL CHECK (char_length(email) <= 320),
  role text NOT NULL CHECK (role IN ('driver', 'admin')),
  note text CHECK (char_length(note) <= 500),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'revoked')),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz,
  decided_by text CHECK (char_length(decided_by) <= 320)
);
CREATE UNIQUE INDEX role_requests_open ON role_requests (clerk_subject, role) WHERE status IN ('pending', 'approved');
CREATE INDEX role_requests_by_status ON role_requests (status, created_at DESC);
