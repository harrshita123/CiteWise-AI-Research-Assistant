import { ACTIVITY_HEADER, recentlyActive, SESSION_EXPIRED_EVENT } from "./activity";

type Area = "auth" | "papers" | "research" | "evaluation" | "discovery" | "studio";

export async function observedFetch(
  area: Area,
  url: string,
  options: RequestInit,
  correlationId: string | undefined = globalThis.crypto?.randomUUID?.(),
): Promise<Response> {
  const headers = new Headers(options.headers);
  if (correlationId) headers.set("X-Request-ID", correlationId);
  if (recentlyActive()) headers.set(ACTIVITY_HEADER, "1");
  const method = options.method ?? "GET";
  try {
    const response = await fetch(url, { ...options, headers });
    // A workspace request refused for an ended session sends the person to sign in, then back to the same page.
    if (response.status === 401 && area !== "auth") window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
    // An anonymous session check routinely returns 401.
    if (!response.ok && !(area === "auth" && url.endsWith("/me") && response.status === 401)) {
      console.warn("citewise_api_failure", {
        area, method, status: response.status,
        request_id: response.headers.get("X-Request-ID") ?? correlationId,
      });
    }
    return response;
  } catch (error) {
    if (!(error instanceof DOMException && error.name === "AbortError")) {
      console.warn("citewise_api_unreachable", { area, method, request_id: correlationId });
    }
    throw error;
  }
}

export function installBrowserDiagnostics(): void {
  window.addEventListener("error", () => console.error("citewise_runtime_error"));
  window.addEventListener("unhandledrejection", () => console.error("citewise_unhandled_rejection"));
}
