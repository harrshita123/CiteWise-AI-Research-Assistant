
import { ReactNode, lazy, Suspense, useEffect, useState } from "react";
import { Navigate, Route, Routes } from "react-router-dom";

import LandingPage from "./pages/LandingPage";
import LoginPage from "./pages/LoginPage";
import SignupPage from "./pages/SignupPage";



import DemoEntry from "./pages/DemoEntry";
import AuthLayout from "./components/AuthLayout";
import WorkspaceLayout from "./components/WorkspaceLayout";

import { AuthApiError, getCurrentUser, getDemoMode, SignedInUser } from "./services/authApi";

const ResearchStudioPage = lazy(() => import("./pages/ResearchStudioPage"));
const AdminPage = lazy(() => import("./pages/AdminPage"));
const PapersPage = lazy(() => import("./pages/PapersPage"));
const HomePage = lazy(() => import("./pages/HomePage"));
const ResearchPage = lazy(() => import("./pages/ResearchPage"));
const DesignPreview = lazy(() => import("./pages/DesignPreview"));

function GuestOnly({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<SignedInUser | null>(null);
  const [status, setStatus] = useState<"checking" | "guest" | "error">("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    getCurrentUser().then(
      (currentUser) => {
        if (active) setUser(currentUser);
      },
      (error: unknown) => {
        if (active) setStatus(error instanceof AuthApiError && error.status === 401 ? "guest" : "error");
      },
    );
    return () => { active = false; };
  }, [attempt]);

  if (user) {
    return <Navigate to="/home" replace />;
  }
  if (status === "checking") {
    return <main className="session-check" role="status">Checking your session...</main>;
  }
  if (status === "error") {
    return (
      <main className="session-check">
        <p>We could not check your session. Please make sure the backend is running.</p>
        <button className="primary-button" onClick={() => { setStatus("checking"); setAttempt((value) => value + 1); }}>
          Try again
        </button>
      </main>
    );
  }
  return <>{children}</>;
}

function WorkspaceRoute({ demoMode }: { demoMode: boolean }) {
  const [user, setUser] = useState<SignedInUser | null>(null);
  const [status, setStatus] = useState<"checking" | "error" | "expired">("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    getCurrentUser().then(
      (currentUser) => { if (active) setUser(currentUser); },
      (error: unknown) => {
        if (active) setStatus(error instanceof AuthApiError && error.status === 401 ? "expired" : "error");
      },
    );
    return () => { active = false; };
  }, [attempt]);

  if (status === "expired") return <Navigate to="/login" replace />;
  if (user) return <Suspense fallback={<main className="session-check" role="status">Loading your workspace...</main>}><WorkspaceLayout user={user} demoMode={demoMode} /></Suspense>;
  if (status === "error") return <main className="session-check">
    <p>We could not load your workspace. Please make sure the backend is running.</p>
    <button className="primary-button" onClick={() => { setStatus("checking"); setAttempt((value) => value + 1); }}>Try again</button>
  </main>;
  return <main className="session-check" role="status">Loading your workspace...</main>;
}

function ConnectedApp() {
  const [demoMode, setDemoMode] = useState<boolean | "checking" | "error">("checking");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    getDemoMode().then((enabled) => { if (active) setDemoMode(enabled); },
      () => { if (active) setDemoMode("error"); });
    return () => { active = false; };
  }, [attempt]);
  if (demoMode === "checking") return <main className="session-check" role="status">Loading CiteWise…</main>;
  if (demoMode === "error") return <main className="session-check">
    <p>We could not connect to CiteWise.</p>
    <button className="primary-button" onClick={() => { setDemoMode("checking"); setAttempt((value) => value + 1); }}>
      Try again
    </button>
  </main>;
  return (
    <Routes>
      {import.meta.env.DEV && <Route path="/__preview" element={<DesignPreview />} />}
      {/* The real CiteWise homepage in every mode; the demo starts from its Try demo action. */}
      <Route path="/" element={<LandingPage demo={Boolean(demoMode)} />} />
      {demoMode && <Route path="/demo-mode" element={<GuestOnly><DemoEntry /></GuestOnly>} />}
      <Route path="/login" element={<GuestOnly>{demoMode ? <DemoEntry /> : <LoginPage />}</GuestOnly>} />
      <Route path="/signup" element={<GuestOnly>{demoMode ? <DemoEntry /> : <SignupPage />}</GuestOnly>} />
      <Route element={<WorkspaceRoute demoMode={demoMode && import.meta.env.MODE !== "recording"} />}>
        <Route path="/home" element={<HomePage />} />
        <Route path="/research" element={<ResearchPage />} />
        <Route path="/studio" element={<ResearchStudioPage />} />
        <Route path="/compare" element={<Navigate to="/home" replace />} />
        <Route path="/evaluation" element={<Navigate to="/research" replace />} />
        <Route path="/admin" element={<AdminPage />} />
        <Route path="/papers" element={<PapersPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export default function App() {
  if (import.meta.env.VITE_FRONTEND_ONLY !== "true") return <ConnectedApp />;

  const demoUrl = import.meta.env.VITE_INTERACTIVE_DEMO_URL;
  return (
    <Routes>
      <Route path="/" element={<LandingPage />} />
      <Route path="*" element={
        <AuthLayout
          title="Frontend preview"
          description="Sign-in, PDF uploads, and research answers require a connected backend."
          footer="This preview does not collect sign-in details."
        >
          {demoUrl && <div className="auth-form">
            <a className="primary-button" href={demoUrl}>Open interactive demo</a>
          </div>}
        </AuthLayout>
      } />
    </Routes>
  );
}
