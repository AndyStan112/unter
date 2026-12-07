import { ClerkProvider, SignIn, UserButton, useAuth } from '@clerk/react';
import { Alert, Box, Button, LinearProgress, Stack } from '@mui/material';
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { api, errorMessage, setTokenProvider } from '../services/api';
import type { RideSession } from '../types/ride';

interface Account {
  id: string;
  email: string;
  roles: ('passenger' | 'driver' | 'admin')[];
  profiles: RideSession['profiles'];
}

const AccountContext = createContext<Account | null>(null);
export const useAccount = () => useContext(AccountContext);

export function AccountButton() {
  const account = useAccount();
  return account ? <UserButton /> : null;
}

function Retry({ message, retry }: { message: string; retry: () => void }) {
  return (
    <Alert severity="error" action={<Button onClick={retry}>Retry</Button>}>
      {message}
    </Alert>
  );
}

function SignedInApp({
  children,
  getToken,
}: {
  children: ReactNode;
  getToken: () => Promise<string | null>;
}) {
  const [account, setAccount] = useState<Account>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    const clear = setTokenProvider(getToken);
    api<Account>('me').then(
      (value) => {
        if (active) setAccount(value);
      },
      (failure) => {
        if (active) setError(errorMessage(failure));
      },
    );
    return () => {
      active = false;
      clear();
    };
  }, [getToken, retry]);
  if (error)
    return (
      <Stack direction="row" spacing={2} sx={{ p: 2 }}>
        <Retry
          message={error}
          retry={() => {
            setError('');
            setRetry((value) => value + 1);
          }}
        />
        <UserButton />
      </Stack>
    );
  if (!account) return <LinearProgress />;
  return <AccountContext.Provider value={account}>{children}</AccountContext.Provider>;
}

function ClerkSession({ children }: { children: ReactNode }) {
  const { getToken, isLoaded, isSignedIn, userId, sessionId } = useAuth();
  if (!isLoaded) return <LinearProgress />;
  if (!isSignedIn)
    return (
      <Box sx={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', p: 2 }}>
        <SignIn routing="hash" />
      </Box>
    );
  return (
    <SignedInApp key={sessionId || userId} getToken={getToken}>
      {children}
    </SignedInApp>
  );
}

export function AuthGate({ children }: { children: ReactNode }) {
  const [key, setKey] = useState<string>();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    api<{ publishable_key: string }>('auth-config').then(
      (config) => {
        if (active) setKey(config.publishable_key);
      },
      (failure) => {
        if (active) setError(errorMessage(failure));
      },
    );
    return () => {
      active = false;
    };
  }, [retry]);
  if (error)
    return (
      <Retry
        message={error}
        retry={() => {
          setError('');
          setRetry((value) => value + 1);
        }}
      />
    );
  if (key === undefined) return <LinearProgress />;
  return key ? (
    <ClerkProvider publishableKey={key}>
      <ClerkSession>{children}</ClerkSession>
    </ClerkProvider>
  ) : (
    children
  );
}
