import { createBrowserRouter, RouterProvider } from "react-router-dom";
import { AppShell } from "@/components/AppShell";
import { DataPage } from "@/pages/DataPage";
import { LoginPage } from "@/pages/Login";
import { ModelsPage } from "@/pages/Models";
import { OpsPage } from "@/pages/Ops";
import { OverviewPage } from "@/pages/Overview";
import { PaperPage } from "@/pages/Paper";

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
