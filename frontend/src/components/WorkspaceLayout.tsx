import { useCallback, useEffect, useRef, useState, type CSSProperties, type Dispatch, type PointerEvent, type SetStateAction } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { logOut, SignedInUser } from "../services/authApi";
import WorkspaceIcon from "./WorkspaceIcon";
import { Conversation, listConversations } from "../services/researchApi";
import { clearReadyPaperRequests, listReadyPapers, papersChanged, type Paper } from "../services/papersApi";
import ConversationNavigation from "./ConversationNavigation";
import { clampSidebarWidth, MAX_SIDEBAR_WIDTH, MIN_SIDEBAR_WIDTH, resizedSidebarWidth } from "../utils/sidebarWidth";
import ThemeToggle from "./ThemeToggle";
import { loginReturning, SESSION_EXPIRED_EVENT } from "../services/activity";
import { BrandMark } from "./Logo";

const workspaceSections: Record<string, string> = {
  "/home": "Dashboard", "/papers": "Library", "/research": "Research", "/studio": "Research Studio", "/admin": "Administration",
};

export type ConversationState = {
  ownerId: string;
  demoMode: boolean;
  conversations: Conversation[];
  setConversations: Dispatch<SetStateAction<Conversation[]>>;
  refreshConversations: () => Promise<void>;
};

export const FOCUS_MODE_EVENT = "citewise:focus-mode";

export default function WorkspaceLayout({ user, demoMode }: { user: SignedInUser; demoMode: boolean }) {
  const navigate = useNavigate();
  const location = useLocation();
  const [logoutError, setLogoutError] = useState("");
  const [signingOut, setSigningOut] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try { return localStorage.getItem(`citewise-sidebar-collapsed:${user.id}`) === "true"; }
    catch { return false; }
  });
  const [sidebarWidth, setSidebarWidth] = useState(() => {
    try { return clampSidebarWidth(localStorage.getItem(`citewise-sidebar-width:${user.id}`)); }
    catch { return clampSidebarWidth(undefined); }
  });
  const [resizingSidebar, setResizingSidebar] = useState(false);
  const resizeOriginRef = useRef<{ x: number; width: number } | null>(null);
  const previousUserSelectRef = useRef("");
  const previousCursorRef = useRef("");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const conversationVersionRef = useRef(0);
  const [papers, setPapers] = useState<Paper[]>([]);
  const sidebarExpanded = !sidebarCollapsed || drawerOpen;
  const initials = (user.name || user.email).trim().slice(0, 1).toUpperCase();
  const updateConversations = useCallback<Dispatch<SetStateAction<Conversation[]>>>((update) => {
    conversationVersionRef.current += 1;
    setConversations(update);
  }, []);
  const refreshConversations = useCallback(async () => {
    const version = conversationVersionRef.current;
    const items = await listConversations();
    if (version === conversationVersionRef.current) {
      conversationVersionRef.current += 1;
      setConversations(items);
    }
  }, []);
  const toggleSidebar = () => {
    if (window.matchMedia("(max-width: 900px)").matches) setDrawerOpen((current) => !current);
    else setSidebarCollapsed((current) => !current);
  };

  useEffect(() => { setDrawerOpen(false); }, [location.pathname]);
  useEffect(() => {
    // A writing workspace can ask for more room: collapse (or restore) the navigation without changing it on phones.
    const focus = (event: Event) => setSidebarCollapsed(Boolean((event as CustomEvent<boolean>).detail));
    window.addEventListener(FOCUS_MODE_EVENT, focus);
    return () => window.removeEventListener(FOCUS_MODE_EVENT, focus);
  }, []);
  useEffect(() => {
    // The server keeps generating while signed out; after signing in again the same page and project reopen.
    const expired = () => navigate(loginReturning(window.location), { replace: true });
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  }, [navigate]);
  useEffect(() => {
    let active = true;
    const version = conversationVersionRef.current;
    void listConversations().then((items) => {
      if (active && version === conversationVersionRef.current) {
        conversationVersionRef.current += 1;
        setConversations(items);
      }
    }).catch(() => {});
    let paperLoad = 0;
    const refreshPapers = () => {
      const load = ++paperLoad;
      void listReadyPapers(user.id).then((items) => {
        if (active && load === paperLoad) setPapers(items);
      }).catch(() => {});
    };
    refreshPapers();
    window.addEventListener(papersChanged, refreshPapers);
    return () => {
      active = false;
      window.removeEventListener(papersChanged, refreshPapers);
    };
  }, [user.id]);
  useEffect(() => {
    try { localStorage.setItem(`citewise-sidebar-collapsed:${user.id}`, String(sidebarCollapsed)); }
    catch { /* Sidebar remains usable without browser storage. */ }
  }, [sidebarCollapsed, user.id]);
  useEffect(() => {
    try { localStorage.setItem(`citewise-sidebar-width:${user.id}`, String(sidebarWidth)); }
    catch { /* Resizing remains usable without browser storage. */ }
  }, [sidebarWidth, user.id]);
  useEffect(() => () => {
    document.body.style.userSelect = previousUserSelectRef.current;
    document.body.style.cursor = previousCursorRef.current;
  }, []);

  function beginResize(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    resizeOriginRef.current = { x: event.clientX, width: sidebarWidth };
    previousUserSelectRef.current = document.body.style.userSelect;
    previousCursorRef.current = document.body.style.cursor;
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    setResizingSidebar(true);
  }

  function moveResize(event: PointerEvent<HTMLDivElement>) {
    const origin = resizeOriginRef.current;
    if (origin === null) return;
    setSidebarWidth(resizedSidebarWidth(origin.width, origin.x, event.clientX));
  }

  function endResize(event: PointerEvent<HTMLDivElement>) {
    if (resizeOriginRef.current === null) return;
    resizeOriginRef.current = null;
    document.body.style.userSelect = previousUserSelectRef.current;
    document.body.style.cursor = previousCursorRef.current;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    setResizingSidebar(false);
  }
  useEffect(() => {
    if (!drawerOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDrawerOpen(false);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [drawerOpen]);

  async function handleLogout() {
    setSigningOut(true);
    setLogoutError("");
    try {
      await logOut();
      clearReadyPaperRequests();
      navigate("/", { replace: true });
    } catch (error) {
      setLogoutError(error instanceof Error ? error.message : "Could not sign out.");
      setSigningOut(false);
    }
  }

  return (
    <div className={`workspace-shell${sidebarCollapsed ? " sidebar-collapsed" : ""}${drawerOpen ? " drawer-open" : ""}${resizingSidebar ? " sidebar-resizing" : ""}`}
      style={{ "--sidebar-width": `${sidebarWidth}px` } as CSSProperties}>
      <button className="workspace-toggle workspace-mobile-toggle" type="button"
        aria-label={drawerOpen ? "Close navigation" : "Open navigation"}
        aria-controls="workspace-sidebar" aria-expanded={drawerOpen}
        onClick={toggleSidebar}>
        <WorkspaceIcon name={drawerOpen ? "close" : "menu"} size={20} />
      </button>
      {drawerOpen && <button className="workspace-drawer-backdrop" type="button"
        aria-label="Close navigation" onClick={() => setDrawerOpen(false)} />}
      <aside id="workspace-sidebar" className="workspace-sidebar" aria-label="Workspace navigation">
        <div className="workspace-sidebar-header">
          {sidebarExpanded ? <>
            <Link className="workspace-brand-link" to="/home" aria-label="CiteWise dashboard"
              onClick={() => setDrawerOpen(false)}><BrandMark /><span className="workspace-sidebar-brand">CiteWise<span className="brand-period">.</span></span></Link>
            <Link to="/research#research-question" className="workspace-toggle workspace-sidebar-search"
              title="Search your papers" aria-label="Search your papers"
              onClick={() => { setDrawerOpen(false); document.getElementById("research-question")?.focus(); }}>
              <WorkspaceIcon name="search" size={19} />
            </Link>
            <button className="workspace-toggle workspace-sidebar-toggle" type="button"
              aria-label={drawerOpen ? "Close navigation" : "Collapse navigation"}
              aria-controls="workspace-sidebar" aria-expanded={true}
              onClick={toggleSidebar}><WorkspaceIcon name="panel" size={20} /></button>
          </> :
            <button className="workspace-toggle workspace-sidebar-logo" type="button"
              aria-label="Expand navigation" aria-controls="workspace-sidebar" aria-expanded={false}
              onClick={toggleSidebar}>
              <BrandMark />
            </button>}
        </div>
        <nav className="workspace-nav" aria-label="Main workspace" onClick={() => setDrawerOpen(false)}>
          <NavLink to="/home" title="Dashboard" aria-label="Dashboard" className={({ isActive }) => isActive ? "active" : ""}><WorkspaceIcon name="home" /><span className="workspace-nav-label">Dashboard</span></NavLink>
          <NavLink to="/papers" title="Library" aria-label="Library" className={({ isActive }) => isActive ? "active" : ""}><WorkspaceIcon name="library" /><span className="workspace-nav-label">Library</span></NavLink>
          <NavLink to="/research" title="Research" aria-label="Research" className={({ isActive }) => isActive ? "active" : ""}><WorkspaceIcon name="search" /><span className="workspace-nav-label">Research</span></NavLink>
          {!demoMode && <NavLink to="/studio" title="Research Studio" aria-label="Research Studio" className={({ isActive }) => isActive ? "active" : ""}><WorkspaceIcon name="edit" /><span className="workspace-nav-label">Research Studio</span></NavLink>}
          {user.role === "admin" && <NavLink to="/admin" title="Admin" aria-label="Admin" className={({ isActive }) => isActive ? "active" : ""}><WorkspaceIcon name="user" /><span className="workspace-nav-label">Admin</span></NavLink>}
        </nav>
        <div className="workspace-conversation-navigation">
          <ConversationNavigation conversations={conversations} setConversations={updateConversations} papers={papers}
            onOpen={() => setDrawerOpen(false)} />
        </div>
        <div className="workspace-sidebar-footer">
          <div className="workspace-account">
            <div className="workspace-profile">
              <span className="workspace-avatar">{initials}</span><span className="workspace-profile-text"><strong>{user.name || user.email}</strong><small>{user.role === "admin" ? "Administrator" : "Research workspace"}</small></span>
            </div>
          </div>
          <button type="button" title="Sign out" aria-label="Sign out" onClick={() => void handleLogout()} disabled={signingOut}><WorkspaceIcon name="logout" /><span className="workspace-nav-label">{signingOut ? "Signing out..." : "Sign out"}</span></button>
          {logoutError && <p role="alert">{logoutError}</p>}
        </div>
      </aside>
      {!sidebarCollapsed && <div className="workspace-sidebar-resize" role="separator" aria-label="Resize sidebar"
        aria-orientation="vertical" aria-valuemin={MIN_SIDEBAR_WIDTH} aria-valuemax={MAX_SIDEBAR_WIDTH}
        aria-valuenow={sidebarWidth} tabIndex={0} onPointerDown={beginResize} onPointerMove={moveResize}
        onPointerUp={endResize} onPointerCancel={endResize} onLostPointerCapture={endResize}
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft") setSidebarWidth((width) => clampSidebarWidth(width - 10));
          else if (event.key === "ArrowRight") setSidebarWidth((width) => clampSidebarWidth(width + 10));
          else if (event.key === "Home") setSidebarWidth(MIN_SIDEBAR_WIDTH);
          else if (event.key === "End") setSidebarWidth(MAX_SIDEBAR_WIDTH);
          else return;
          event.preventDefault();
        }} />}
      <div className="workspace-page">
        <header className="workspace-masthead">
          <nav aria-label="Current location">
            <Link to="/home">Workspace</Link><WorkspaceIcon name="chevron" size={13} />
            <span aria-current="page">{workspaceSections[location.pathname] ?? "CiteWise"}</span>
          </nav>
          <ThemeToggle className="site-theme-toggle" />
        </header>
        {demoMode && <div className="citewise-demo-banner" role="note">
          <strong>Demo Mode</strong> · Sample AI responses
        </div>}
        <Outlet context={{ conversations, setConversations: updateConversations, refreshConversations, demoMode, ownerId: user.id } satisfies ConversationState} />
      </div>
    </div>
  );
}
