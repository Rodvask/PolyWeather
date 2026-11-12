import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, queryKeys } from "@/api/client";

function safeNext(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//")) return "/";
  return value;
}

export function LoginPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const passwordRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const me = useQuery({
    queryKey: queryKeys.me,
    queryFn: api.me,
    staleTime: 30_000,
    retry: false,
  });
  const meta = useQuery({
    queryKey: queryKeys.meta,
    queryFn: api.meta,
    staleTime: 300_000,
  });

  useEffect(() => {
    if (me.data && me.data.authenticated) {
      navigate(next, { replace: true });
    }
  }, [me.data, navigate, next]);

  useEffect(() => {
    passwordRef.current?.focus();
  }, []);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const password = passwordRef.current?.value ?? "";
    if (!password) return;
    setPending(true);
    setError(null);
    try {
      const result = await api.login(password, next);
      queryClient.removeQueries({ queryKey: queryKeys.me });
      const authenticated = await api.me();
      if (!authenticated?.authenticated) {
        setError(
          "Signed in, but the browser did not retain the session cookie. Allow cookies and open the console in a top-level tab.",
        );
        return;
      }
      queryClient.setQueryData(queryKeys.me, authenticated);
      navigate(safeNext(result.next), { replace: true });
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.status === 401) {
        setError("Invalid password.");
      } else if (requestError instanceof ApiError && requestError.status === 429) {
        setError("Too many attempts. Wait a few minutes and try again.");
      } else {
        setError(requestError instanceof Error ? requestError.message : "Sign in failed.");
      }
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="login-shell">
      <section className="login-brand">
        <a className="brand" href="/">
          <span className="brand-mark">PW</span>
          <span>
            <strong>PolyWeather</strong>
            <small>Admin console</small>
          </span>
        </a>
        <div className="login-copy">
          <p className="eyebrow">Paper trading operations</p>
          <h1>
            Weather markets,
            <br />
            under control.
          </h1>
          <p>
            One console for data health, model versions, paper decisions and the path to autonomous execution.
          </p>
          <div className="login-points">
            <div className="login-point">
              <span className="dot" />
              Point-in-time market and weather data
            </div>
            <div className="login-point">
              <span className="dot" />
              Model registry, champions and drift signals
            </div>
            <div className="login-point">
              <span className="dot" />
              Shadow P&amp;L with no live order path
            </div>
          </div>
        </div>
        <div className="login-footer">
          PolyWeather v{meta.data?.version ?? "—"} · read-only admin · paper only
        </div>
      </section>
      <section className="login-panel">
        <div className="login-card">
          <div className="brand login-mobile-brand">
            <span className="brand-mark">PW</span>
            <span>
              <strong>PolyWeather</strong>
              <small>Admin console</small>
            </span>
          </div>
          <h2>Welcome back</h2>
          <p>Sign in to inspect the paper trading system.</p>
          {error ? (
            <div className="form-error" role="alert">
              {error}
            </div>
          ) : null}
          <form onSubmit={submit} autoComplete="on">
            <div className="field">
              <label htmlFor="password">Admin password</label>
              <input
                id="password"
                name="password"
                type="password"
                ref={passwordRef}
                autoComplete="current-password"
                required
              />
            </div>
            <button className="button primary login-submit" type="submit" disabled={pending}>
              {pending ? "Signing in…" : "Sign in"}
            </button>
          </form>
          <div className="login-note">
            <strong>Read-only by design.</strong> This console does not place orders, promote models or change
            risk limits. All trading is paper/shadow.
          </div>
        </div>
      </section>
    </div>
  );
}
