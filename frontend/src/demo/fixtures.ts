export type Scenario = "social" | "rag";
export type Section = { id: string; title: string; body: string };
export type Source = { id: string; title: string; authors: string; date: string; venue: string; doi: string; url: string; indexed: boolean; verified: boolean; reference: string };
export type Claim = { sectionId: string; status: string; sourceId: string; locator: string; text: string; supportingQuote: string | null };
export const briefFields = { topic: "Research topic", domain: "Domain", paperType: "Paper type", problem: "Research problem", objectives: "Main objective", researchQuestions: "Research questions", direction: "Proposed direction" };
export type Brief = Record<keyof typeof briefFields, string>;
export type Fixture = Brief & {
  title: string; sources: Source[]; sections: Section[]; claims: Claim[]; removed: {sectionId: string}[];
  revisions: {sectionId: string; original: string; revised: string}[];
  verification: string; gaps: string[]; matrix: Record<string, Record<string, string>>;
};

const pending = new Map<Scenario, Promise<Fixture>>();
export function loadFixture(id: Scenario) {
  let request = pending.get(id);
  if (!request) {
    request = fetch(`/demo/${id}-v1.json`).then(response => {
      if (!response.ok) throw new Error("The prepared project could not be loaded.");
      return response.json() as Promise<Fixture>;
    }).catch(error => { pending.delete(id); throw error; });
    pending.set(id, request);
  }
  return request;
}

export function coverage(data: Fixture, section: Section) {
  const assessed = data.claims.filter(claim => claim.sectionId === section.id &&
    ["Supported", "Partially supported", "Unsupported", "Conflicting"].includes(claim.status)
    && claim.text && section.body.includes(claim.text));
  const support = assessed.filter(claim => claim.status === "Supported");
  const partial = assessed.filter(claim => claim.status === "Partially supported");
  const papers = new Set([...support, ...partial].map(claim => claim.sourceId)).size;
  return { assessed, support, partial, papers, unsupported: assessed.length - support.length - partial.length,
    removed: data.removed.filter(item => item.sectionId === section.id).length,
    percent: assessed.length ? Math.round(100 * support.length / assessed.length) : null };
}
