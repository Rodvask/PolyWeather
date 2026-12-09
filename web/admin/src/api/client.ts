import type {
  EventObservations,
  Events,
  Journal,
  Me,
  Meta,
  Mode,
  OrderFilters,
  Orders,
  Performance,
  Positions,
  Summary,
  StrategyView,
  SystemView,
  TodayContext,
} from "./types";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

interface RequestOptions extends RequestInit {
  redirectOn401?: boolean;
}

const REQUEST_TIMEOUT_MS = 15_000;

function redirectToLogin(): void {
  const next = `${window.location.pathname}${window.location.search}`;
  window.location.assign(`/login?next=${encodeURIComponent(next)}`);
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { redirectOn401 = true, ...init } = options;
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  const timeoutMessage = "The dashboard API did not respond. Check the process and try again.";
  try {
    let response: Response;
    try {
      response = await fetch(path, {
        ...init,
        credentials: "same-origin",
        headers,
        signal: controller.signal,
      });
    } catch {
      throw new ApiError(
        0,
        controller.signal.aborted
          ? timeoutMessage
          : "Cannot reach the dashboard API. Check the connection and try again.",
      );
    }
    if (response.status === 401) {
      if (redirectOn401) redirectToLogin();
      throw new ApiError(401, "Unauthorized");
    }
    if (!response.ok) {
      let message = `Request failed (${response.status})`;
      try {
        const body = (await response.json()) as { detail?: string; error?: string };
        message = body.detail ?? body.error ?? message;
      } catch {
        /* keep the status message */
      }
      throw new ApiError(response.status, message);
    }
    return (await response.json()) as T;
  } catch (error) {
    if (controller.signal.aborted) throw new ApiError(0, timeoutMessage);
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  body: JSON.stringify(body),
});

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  return search.toString();
}

export const api = {
  meta: () => request<Meta>("/api/v1/meta", { redirectOn401: false }),

  me: async (): Promise<Me | null> => {
    try {
      return await request<Me>("/api/v1/auth/me", { redirectOn401: false });
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return null;
      throw error;
    }
  },

  login: (password: string, next: string) =>
    request<{ next: string }>("/api/v1/auth/login", {
      ...json({ password, next }),
      redirectOn401: false,
    }),

  logout: () =>
    request<{ ok: boolean }>("/api/v1/auth/logout", {
      method: "POST",
      redirectOn401: false,
    }),

  summary: (mode: Mode) => request<Summary>(`/api/v1/summary?${query({ mode })}`),
  events: (mode: Mode) => request<Events>(`/api/v1/events?${query({ mode })}`),
  positions: (mode: Mode) => request<Positions>(`/api/v1/positions?${query({ mode })}`),
  orders: (mode: Mode, filters: OrderFilters) =>
    request<Orders>(`/api/v1/orders?${query({ mode, ...filters })}`),
  performance: (mode: Mode) => request<Performance>(`/api/v1/performance?${query({ mode })}`),
  journal: (mode: Mode) => request<Journal>(`/api/v1/journal?${query({ mode })}`),
  system: (mode: Mode) => request<SystemView>(`/api/v1/system?${query({ mode })}`),
  strategy: (mode: Mode) => request<StrategyView>(`/api/v1/strategy?${query({ mode })}`),
  today: () => request<TodayContext>("/api/v1/today"),
  observations: (eventId: string) =>
    request<EventObservations>(`/api/v1/events/${encodeURIComponent(eventId)}/observations`),
};

export const queryKeys = {
  meta: ["meta"] as const,
  me: ["me"] as const,
  summary: (mode: Mode) => ["summary", mode] as const,
  events: (mode: Mode) => ["events", mode] as const,
  positions: (mode: Mode) => ["positions", mode] as const,
  orders: (mode: Mode, filters: OrderFilters) => ["orders", mode, filters] as const,
  performance: (mode: Mode) => ["performance", mode] as const,
  journal: (mode: Mode) => ["journal", mode] as const,
  system: (mode: Mode) => ["system", mode] as const,
  strategy: (mode: Mode) => ["strategy", mode] as const,
  today: ["today"] as const,
  observations: (eventId: string) => ["observations", eventId] as const,
};
