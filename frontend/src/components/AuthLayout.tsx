import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import Logo, { BrandMark } from "./Logo";
import ThemeToggle from "./ThemeToggle";

type Props = {
  title: string;
  description: string;
  footer: ReactNode;
  children: ReactNode;
};

export default function AuthLayout({ title, description, footer, children }: Props) {
  return (
    <main className="auth-page">
      <aside className="auth-intro">
        <Logo />
        <div className="auth-editorial">
          <h2>Stay close to<br /><em>the source.</em></h2>
          <p>Read the paper, check the evidence, and make your next draft stronger.</p>
        </div>
        <div className="auth-figure" aria-hidden="true"><i /><i /><i /><BrandMark /></div>
      </aside>

      <section className="auth-panel">
        <div className="mobile-logo"><Logo /></div>
        <ThemeToggle className="site-theme-toggle auth-theme-toggle" />
        <div className="auth-card cw-reveal cw-reveal-1">
          <h1>{title}</h1>
          <p className="auth-description">{description}</p>
          {children}
          {footer && <p className="auth-footer">{footer}</p>}
        </div>
        <Link className="back-link" to="/">← Back to home</Link>
      </section>
    </main>
  );
}
