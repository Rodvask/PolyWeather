import {
  createBrowserRouter,
  isRouteErrorResponse,
  RouterProvider,
  useRouteError,
} from "react-router-dom";
import { AppShell } from "@/components/AppShell";
import { DataPage } from "@/pages/DataPage";
import { LoginPage } from "@/pages/Login";
import { ModelsPage } from "@/pages/Models";
import { OpsPage } from "@/pages/Ops";
import { OverviewPage } from "@/pages/Overview";
import { PaperPage } from "@/pages/Paper";

function RouteErrorPage() {
  const error = useRouteError();
  const message = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`
    : error instanceof Error
      ? error.message
      : "Unexpected application error.";
  return (
    <div className="login-shell" style={{ gridTemplateColumns: "1fr" }}>
      <div className="login-panel">
        <div className="login-card">
          <h1>Console error</h1>
          <p className="muted">{message}</p>
          <a className="button primary" href="/">
            Back to overview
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
        <div className="empty" style={{ padding: "40px 18px" }}>
          <strong>Page not found</strong>
          <span>This route is not part of the admin console.</span>
        </div>
        <a className="button" href="/">
          Back to overview
        </a>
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
      { index: true, element: <OverviewPage /> },
      { path: "models", element: <ModelsPage /> },
      { path: "paper", element: <PaperPage /> },
      { path: "data", element: <DataPage /> },
      { path: "ops", element: <OpsPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
]);

export function App() {
  return <RouterProvider router={router} />;
}
