import { Outlet } from "react-router-dom";

export function AppShell() {
  return (
    <div className="h-full flex flex-col bg-white dark:bg-gray-900">
      <Outlet />
    </div>
  );
}
