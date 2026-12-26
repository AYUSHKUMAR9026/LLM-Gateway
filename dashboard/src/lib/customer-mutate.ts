export async function customerMutation(path: string, method: string, body?: unknown, signal?: AbortSignal) {
  const csrf = await fetch("/api/csrf", { cache: "no-store", signal });
  if (!csrf.ok) throw new Error("Unable to verify request.");
  const { token } = await csrf.json() as { token: string };
  const response = await fetch(`/api/customer/${path}`, {
    method, headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
    body: body === undefined ? undefined : JSON.stringify(body), signal,
  });
  if (!response.ok) {
    const result = await response.json();
    throw new Error(result.error?.message ?? result.message ?? "Unable to complete request.");
  }
  return response;
}
