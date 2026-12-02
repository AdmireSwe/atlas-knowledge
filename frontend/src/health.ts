export const healthPath = "/api/v1/health";

export async function checkApiHealth(signal: AbortSignal): Promise<boolean> {
  try {
    const response = await fetch(healthPath, {
      signal,
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) return false;

    const body: unknown = await response.json();
    return typeof body === "object" && body !== null && "status" in body && body.status === "ok";
  } catch {
    return false;
  }
}
