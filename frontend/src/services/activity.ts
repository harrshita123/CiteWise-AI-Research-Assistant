/**
 * Recent user activity, so the server renews the sign-in session only while a person is using CiteWise.
 * Background polling made without recent keyboard, pointer or scroll input is sent without the activity mark,
 * so an unattended tab still signs out after the inactivity timeout.
 */
export const ACTIVITY_HEADER = "X-CiteWise-Activity";
export const ACTIVE_WINDOW_MS = 5 * 60 * 1000;
export const SESSION_EXPIRED_EVENT = "citewise:session-expired";

let lastInteraction = 0;

export function noteInteraction(now = Date.now()): void {
  lastInteraction = now;
}

export function recentlyActive(now = Date.now()): boolean {
  return lastInteraction > 0 && now - lastInteraction <= ACTIVE_WINDOW_MS;
}

export function installActivityTracking(target: Pick<Window, "addEventListener"> = window): void {
  const mark = () => noteInteraction();
  for (const type of ["pointerdown", "keydown", "wheel", "touchstart", "scroll"]) {
    target.addEventListener(type, mark, { capture: true, passive: true });
  }
}

/** Only same-app workspace paths may be used as a return destination after signing in again. */
export function safeReturnPath(value: string | null): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.includes("\\")) return null;
  const path = value.split(/[?#]/)[0];
  return ["/home", "/research", "/studio", "/papers", "/admin"].includes(path) ? value : null;
}

/** The sign-in URL that returns to the given workspace location afterwards. */
export function loginReturning(location: { pathname: string; search: string }): string {
  const next = safeReturnPath(location.pathname + location.search);
  return next ? `/login?next=${encodeURIComponent(next)}` : "/login";
}
