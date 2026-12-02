import { Link } from "react-router-dom";

export function BrandMark() {
  return <span className="brand-mark" aria-hidden="true"><i /><i /></span>;
}

export default function Logo({ to = "/" }: { to?: string }) {
  return (
    <Link className="logo" to={to} aria-label="CiteWise home">
      <BrandMark /><span>CiteWise<span className="brand-period">.</span></span>
    </Link>
  );
}
