import { Suspense, useEffect } from "react";
import { NavLink, Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/api/client";
import markUrl from "@/assets/brand/mark.svg";
import type { Mode } from "@/api/types";
import { LoadingPage, Segmented } from "@/components/ui";
import { LIVE_REFETCH_MS, STALE_AFTER_MS, elapsed, enableLiveRefetch, useDataUpdatedAt, useNow } from "@/lib/live";
import { modeSearch, useMode, useSetMode } from "@/lib/mode";
import { useTheme } from "@/lib/theme";

export const NAV = [
  { href: "/", label: "Today", id: "today" },
  { href: "/positions", label: "Positions", id: "positions" },
  { href: "/orders", label: "Orders", id: "orders" },
  { href: "/performance", label: "Performance", id: "performance" },
  { href: "/strategy", label: "Strategy", id: "strategy" },
  { href: "/system", label: "System", id: "system" },
] as const;

const ICONS: Record<(typeof NAV)[number]["id"], string> = {
  today: "M3 12h4l3-8 4 16 3-8h4",
  positions: "M4 6h16M4 12h16M4 18h10",
  orders: "M7 4v16M7 20l-3-3M7 20l3-3M17 20V4M17 4l-3 3M17 4l3 3",
  performance: "M4 19V5M4 19h16M7 15l4-4 3 3 5-7",
  strategy: "M6 4v4M6 12v8M4 8h4v4H4zM18 4v10M18 18v2M16 14h4v4h-4zM12 4v2M12 10v10M10 6h4v4h-4z",
  system: "M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1",
};

function NavIcon({ id }: { id: (typeof NAV)[number]["id"] }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[id]} />
      {id === "system" ? <circle cx="12" cy="12" r="3.5" /> : null}
    </svg>
  );
}

const MODE_OPTIONS: { value: Mode; label: string }[] = [
  { value: "paper", label: "Paper" },
  { value: "live", label: "Live" },
];

const TIME_UTC = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", hour: "2-digit", minute: "2-digit", second: "2-digit" });

/** Age of the visible page's data, ticking every second; amber once it is stale. */
function UpdatedIndicator() {
  const queryClient = useQueryClient();
  const updatedAt = useDataUpdatedAt(queryClient);
  const now = useNow();
  if (!updatedAt) return null;
  const age = now - updatedAt;
  const stale = age > STALE_AFTER_MS;
  return (
    <span
      className={`updated ${stale ? "stale" : ""}`}
      title={`Data from ${TIME_UTC.format(updatedAt)} UTC. Refreshes every ${LIVE_REFETCH_MS / 1000} s while this tab is visible.`}
    >
      <span className="updated-dot" aria-hidden="true" />
      <span>
        <span className="updated-long">Updated </span>
        {elapsed(age)}
        <span className="updated-long"> ago</span>
      </span>
    </span>
  );
}

function ThemeToggle() {
  const [theme, toggle] = useTheme();
  const label = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
  return (
    <button className="icon-button" type="button" onClick={toggle} aria-label={label} title={label}>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {theme === "dark" ? (
          <>
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
          </>
        ) : (
          <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z" />
        )}
      </svg>
    </button>
  );
}

export function AppShell() {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  enableLiveRefetch(queryClient);
  const isFetching = useIsFetching();
  const mode = useMode();
  const setMode = useSetMode();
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
    refetchInterval: false,
  });
  const logout = useMutation({
    mutationFn: api.logout,
    onSettled: () => {
      queryClient.clear();
      navigate("/login", { replace: true });
    },
  });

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
            <div className="button-row">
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
    <div className={`app-shell mode-${mode}`}>
      <aside className="sidebar">
        <NavLink className="brand" to={{ pathname: "/", search }} aria-label="PolyWeather home">
          <img className="brand-mark" src={markUrl} alt="" width={30} height={30} />
          <span className="brand-text">
            <strong>PolyWeather</strong>
            <small>Trading engine</small>
          </span>
        </NavLink>
        <nav className="nav-section" aria-label="Main navigation">
          {NAV.map((item) => (
            <NavLink
              className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
              end={item.href === "/"}
              key={item.id}
              to={{ pathname: item.href, search }}
              title={item.label}
            >
              <NavIcon id={item.id} />
              <span className="nav-label">{item.label}</span>
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div className={`mode-line ${mode}`}>
            <span className="mode-dot" aria-hidden="true" />
            {mode === "live" ? "Live · real money" : "Paper · simulated"}
          </div>
          <div>v{meta.data?.version ?? "—"} · read-only</div>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <div className="topbar-title">
            <img className="topbar-mark" src={markUrl} alt="PolyWeather" width={26} height={26} />
            <strong className="topbar-name">{title}</strong>
            {mode === "live" ? (
              <span className="live-badge" title="Real-money account data">
                LIVE
              </span>
            ) : (
              <span className="paper-badge">PAPER</span>
            )}
          </div>
          <div className="topbar-actions">
            <UpdatedIndicator />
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
                aria-hidden="true"
              >
                <path d="M20 11a8.1 8.1 0 0 0-14.8-4.3L3 9" />
                <path d="M3 4v5h5" />
                <path d="M4 13a8.1 8.1 0 0 0 14.8 4.3L21 15" />
                <path d="M21 20v-5h-5" />
              </svg>
            </button>
            <ThemeToggle />
            <button
              className="button ghost sign-out"
              type="button"
              onClick={() => logout.mutate()}
              disabled={logout.isPending}
              aria-label="Sign out"
              title="Sign out"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 17l5-5-5-5M15 12H4" />
              </svg>
              <span>Sign out</span>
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
  );
}
