import { lazy } from "react";
import {
  createBrowserRouter,
  isRouteErrorResponse,
  RouterProvider,
  useRouteError,
} from "react-router-dom";
import { AppShell } from "@/components/AppShell";
import { Empty } from "@/components/ui";
import { LoginPage } from "@/pages/Login";

const TodayPage = lazy(() => import("@/pages/Today").then((module) => ({ default: module.TodayPage })));
const PositionsPage = lazy(() =>
  import("@/pages/Positions").then((module) => ({ default: module.PositionsPage })),
);
const OrdersPage = lazy(() => import("@/pages/Orders").then((module) => ({ default: module.OrdersPage })));
const PerformancePage = lazy(() =>
  import("@/pages/Performance").then((module) => ({ default: module.PerformancePage })),
);
const StrategyPage = lazy(() => import("@/pages/Strategy").then((module) => ({ default: module.StrategyPage })));
const SystemPage = lazy(() => import("@/pages/System").then((module) => ({ default: module.SystemPage })));

function RouteErrorPage() {
  const error = useRouteError();
  const message = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`
    : error instanceof Error
      ? error.message
      : "Unexpected application error.";
  return (
    <div className="login-shell single">
      <div className="login-panel">
        <div className="login-card">
          <h2>Dashboard error</h2>
          <p className="muted">{message}</p>
          <a className="button primary" href="/">
            Back to Today
          </a>
        </div>
      </div>
    </div>
  );
}

function NotFoundPage() {
  return (
    <div className="card">
      <div className="card-body">
        <Empty title="Page not found" copy="This route is not part of the dashboard." />
        <div className="center" style={{ paddingBottom: 16 }}>
          <a className="button" href="/">
            Back to Today
          </a>
        </div>
      </div>
    </div>
  );
}

export const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  {
    element: <AppShell />,
    errorElement: <RouteErrorPage />,
    children: [
      { index: true, element: <TodayPage /> },
      { path: "positions", element: <PositionsPage /> },
      { path: "orders", element: <OrdersPage /> },
      { path: "performance", element: <PerformancePage /> },
      { path: "strategy", element: <StrategyPage /> },
      { path: "system", element: <SystemPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
]);

export function App() {
  return <RouterProvider router={router} />;
}
