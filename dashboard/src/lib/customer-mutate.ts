export class CustomerMutationError extends Error {
  readonly metadata: Record<string, string>;

  constructor(message: string, response: Response, code?: string) {
    super(message);
    this.metadata = Object.fromEntries([...response.headers].filter(([key]) => key.startsWith("x-gateway-") || key === "retry-after"));
    this.metadata.http_status = String(response.status);
    if (code) this.metadata.error_code = code;
  }
}

export async function customerMutation(path: string, method: string, body?: unknown, signal?: AbortSignal) {
  const csrf = await fetch("/api/csrf", { cache: "no-store", signal });
  if (!csrf.ok) throw new Error("Unable to verify request.");
  const { token } = await csrf.json() as { token: string };
  const response = await fetch(`/api/customer/${path}`, {
    method, headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
    body: body === undefined ? undefined : JSON.stringify(body), signal,
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new CustomerMutationError(result?.error?.message ?? result?.message ?? "Unable to complete request.", response, result?.error?.code);
  }
  return response;
}
