/* Dev-only visual preview of the redesigned workspace surfaces.
   Renders the shell + each page's real class structure with static data so the
   authenticated UI can be reviewed without a backend session. Not shipped:
   the route is registered only under import.meta.env.DEV. */
import WorkspaceIcon from "../components/WorkspaceIcon";

function Sidebar({ active }: { active: string }) {
  const nav = [
    ["home", "Dashboard"], ["library", "Library"], ["search", "Research"], ["edit", "Research Studio"],
  ] as const;
  return (
    <aside className="workspace-sidebar" aria-label="Workspace navigation">
      <div className="workspace-sidebar-header">
        <svg className="workspace-sidebar-book" viewBox="0 0 36 36" aria-hidden="true">
          <path d="M4 8c5 0 9 1.5 14 5v18c-5-3.5-9-5-14-5V8Z" /><path d="M32 8c-5 0-9 1.5-14 5v18c5-3.5 9-5 14-5V8Z" />
        </svg>
        <span className="workspace-sidebar-brand">CiteWise</span>
        <button className="workspace-toggle workspace-sidebar-search" aria-label="Search"><WorkspaceIcon name="search" size={19} /></button>
        <button className="workspace-toggle workspace-sidebar-toggle" aria-label="Collapse"><WorkspaceIcon name="panel" size={20} /></button>
      </div>
      <nav className="workspace-nav">
        {nav.map(([icon, label]) => (
          <a key={label} href="#" className={label.toLowerCase().startsWith(active) ? "active" : ""}>
            <WorkspaceIcon name={icon} /><span className="workspace-nav-label">{label}</span>
          </a>
        ))}
      </nav>
      <div className="workspace-conversation-navigation">
        <div className="research-history">
          <div className="research-history-section">
            <h2>Recent</h2>
            <ul>
              {["Limitations of RAG systems", "Transformer attention mechanisms", "RL for robot navigation"].map((t, i) => (
                <li key={t} className={i === 0 ? "selected" : ""}><button><strong>{t}</strong><small>2 hours ago</small></button></li>
              ))}
            </ul>
          </div>
        </div>
      </div>
      <div className="workspace-sidebar-footer">
        <div className="workspace-account"><div className="workspace-profile">
          <span className="workspace-avatar">A</span>
          <span className="workspace-profile-text"><strong>Amrit Raj</strong><small>Research workspace</small></span>
          <button className="workspace-theme-toggle" aria-label="Theme"><WorkspaceIcon name="user" size={16} /></button>
        </div></div>
        <button><WorkspaceIcon name="logout" /><span className="workspace-nav-label">Sign out</span></button>
      </div>
    </aside>
  );
}

function Dashboard() {
  const recent = [
    ["Attention Is All You Need.pdf", "ready"], ["RL-DOVS Navigation.pdf", "ready"],
    ["Soil Carbon Sequestration.pdf", "processing"], ["Minimum Wage Effects.pdf", "ready"],
  ] as const;
  const label = (s: string) => s === "ready" ? "Ready" : s === "processing" ? "Processing" : "Failed";
  return (
    <main className="home-main">
      <div className="home-header">
        <div><p className="home-eyebrow">Your workspace</p><h1>Good evening, Amrit</h1><p>Your research, grounded in evidence.</p></div>
        <a className="home-upload-button"><WorkspaceIcon name="upload" /> Upload paper</a>
      </div>
      <div className="home-columns">
        <div className="home-primary-column">
          <section className="home-stats">
            {([["lilac", "file", "24", "Papers"], ["blue", "check", "21", "Ready to explore"], ["teal", "clock", "3", "Processing"]] as const).map(([c, ic, n, lbl]) => (
              <div className="home-stat" key={lbl}><span className={`home-stat-icon ${c}`}><WorkspaceIcon name={ic} size={28} /></span><strong>{n}</strong><span>{lbl}</span><a>View library <WorkspaceIcon name="chevron" size={15} /></a></div>
            ))}
          </section>
          <section className="home-card home-continue">
            <h2>Continue with your research</h2>
            <div className="home-featured-paper">
              <span className="home-paper-cover"><WorkspaceIcon name="file" size={52} /><small>PDF</small></span>
              <div><h3>Attention Is All You Need</h3><p>15 pages · 57 evidence chunks</p><span>Added 29 Nov 2026</span></div>
              <a className="home-outline-link">Open PDF <WorkspaceIcon name="arrow" size={16} /></a>
            </div>
          </section>
          <section className="home-card home-recent">
            <div className="home-card-header"><h2>Recent papers</h2><a>View all papers <WorkspaceIcon name="chevron" size={16} /></a></div>
            <div className="home-table-wrap"><table><thead><tr><th>Paper</th><th>Status</th><th>Added</th><th /></tr></thead><tbody>
              {recent.map(([name, s]) => (
                <tr key={name}><td><WorkspaceIcon name="file" size={18} /><span>{name}</span></td>
                  <td><span className={`home-status home-status-${s}`}><WorkspaceIcon name={s === "ready" ? "check" : "clock"} size={16} />{label(s)}</span></td>
                  <td>29 Nov 2026</td><td><a><WorkspaceIcon name="arrow" size={18} /></a></td></tr>
              ))}
            </tbody></table></div>
          </section>
        </div>
        <div className="home-secondary-column">
          <section className="home-card home-actions"><h2>Quick actions</h2>
            {([["upload", "Upload PDF", "Add a paper to your library"], ["library", "Browse library", "See your papers and previews"], ["search", "Ask a question", "Research across your library"]] as const).map(([ic, t, d]) => (
              <a key={t}><span className="home-action-icon"><WorkspaceIcon name={ic} size={28} /></span><span><strong>{t}</strong><small>{d}</small></span><WorkspaceIcon name="chevron" size={19} /></a>
            ))}
          </section>
          <section className="home-card home-processing"><div className="home-card-header"><h2>Ingestion status</h2><a>View processing <WorkspaceIcon name="chevron" size={16} /></a></div>
            <ul><li><WorkspaceIcon name="file" size={19} /><span><strong>Soil Carbon Sequestration.pdf</strong><span className="home-status home-status-processing"><WorkspaceIcon name="clock" size={16} />Processing</span></span></li></ul>
          </section>
        </div>
      </div>
    </main>
  );
}

function Research() {
  return (
    <main className="research-main">
      <div className="research-header">
        <div><p className="label">Research</p><h1>Ask your library</h1><p className="research-intro">Grounded answers with page-level citations.</p></div>
        <a className="research-library-link"><WorkspaceIcon name="library" size={16} /> Library</a>
      </div>
      <div className="research-grid">
        <div className="research-content">
          <div className="research-transcript">
            <div className="research-conversation"><div className="research-message-list">
              <div className="research-message">
                <p className="research-message-question"><span>You</span><br />What are the limitations of retrieval-augmented generation?</p>
                <div className="research-message-answer"><span>CiteWise</span>
                  <p>RAG can introduce errors when retrieved context is incomplete or irrelevant to the query.<a className="answer-citation"> [1]</a> Quality depends heavily on retrieval precision.<a className="answer-citation"> [2]</a></p>
                  <div className="research-results"><div className="paper-chunk research-top-passage"><h3>Lewis et al., 2020 <span>Page 3 · §2.2</span></h3><p>Retrieved context may be <mark className="source-highlight">incomplete or irrelevant</mark>, leading the model to generate unsupported claims.</p><a>Open in paper →</a></div></div>
                </div>
              </div>
            </div></div>
          </div>
          <div className="question-recommendations">
            <div><h2>Suggested follow-ups</h2></div>
            <div className="question-recommendation-list">
              {["How does retrieval precision affect accuracy?", "What mitigations reduce hallucination?", "Compare RAG with fine-tuning"].map((q) => <button key={q}>{q}</button>)}
            </div>
          </div>
          <div className="research-composer">
            <div className="research-composer-row">
              <button className="research-attach-button" aria-label="Attach"><WorkspaceIcon name="upload" size={18} /></button>
              <textarea rows={1} placeholder="Ask anything about your papers…" defaultValue="" />
              <button className="research-send-button" aria-label="Send"><WorkspaceIcon name="arrow" size={18} /></button>
            </div>
          </div>
        </div>
        <aside className="research-history">
          <div className="research-history-heading"><div><p className="label">History</p><h2>Conversations</h2></div><span>12</span></div>
          <ul>{["Limitations of RAG", "Attention mechanisms", "Robot navigation RL"].map((t, i) => (
            <li key={t} className={i === 0 ? "selected" : ""}><button><strong>{t}</strong><small>2 hours ago</small></button></li>
          ))}</ul>
        </aside>
      </div>
    </main>
  );
}

function Library() {
  const papers = [
    ["Attention Is All You Need", "15 pages · 57 chunks", "ready"],
    ["RL-DOVS: Reinforcement Learning for Navigation", "22 pages · 88 chunks", "ready"],
    ["Soil Carbon Sequestration in Grasslands", "24 pages · 82 chunks", "processing"],
  ] as const;
  return (
    <main className="paper-main workspace-library-main">
      <p className="home-eyebrow">Library</p>
      <h1>Your research library</h1>
      <p className="paper-intro">Upload, organize, and inspect your research papers.</p>
      <div className="paper-upload">
        <div className="paper-upload-heading"><span className="paper-upload-icon"><WorkspaceIcon name="upload" size={24} /></span><div><h2>Upload a paper</h2><p>PDF up to 25 MB</p></div></div>
        <div className="paper-file-picker"><div className="paper-picker-copy"><strong>Drop a PDF here or browse</strong><small>Research articles, reviews, preprints, theses</small></div><span className="paper-picker-action">Browse</span></div>
      </div>
      <div className="paper-library-heading"><h2>Papers</h2><div className="paper-heading-actions"><span className="paper-list-count">24 papers</span></div></div>
      <ul className="paper-list">
        {papers.map(([title, meta, s]) => (
          <li key={title}><div className="paper-list-row">
            <button><span><strong>{title}</strong><small>{meta}</small></span><span className={`paper-status ${s}`}>{s === "ready" ? "Ready" : "Processing"}</span></button>
            <a className="secondary-button paper-list-view">View</a>
          </div></li>
        ))}
      </ul>
    </main>
  );
}

function Studio() {
  return (
    <main className="workspace-page"><div className="studio studio-wide">
      <div className="studio-header"><p className="label">Research Studio</p><h1>Write original research, grounded in evidence</h1><p>From idea to manuscript — discover references, build context, and draft with citations.</p></div>
      <div className="studio-pair studio-entry">
        {([["Start new research", "Begin from an idea. CiteWise finds references and builds your plan.", "edit"], ["Write a similar paper", "Start from an existing paper and develop an original contribution.", "library"]] as const).map(([t, d, ic]) => (
          <div className="studio-panel" key={t}><span className="studio-entry-icon"><WorkspaceIcon name={ic} size={21} /></span><h2>{t}</h2><p>{d}</p><button className="studio-button">Get started</button></div>
        ))}
      </div>
      <div className="studio-panel" style={{ marginTop: 16 }}>
        <h2>Recommended references</h2>
        <div className="studio-results">
          {["RL-DOVS: Reinforcement Learning for Autonomous Navigation", "Safe RL for Mobile Robots in Dynamic Environments", "Attention Is All You Need"].map((t) => (
            <a className="studio-item" key={t}><strong>{t}</strong><span>Evidence ready · 2022</span></a>
          ))}
        </div>
      </div>
    </div></main>
  );
}

export default function DesignPreview() {
  const page = new URLSearchParams(window.location.search).get("p") || "dashboard";
  const content = page === "research" ? <Research /> : page === "library" ? <Library />
    : page === "studio" ? <Studio /> : <Dashboard />;
  return (
    <div className="workspace-shell" style={{ "--sidebar-width": "272px" } as React.CSSProperties}>
      <Sidebar active={page} />
      <div className="workspace-page">{content}</div>
    </div>
  );
}
