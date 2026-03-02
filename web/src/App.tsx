import { lazy, Suspense } from "react";
import { Route, Routes } from "react-router-dom";
import { AppShell } from "./components/layout/AppShell";
import { LandingView } from "./components/landing/LandingView";
import { ChatView } from "./components/chat/ChatView";

const ResultsView = lazy(() =>
  import("./components/results/ResultsView").then((m) => ({
    default: m.ResultsView,
  }))
);
const ProfileView = lazy(() =>
  import("./components/profile/ProfileView").then((m) => ({
    default: m.ProfileView,
  }))
);

export default function App() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<LandingView />} />
        <Route path="/chat" element={<ChatView />} />
        <Route
          path="/results"
          element={
            <Suspense fallback={<div className="p-4">Loading...</div>}>
              <ResultsView />
            </Suspense>
          }
        />
        <Route
          path="/profile"
          element={
            <Suspense fallback={<div className="p-4">Loading...</div>}>
              <ProfileView />
            </Suspense>
          }
        />
      </Route>
    </Routes>
  );
}
