import type { ClaimReview } from "../services/researchApi";

function claimStatus(status: string) {
  if (status === "supported") return ["verified", "Verified"];
  if (status === "partially_supported") return ["partial", "Partially supported"];
  if (status === "contradicted") return ["unverified", "Contradicted"];
  return ["unverified", "Unverified"];
}

export default function ResearchClaimChecks({ claims }: { claims?: ClaimReview[] }) {
  const visible = claims?.filter(claim => claim.text || claim.explanation);
  if (!visible?.length) return null;

  return <details className="answer-sources research-claim-checks">
    <summary>Claim checks ({visible.length})</summary>
    <ul>{visible.map((claim, index) => {
      const [kind, label] = claimStatus(claim.status);
      return <li key={index}>
        <strong className={`research-claim-status is-${kind}`}>{label}</strong>
        {claim.text && <p>{claim.text}</p>}
        {claim.explanation && <small>{claim.explanation}</small>}
      </li>;
    })}</ul>
  </details>;
}
