export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public code?: string,
  ) {
    super(message);
  }
}

let tokenProvider: (() => Promise<string | null>) | undefined;

export function setTokenProvider(provider: () => Promise<string | null>) {
  tokenProvider = provider;
  return () => {
    if (tokenProvider === provider) tokenProvider = undefined;
  };
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const provider = tokenProvider;
  const token = provider ? await provider() : null;
  if (provider && (!token || provider !== tokenProvider))
    throw new ApiError('Sign in to continue.', 401);
  let response: Response;
  try {
    response = await fetch(`/api/${path}`, {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: AbortSignal.timeout(/^run(\?|$)/.test(path) ? 120000 : 15000),
      headers: {
        'Content-Type': 'application/json',
        'X-Unter-Request': '1',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
  } catch {
    throw new ApiError('Connection lost. Reconnect and try again.', 0);
  }
  const data = response.status === 204 ? null : await response.json();
  if (!response.ok)
    throw new ApiError(
      response.status === 401
        ? 'Sign in to continue.'
        : data?.message ||
            (typeof data?.detail === 'string' ? data.detail : 'Please check the submitted values.'),
      response.status,
      data?.error,
    );
  return data as T;
}
export const errorMessage = (error: unknown) =>
  error instanceof Error ? error.message : 'Something went wrong. Please retry.';
