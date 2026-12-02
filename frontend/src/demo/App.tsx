import { lazy, Suspense, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import ThemeToggle from "../components/ThemeToggle";
import WorkspaceIcon from "../components/WorkspaceIcon";
import Logo, { BrandMark } from "../components/Logo";

const Research = lazy(() => import("./Research"));
const Studio = lazy(() => import("./Studio"));
export const sample = "Are most published research findings false in a continuous universe?";
const links = [
  { to: "/home", label: "Dashboard", icon: "home" },
  { to: "/papers", label: "Library", icon: "library" },
  { to: "/research", label: "Research", icon: "search" },
  { to: "/studio", label: "Research Studio", icon: "file" },
] as const;

export default function DemoApp() {
  const [entered, setEntered] = useState(() => {
    try { return localStorage.getItem("citewise.demo.entry") === "true"; } catch { return false; }
  });
  const navigate = useNavigate();
  function session(value: boolean) {
    try { localStorage.setItem("citewise.demo.entry", String(value)); } catch { /* browser storage is optional */ }
    setEntered(value);
    navigate(value ? "/home" : "/login");
  }
  if (!entered) return <main className="demo-entry">
    <header><Logo /><ThemeToggle className="demo-icon" /></header>
    <div className="demo-entry-body">
      <div><p className="demo-kicker">Demo mode · Prepared research data</p>
        <h1>Research with<br />evidence in view.</h1>
        <p>Read a paper, check a citation, and follow a prepared research project from the first question to the manuscript.</p>
      </div>
      <section className="demo-card demo-entry-card"><h2>Try CiteWise</h2>
        <p>The demo workspace runs in this browser. No account or password is needed.</p>
        <button className="demo-primary" onClick={() => session(true)}>Enter demo workspace</button>
      </section>
    </div>
  </main>;
  return <div className="demo-shell">
    <aside className="demo-sidebar"><Link to="/home" aria-label="CiteWise dashboard"><BrandMark /> <span>CiteWise</span></Link>
      <nav aria-label="Workspace">{links.map(({ to, label, icon }) =>
        <NavLink key={to} to={to}><WorkspaceIcon name={icon} size={19} />{label}</NavLink>)}</nav>
      <div className="demo-sidebar-footer"><span>Demo workspace</span><ThemeToggle className="demo-icon" />
        <button className="demo-plain" onClick={() => session(false)}>Exit demo</button></div>
    </aside>
    <main className="demo-content">
      <header className="demo-top"><span>Demo mode · Prepared research data</span></header>
      <Suspense fallback={<p className="demo-loading" role="status">Opening workspace…</p>}>
        <Routes>
          <Route path="/home" element={<Dashboard />} />
          <Route path="/papers" element={<Library />} />
          <Route path="/research" element={<Research />} />
          <Route path="/studio/*" element={<Studio />} />
          <Route path="*" element={<Navigate to="/home" replace />} />
        </Routes>
      </Suspense>
    </main>
  </div>;
}

function Dashboard() {
  return <div className="demo-page"><section className="demo-hero">
    <p className="demo-kicker">Your research workspace</p><h1>Make the evidence clear.</h1>
    <p>Explore a research paper or open a prepared writing project.</p>
    <Link className="demo-primary" to="/studio">Open Research Studio</Link>
  </section>
    <div className="demo-grid"><Link className="demo-card" to="/papers"><WorkspaceIcon name="library" /><h2>Library</h2><p>Open the public sample paper.</p></Link>
      <Link className="demo-card" to="/research"><WorkspaceIcon name="search" /><h2>Ask your paper</h2><p>Trace a prepared answer to its PDF passage.</p></Link>
      <Link className="demo-card" to="/studio"><WorkspaceIcon name="file" /><h2>Research Studio</h2><p>Explore two saved research workflows.</p></Link></div>
  </div>;
}

function Library() {
  return <div className="demo-page"><h1>Library</h1><p>Public research prepared for this demo.</p>
    <article className="demo-card demo-paper"><span className="demo-badge">Publication verified</span><h2>{sample}</h2>
      <p>Kleber Neves, Pedro B. Tan, and Olavo B. Amaral · PLOS ONE, 2022</p>
      <div className="demo-actions"><a className="demo-button" href="/demo/neves-2022.pdf" target="_blank" rel="noreferrer">Open PDF</a>
        <Link className="demo-primary" to="/research">Ask this paper</Link>
        <a className="demo-plain" href="/demo/neves-license.md">Source and license</a></div>
    </article></div>;
}
