import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, queryKeys } from "@/api/client";
import markUrl from "@/assets/brand/mark.svg";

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
          "Signed in, but the browser did not store the session cookie. Allow cookies and open the dashboard in a regular tab.",
        );
        return;
      }
      queryClient.setQueryData(queryKeys.me, authenticated);
      navigate(safeNext(result.next), { replace: true });
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.status === 401) {
        setError("Wrong password.");
      } else if (requestError instanceof ApiError && requestError.status === 429) {
        setError("Too many attempts. Wait a few minutes and try again.");
      } else {
        setError(requestError instanceof Error ? requestError.message : "Could not sign in.");
      }
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="login-shell">
      <section className="login-brand">
        <a className="brand" href="/">
          <img className="brand-mark" src={markUrl} alt="" width={30} height={30} />
          <span>
            <strong>PolyWeather</strong>
            <small>Trading engine</small>
          </span>
        </a>
        <div className="login-copy">
          <p className="eyebrow">Daily high-temperature markets</p>
          <h1>
            Observation,
            <br />
            not prediction.
          </h1>
          <p>
            Read-only engine dashboard: equity, bracket ladders per event, positions, orders and data health.
          </p>
          <div className="login-points">
            <div className="login-point">
              <span className="dot" />
              Observed high and order book every cycle
            </div>
            <div className="login-point">
              <span className="dot" />
              Paper and live kept separate by mode
            </div>
            <div className="login-point">
              <span className="dot" />
              P&amp;L marked to the best bid
            </div>
          </div>
        </div>
        <div className="login-footer">
          <span>PolyWeather v{meta.data?.version ?? "—"}</span>
          <span>Read-only dashboard</span>
        </div>
      </section>
      <section className="login-panel">
        <div className="login-card">
          <div className="brand login-mobile-brand">
            <img className="brand-mark" src={markUrl} alt="" width={30} height={30} />
            <span>
              <strong>PolyWeather</strong>
              <small>Trading engine</small>
            </span>
          </div>
          <h2>Welcome back</h2>
          <p>Sign in to view the trading engine.</p>
          {error ? (
            <div className="form-error" role="alert">
              {error}
            </div>
          ) : null}
          <form onSubmit={submit} autoComplete="on">
            <div className="field">
              <label htmlFor="password">Password</label>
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
            <strong>Read-only.</strong> This dashboard never places orders or changes
            the engine configuration.
          </div>
        </div>
      </section>
    </div>
  );
}
