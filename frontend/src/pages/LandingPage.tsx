import { useState } from "react";
import { Link } from "react-router-dom";
import Logo, { BrandMark } from "../components/Logo";
import ThemeToggle from "../components/ThemeToggle";
import WorkspaceIcon from "../components/WorkspaceIcon";

const sourceUrl = "https://doi.org/10.1371/journal.pone.0277935";

const capabilities = [
  { name: "Build your library", icon: "library", kind: "library", description: "Keep papers, publication details, and original PDFs in one place." },
  { name: "Question the evidence", icon: "search", kind: "research", description: "Ask about a paper and jump from the answer to the exact supporting page." },
  { name: "Write from sources", icon: "edit", kind: "writing", description: "Discover references, review the evidence, and develop an original draft in Research Studio." },
] as const;

export default function LandingPage({ demo = false }: { demo?: boolean }) {
  // In the demo the same homepage leads into the prepared demo workspace instead of account sign-up.
  const start = demo ? "/demo-mode" : "/signup";
  const login = demo ? "/demo-mode" : "/login";
  const [tracing, setTracing] = useState(false);
  return (
    <div className="edition">
      <header className="edition-header">
        <Logo />
        <nav aria-label="Main navigation">
          <a className="edition-guide-link" href="#how-it-works">How it works</a>
          <Link to={login}>Log in</Link>
          <Link className="primary-button small" to={start}>{demo ? "Explore workspace" : "Get started"} <WorkspaceIcon name="arrow" size={15} /></Link>
          <ThemeToggle className="site-theme-toggle" />
        </nav>
      </header>
      <main>
        <section className="edition-hero" aria-labelledby="edition-title">
          <div className="edition-copy cw-reveal cw-reveal-1">
            <p className="edition-kicker"><span /> Research with verifiable sources</p>
            <h1 id="edition-title">Follow the<br /><em>evidence.</em></h1>
            <p>Read papers, ask sharper questions, and write with citations you can trace to the original page.</p>
            <div className="edition-actions">
              <Link className="primary-button" to={start}>{demo ? "Explore workspace" : "Start researching"} <WorkspaceIcon name="arrow" size={19} /></Link>
              <a className="edition-text-link" href="#how-it-works">See how it works <span aria-hidden="true">↓</span></a>
            </div>
          </div>

          <figure className={`edition-specimen cw-reveal cw-reveal-2${tracing ? " is-tracing" : ""}`} aria-labelledby="specimen-label">
            <figcaption id="specimen-label"><span>Interactive sample</span><WorkspaceIcon name="file" size={17} /></figcaption>
            <div className="edition-orbit" aria-hidden="true"><i /><i /><i /><i /></div>
            <div className="specimen-sheet">
              <div className="specimen-sheet-meta"><span>PLOS ONE</span><span>PAGE 02</span></div>
              <p>Are most published research findings false in a continuous universe?</p>
              <div className="specimen-rule" aria-hidden="true" />
              <blockquote id="sample-source">“In each experiment, scientists perform <mark>t-tests between two experimental groups.</mark>”</blockquote>
              <a href={sourceUrl} target="_blank" rel="noreferrer">Neves et al. (2022) <span aria-hidden="true">↗</span></a>
            </div>
            <div className="specimen-answer">
              <div className="specimen-answer-head"><BrandMark /><span>Ask your paper</span></div>
              <p className="specimen-question">How did the authors simulate each experiment?</p>
              <p>Each experiment compared two groups using a t-test.</p>
              <button type="button" className="specimen-citation" aria-pressed={tracing} aria-controls="sample-source"
                onClick={() => setTracing(value => !value)}>
                <span aria-hidden="true">[1]</span> {tracing ? "Passage highlighted" : "Trace to page 2"} <WorkspaceIcon name="arrow" size={16} />
              </button>
            </div>
          </figure>
        </section>
        <section className="edition-sources" aria-label="Academic discovery sources">
          <p>Academic discovery sources</p><ul><li>Crossref</li><li>OpenAlex</li><li>arXiv</li><li>Unpaywall</li></ul>
        </section>
        <section className="edition-method" id="how-it-works" aria-labelledby="method-title">
          <header>
            <p className="edition-kicker"><span /> The CiteWise workflow</p>
            <h2 id="method-title">From open question<br />to <em>original work.</em></h2>
          </header>
          <div className="edition-capabilities">
            {capabilities.map(capability => <article className={`edition-capability capability-${capability.kind}`} key={capability.kind}>
              <div className="capability-art" aria-hidden="true"><i /><i /><i /><span><WorkspaceIcon name={capability.icon} size={32} /></span></div>
              <h3>{capability.name}</h3><p>{capability.description}</p>
            </article>)}
          </div>
        </section>
        <section className="edition-ending">
          <div><h2>What are you<br />working on?</h2>
            <Link className="primary-button" to={start}>{demo ? "Explore workspace" : "Start researching"} <WorkspaceIcon name="arrow" size={19} /></Link></div>
          <div aria-hidden="true" className="edition-ending-art"><BrandMark /></div>
        </section>
      </main>
      <footer className="edition-footer"><Logo /><Link to={login}>Log in <WorkspaceIcon name="arrow" size={16} /></Link></footer>
    </div>
  );
}
