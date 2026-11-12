import { Suspense, useEffect, useState } from "react";
import { NavLink, Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import { LoadingPage } from "@/components/ui";

const nav = [
  { href: "/", label: "Overview", id: "overview" },
  { href: "/models", label: "Models", id: "models" },
  { href: "/paper", label: "Paper book", id: "paper" },
  { href: "/data", label: "Data health", id: "data" },
  { href: "/ops", label: "Automation", id: "ops" },
];

function NavIcon({ id }: { id: string }) {
  if (id === "overview") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <rect x="3" y="3" width="7" height="7" rx="1.5" />
        <rect x="14" y="3" width="7" height="7" rx="1.5" />
        <rect x="3" y="14" width="7" height="7" rx="1.5" />
        <rect x="14" y="14" width="7" height="7" rx="1.5" />
      </svg>
    );
  }
  if (id === "models") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 3 3 7.5 12 12l9-4.5L12 3Z" />
        <path d="m3 12 9 4.5 9-4.5" />
        <path d="m3 16.5 9 4.5 9-4.5" />
      </svg>
    );
  }
  if (id === "paper") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4 19V5" />
        <path d="M4 19h16" />
        <path d="m7 15 4-4 3 3 5-7" />
      </svg>
    );
  }
  if (id === "data") {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <ellipse cx="12" cy="5" rx="8" ry="3" />
        <path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5" />
        <path d="M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.6v.2h-4v-.2a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.6-1H2.8v-4H3a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1a1.7 1.7 0 0 0 1.9.3 1.7 1.7 0 0 0 1-1.6v-.2h4V3a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.6 1h.2v4H21a1.7 1.7 0 0 0-1.6 1Z" />
    </svg>
  );
}

export function AppShell() {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const isFetching = useIsFetching();
  const [menuOpen, setMenuOpen] = useState(false);
  const me = useQuery({
    queryKey: queryKeys.me,
    queryFn: api.me,
    staleTime: 60_000,
    retry: false,
  });
  const meta = useQuery({
    queryKey: queryKeys.meta,
    queryFn: api.meta,
    staleTime: 300_000,
  });
  const logout = useMutation({
    mutationFn: api.logout,
    onSettled: () => {
      queryClient.clear();
      navigate("/login", { replace: true });
    },
  });

  useEffect(() => {
    setMenuOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    document.body.classList.toggle("nav-open", menuOpen);
    return () => document.body.classList.remove("nav-open");
  }, [menuOpen]);

  if (me.isPending) {
    return (
      <div className="login-shell" style={{ gridTemplateColumns: "1fr" }}>
        <div className="login-panel">
          <div className="login-card">
            <div className="skeleton" style={{ minHeight: 120 }} />
            <div className="skeleton" style={{ marginTop: 12, minHeight: 60 }} />
          </div>
        </div>
      </div>
    );
  }

  if (me.isError && me.data === undefined) {
    return (
      <div className="login-shell" style={{ gridTemplateColumns: "1fr" }}>
        <div className="login-panel">
          <div className="login-card">
            <h1>Console unavailable</h1>
            <p className="muted">The admin process did not answer in time.</p>
            <div style={{ display: "flex", gap: 10, marginTop: 16 }}>
              <button className="button primary" type="button" onClick={() => void me.refetch()}>
                Retry
              </button>
              <a className="button" href="/login">
                Sign in
              </a>
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (me.data === null) {
    return <Navigate to="/login" replace />;
  }

  const title = nav.find((item) =>
    item.href === "/" ? location.pathname === "/" : location.pathname.startsWith(item.href),
  )?.label ?? "Overview";
  const mode = meta.data?.mode_label ?? "connecting";
  const version = meta.data?.version ?? "—";

  return (
    <>
      <div
        className="nav-backdrop"
        onClick={() => setMenuOpen(false)}
        onKeyDown={(event) => {
          if (event.key === "Enter") setMenuOpen(false);
        }}
        role="button"
        tabIndex={-1}
        aria-label="Close navigation"
      />
      <div className="app-shell">
        <aside className="sidebar" aria-label="Primary navigation">
          <NavLink className="brand" to="/">
            <span className="brand-mark">PW</span>
            <span>
              <strong>PolyWeather</strong>
              <small>Admin console</small>
            </span>
          </NavLink>
          <nav className="nav-section">
            <div className="nav-label">Operate</div>
            {nav.slice(0, 3).map((item) => (
              <NavLink
                className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
                end={item.href === "/"}
                key={item.id}
                to={item.href}
              >
                <span className="nav-glyph" aria-hidden="true">
                  <NavIcon id={item.id} />
                </span>
                {item.label}
              </NavLink>
            ))}
            <div className="nav-label" style={{ marginTop: 14 }}>
              Platform
            </div>
            {nav.slice(3).map((item) => (
              <NavLink
                className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
                key={item.id}
                to={item.href}
              >
                <span className="nav-glyph" aria-hidden="true">
                  <NavIcon id={item.id} />
                </span>
                {item.label}
              </NavLink>
            ))}
          </nav>
          <div className="sidebar-footer">
            <div>
              <span className="mode-dot" aria-hidden="true" />
              <strong>Paper mode</strong>
            </div>
            <div style={{ marginTop: 6 }}>
              v{version} · {mode}
            </div>
          </div>
        </aside>

        <div className="main">
          <header className="topbar">
            <div className="topbar-title">
              <button
                className="icon-button menu-button"
                type="button"
                onClick={() => setMenuOpen((open) => !open)}
                aria-label="Open navigation"
                aria-expanded={menuOpen}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
                  <path d="M4 7h16M4 12h16M4 17h16" />
                </svg>
              </button>
              <span className="hide-mobile">Operations</span>
              <span className="muted">/</span>
              <strong>{title}</strong>
            </div>
            <div className="topbar-actions">
              <span className="pill info">
                <span className="dot" />
                paper only
              </span>
              <button
                className="icon-button"
                type="button"
                onClick={() => queryClient.invalidateQueries()}
                disabled={isFetching > 0}
                aria-label="Refresh data"
                title="Refresh data"
              >
                <svg
                  className={isFetching > 0 ? "spin" : ""}
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M20 11a8.1 8.1 0 0 0-14.8-4.3L3 9" />
                  <path d="M3 4v5h5" />
                  <path d="M4 13a8.1 8.1 0 0 0 14.8 4.3L21 15" />
                  <path d="M21 20v-5h-5" />
                </svg>
              </button>
              <button
                className="icon-button"
                type="button"
                onClick={() => {
                  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
                  document.documentElement.dataset.theme = next;
                  localStorage.setItem("polyweather-theme", next);
                }}
                aria-label="Toggle theme"
              >
                <svg className="theme-icon theme-icon-dark" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
                </svg>
                <svg className="theme-icon theme-icon-light" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M21 12.8A8.5 8.5 0 1 1 11.2 3 6.6 6.6 0 0 0 21 12.8Z" />
                </svg>
              </button>
              <button
                className="logout-button"
                type="button"
                onClick={() => logout.mutate()}
                disabled={logout.isPending}
              >
                Sign out
              </button>
            </div>
          </header>
          <main className="content">
            <Suspense fallback={<LoadingPage cards={4} />}>
              <Outlet />
            </Suspense>
          </main>
        </div>
      </div>
    </>
  );
}
