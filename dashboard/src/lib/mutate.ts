export async function mutate(path: string, body: unknown) {
  const csrf = await fetch("/api/csrf", { cache: "no-store" });
  if (!csrf.ok) throw new Error("Unable to verify the request.");
  const { token } = await csrf.json() as { token: string };
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
    body: JSON.stringify(body),
  });
  const result: unknown = await response.json();
  if (response.status === 401 && path !== "/api/auth/login") {
    // Discard cached authenticated pages when the gateway rejects the session.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/login?expired=1");
    throw new Error("Your session has expired.");
  }
  if (!response.ok) {
    const message = result && typeof result === "object" && "message" in result && typeof result.message === "string"
      ? result.message : "Unable to complete this action.";
    throw new Error(message);
  }
  return result;
}
