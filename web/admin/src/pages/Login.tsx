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
          "Sesión iniciada, pero el navegador no guardó la cookie. Permite cookies y abre el panel en una pestaña normal.",
        );
        return;
      }
      queryClient.setQueryData(queryKeys.me, authenticated);
      navigate(safeNext(result.next), { replace: true });
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.status === 401) {
        setError("Contraseña incorrecta.");
      } else if (requestError instanceof ApiError && requestError.status === 429) {
        setError("Demasiados intentos. Espera unos minutos y vuelve a probar.");
      } else {
        setError(requestError instanceof Error ? requestError.message : "No se pudo iniciar sesión.");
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
            <small>Motor de trading</small>
          </span>
        </a>
        <div className="login-copy">
          <p className="eyebrow">Mercados de temperatura máxima</p>
          <h1>
            Observación,
            <br />
            no predicción.
          </h1>
          <p>
            Panel de solo lectura del motor: equity, escaleras de brackets por ciudad, posiciones, órdenes y salud de los datos.
          </p>
          <div className="login-points">
            <div className="login-point">
              <span className="dot" />
              Máximo observado y libro en cada ciclo
            </div>
            <div className="login-point">
              <span className="dot" />
              Paper y live separados por modo
            </div>
            <div className="login-point">
              <span className="dot" />
              P&amp;L marcado al mejor bid
            </div>
          </div>
        </div>
        <div className="login-footer">
          PolyWeather v{meta.data?.version ?? "—"} · panel de solo lectura
        </div>
      </section>
      <section className="login-panel">
        <div className="login-card">
          <div className="brand login-mobile-brand">
            <span className="brand-mark">PW</span>
            <span>
              <strong>PolyWeather</strong>
              <small>Motor de trading</small>
            </span>
          </div>
          <h2>Bienvenido</h2>
          <p>Inicia sesión para ver el motor de trading.</p>
          {error ? (
            <div className="form-error" role="alert">
              {error}
            </div>
          ) : null}
          <form onSubmit={submit} autoComplete="on">
            <div className="field">
              <label htmlFor="password">Contraseña</label>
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
              {pending ? "Entrando…" : "Entrar"}
            </button>
          </form>
          <div className="login-note">
            <strong>Solo lectura.</strong> Este panel no envía órdenes ni cambia
            la configuración del motor.
          </div>
        </div>
      </section>
    </div>
  );
}
