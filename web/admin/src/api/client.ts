import type {
  DataHealth,
  Me,
  Meta,
  Models,
  Ops,
  Overview,
  Paper,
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
  const timeoutMessage = "The admin API did not respond. Check the console process and retry.";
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
          : "Cannot reach the admin API. Check the connection and retry.",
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

  overview: () => request<Overview>("/api/v1/overview"),
  models: () => request<Models>("/api/v1/models"),
  paper: () => request<Paper>("/api/v1/paper"),
  data: () => request<DataHealth>("/api/v1/data"),
  ops: () => request<Ops>("/api/v1/ops"),
};

export const queryKeys = {
  meta: ["meta"] as const,
  me: ["me"] as const,
  overview: ["overview"] as const,
  models: ["models"] as const,
  paper: ["paper"] as const,
  data: ["data"] as const,
  ops: ["ops"] as const,
};
