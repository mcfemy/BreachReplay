import { lazy, Suspense } from "react";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import AppShell from "./components/AppShell";
import { useAuthStore } from "./store/auth";

const LoginPage = lazy(() => import("./pages/LoginPage"));
const RegisterPage = lazy(() => import("./pages/RegisterPage"));
const LandingPage = lazy(() => import("./pages/LandingPage"));
const TeaserLandingPage = lazy(() => import("./pages/TeaserLandingPage"));
const ScenarioLibraryPage = lazy(() => import("./pages/ScenarioLibraryPage"));
const SimulationRoomPage = lazy(() => import("./pages/SimulationRoomPage"));
const SessionMultiplayerLobbyPage = lazy(() => import("./pages/SessionMultiplayerLobbyPage"));
const SessionDebriefPage = lazy(() => import("./pages/SessionDebriefPage"));
const AdminDashboardPage = lazy(() => import("./pages/AdminDashboardPage"));
const ScenarioCinematicIntroPage = lazy(() => import("./pages/ScenarioCinematicIntroPage"));
const ResetPasswordPage = lazy(() => import("./pages/ResetPasswordPage"));
const UserProfilePage = lazy(() => import("./pages/UserProfilePage"));
const PricingPage = lazy(() => import("./pages/PricingPage"));
const DailyBreachPage = lazy(() => import("./pages/DailyBreachPage"));
const ActionConsolePage = lazy(() => import("./pages/ActionConsolePage"));
const RaceRoomPage = lazy(() => import("./pages/RaceRoomPage"));
const RedTeamPage = lazy(() => import("./pages/RedTeamPage"));
const ArenaLobbyPage = lazy(() => import("./pages/ArenaLobbyPage"));
const ArenaMatchPage = lazy(() => import("./pages/ArenaMatchPage"));
const ArenaDebriefPage = lazy(() => import("./pages/ArenaDebriefPage"));
const ArenaLeaderboardPage = lazy(() => import("./pages/ArenaLeaderboardPage"));
const LeaderboardPage = lazy(() => import("./pages/LeaderboardPage"));
const DossierPage = lazy(() => import("./pages/DossierPage"));
const CertificatePage = lazy(() => import("./pages/CertificatePage"));
const PublicReplayPage = lazy(() => import("./pages/PublicReplayPage"));
const PublicActionReplayPage = lazy(() => import("./pages/PublicActionReplayPage"));
// Dev-only visual harness (Phase 4). `import.meta.env.DEV` is false in
// production builds, so Vite DCE drops this lazy import and the route —
// /dev/ghost-playback must not ship publicly.
const GhostPlaybackHarnessPage = import.meta.env.DEV
  ? lazy(() => import("./pages/GhostPlaybackHarnessPage"))
  : null;
const GlobalIndexPage = lazy(() => import("./pages/GlobalIndexPage"));
const ArenaEventsPage = lazy(() => import("./pages/ArenaEventsPage"));
const ArenaEventDetailPage = lazy(() => import("./pages/ArenaEventDetailPage"));
const ArenaSpectatePage = lazy(() => import("./pages/ArenaSpectatePage"));
const OrgUploadPage = lazy(() => import("./pages/OrgUploadPage"));
const TeamsPage = lazy(() => import("./pages/TeamsPage"));
const NotFoundPage = lazy(() => import("./pages/NotFoundPage"));
const AuthCallbackPage = lazy(() => import("./pages/AuthCallbackPage"));
const SecurityPage = lazy(() => import("./pages/SecurityPage"));
const PrivacyPolicyPage = lazy(() => import("./pages/PrivacyPolicyPage"));
const TermsOfServicePage = lazy(() => import("./pages/TermsOfServicePage"));

const queryClient = new QueryClient();

const PageLoader = (
  <div className="min-h-screen bg-[#0a0b0d] flex items-center justify-center">
    <div className="w-8 h-8 border-2 border-yellow-500 border-t-transparent rounded-full animate-spin" />
  </div>
);

function AdminProtectedRoute({ children }: { children: React.ReactNode }) {
  const { token, user } = useAuthStore();
  if (!token) return <Navigate to="/login" replace />;
  if (user?.role !== "admin" && user?.role !== "ciso") return <Navigate to="/scenarios" replace />;
  return <>{children}</>;
}

function AuthenticatedShell() {
  const { token } = useAuthStore();
  if (!token) return <Navigate to="/login" replace />;
  return <AppShell />;
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Suspense fallback={PageLoader}>
          <Routes>
            {/* Public routes */}
            {/* Phase 1 teaser is live at "/". Roll back with a one-line
                change: swap the element back to <LandingPage />. The old
                page is untouched and still fully functional. */}
            <Route path="/" element={<TeaserLandingPage />} />
            {/* Phase 5 enterprise/consumer split: `/` speaks game language;
                the compliance/team pitch lives here. /classic was its old
                address and stays as a redirect so existing links keep working. */}
            <Route path="/enterprise" element={<LandingPage />} />
            <Route path="/classic" element={<Navigate to="/enterprise" replace />} />
            <Route path="/login" element={<LoginPage />} />
            <Route path="/register" element={<RegisterPage />} />
            <Route path="/pricing" element={<PricingPage />} />
            <Route path="/reset-password" element={<ResetPasswordPage />} />
            <Route path="/cert/:token" element={<CertificatePage />} />
            <Route path="/replay/:shareToken" element={<PublicReplayPage />} />
            <Route path="/r/:shareToken" element={<PublicActionReplayPage />} />
            {GhostPlaybackHarnessPage ? (
              <Route path="/dev/ghost-playback" element={<GhostPlaybackHarnessPage />} />
            ) : null}
            <Route path="/global-index" element={<GlobalIndexPage />} />
            <Route path="/arena/events" element={<ArenaEventsPage />} />
            <Route path="/arena/events/:eventId" element={<ArenaEventDetailPage />} />
            <Route path="/arena/events/:eventId/watch/:matchId" element={<ArenaSpectatePage />} />
            <Route path="/auth/callback" element={<AuthCallbackPage />} />
            <Route path="/security" element={<SecurityPage />} />
            <Route path="/privacy" element={<PrivacyPolicyPage />} />
            <Route path="/terms" element={<TermsOfServicePage />} />

            {/* Authenticated routes — all get the sidebar via AppShell */}
            <Route element={<AuthenticatedShell />}>
              <Route path="/scenarios" element={<ScenarioLibraryPage />} />
              <Route path="/daily" element={<DailyBreachPage />} />
              <Route path="/run/:runId" element={<ActionConsolePage />} />
              <Route path="/race/:runId" element={<RaceRoomPage />} />
              <Route path="/redteam" element={<RedTeamPage />} />
              <Route path="/arena" element={<ArenaLobbyPage />} />
              <Route path="/arena/match/:matchId" element={<ArenaMatchPage />} />
              <Route path="/arena/match/:matchId/debrief" element={<ArenaDebriefPage />} />
              <Route path="/arena/leaderboard" element={<ArenaLeaderboardPage />} />
              <Route path="/leaderboard" element={<LeaderboardPage />} />
              <Route path="/dossier" element={<DossierPage />} />
              <Route path="/settings" element={<UserProfilePage />} />
              <Route path="/org-upload" element={<OrgUploadPage />} />
              <Route path="/teams" element={<TeamsPage />} />
              <Route path="/session/:sessionId/intro" element={<ScenarioCinematicIntroPage />} />
              <Route path="/session/:sessionId" element={<SimulationRoomPage />} />
              <Route path="/session/:sessionId/lobby" element={<SessionMultiplayerLobbyPage />} />
              <Route path="/session/:sessionId/debrief" element={<SessionDebriefPage />} />
              <Route
                path="/admin"
                element={
                  <AdminProtectedRoute>
                    <AdminDashboardPage />
                  </AdminProtectedRoute>
                }
              />
            </Route>

            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </Suspense>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
