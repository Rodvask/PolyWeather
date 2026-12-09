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
const SystemPage = lazy(() => import("@/pages/System").then((module) => ({ default: module.SystemPage })));

function RouteErrorPage() {
  const error = useRouteError();
  const message = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`
    : error instanceof Error
      ? error.message
      : "Error inesperado de la aplicación.";
  return (
    <div className="login-shell single">
      <div className="login-panel">
        <div className="login-card">
          <h2>Error del panel</h2>
          <p className="muted">{message}</p>
          <a className="button primary" href="/">
            Volver a Hoy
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
        <Empty title="Página no encontrada" copy="Esta ruta no forma parte del panel." />
        <div className="center" style={{ paddingBottom: 16 }}>
          <a className="button" href="/">
            Volver a Hoy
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
      { path: "posiciones", element: <PositionsPage /> },
      { path: "operaciones", element: <OrdersPage /> },
      { path: "rendimiento", element: <PerformancePage /> },
      { path: "sistema", element: <SystemPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
]);

export function App() {
  return <RouterProvider router={router} />;
}
