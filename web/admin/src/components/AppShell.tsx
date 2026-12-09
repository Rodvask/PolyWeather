import { Suspense, useEffect, useState } from "react";
import { NavLink, Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import markUrl from "@/assets/brand/mark.svg";
import type { Mode } from "@/api/types";
import { LoadingPage, Segmented } from "@/components/ui";
import { modeSearch, useMode, useSetMode } from "@/lib/mode";

export const NAV = [
  { href: "/", label: "Today", id: "today" },
  { href: "/positions", label: "Positions", id: "positions" },
  { href: "/orders", label: "Orders", id: "orders" },
  { href: "/performance", label: "Performance", id: "performance" },
  { href: "/system", label: "System", id: "system" },
] as const;

const ICONS: Record<(typeof NAV)[number]["id"], string> = {
  today: "M3 12h4l3-8 4 16 3-8h4",
  positions: "M4 6h16M4 12h16M4 18h10",
  orders: "M7 4v16M7 20l-3-3M7 20l3-3M17 20V4M17 4l-3 3M17 4l3 3",
  performance: "M4 19V5M4 19h16M7 15l4-4 3 3 5-7",
  system: "M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1",
};

function NavIcon({ id }: { id: (typeof NAV)[number]["id"] }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d={ICONS[id]} />
      {id === "system" ? <circle cx="12" cy="12" r="3.5" /> : null}
    </svg>
  );
}

const MODE_OPTIONS: { value: Mode; label: string }[] = [
  { value: "paper", label: "Paper" },
  { value: "live", label: "Live" },
];

export function AppShell() {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const isFetching = useIsFetching();
  const mode = useMode();
  const setMode = useSetMode();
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

  useEffect(() => {
    document.documentElement.dataset.mode = mode;
    document.title = mode === "live" ? "LIVE · PolyWeather" : "PolyWeather · Trading";
  }, [mode]);

  if (me.isPending) {
    return (
      <div className="login-shell single">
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
      <div className="login-shell single">
        <div className="login-panel">
          <div className="login-card">
            <h2>Dashboard unavailable</h2>
            <p className="muted">The dashboard process did not respond in time.</p>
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

  const title =
    NAV.find((item) => (item.href === "/" ? location.pathname === "/" : location.pathname.startsWith(item.href)))
      ?.label ?? "Today";
  const search = modeSearch(mode);

  return (
    <>
      <div className="nav-backdrop" onClick={() => setMenuOpen(false)} aria-hidden="true" />
      <div className={`app-shell mode-${mode}`}>
        <aside className="sidebar" aria-label="Main navigation">
          <NavLink className="brand" to={{ pathname: "/", search }}>
            <img className="brand-mark" src={markUrl} alt="" width={30} height={30} />
            <span>
              <strong>PolyWeather</strong>
              <small>Trading engine</small>
            </span>
          </NavLink>
          <nav className="nav-section">
            {NAV.map((item) => (
              <NavLink
                className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
                end={item.href === "/"}
                key={item.id}
                to={{ pathname: item.href, search }}
              >
                <NavIcon id={item.id} />
                {item.label}
              </NavLink>
            ))}
          </nav>
          <div className="sidebar-footer">
            <div className={`mode-line ${mode}`}>
              <span className="mode-dot" aria-hidden="true" />
              {mode === "live" ? "Live · real money" : "Paper · simulated"}
            </div>
            <div>
              v{meta.data?.version ?? "—"} · read-only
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
              <strong>{title}</strong>
              {mode === "live" ? (
                <span className="live-badge" title="Real-money account data">
                  LIVE
                </span>
              ) : (
                <span className="paper-badge">PAPER</span>
              )}
            </div>
            <div className="topbar-actions">
              <Segmented label="Trading mode" options={MODE_OPTIONS} value={mode} onChange={setMode} />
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
                className="button ghost"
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
