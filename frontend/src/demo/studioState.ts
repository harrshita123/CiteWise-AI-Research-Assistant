import type { Brief, Fixture, Scenario, Section, Source } from "./fixtures";

export const stages = ["Understand", "Research", "Write", "Review & Export"] as const;
export type Project = {
  id: string; scenario: Scenario; entry: "new" | "similar"; brief: Brief; title: string;
  stage: number; approved: string[]; sections: Section[]; current: string;
  history: Record<string, string[]>; citationStyle: "numeric" | "none"; disclosure: string;
  completeReplay: boolean;
};
const key = "citewise.demo.projects.v1";

export function projects(): Project[] {
  try { const saved = JSON.parse(localStorage.getItem(key) ?? "[]"); return Array.isArray(saved) ? saved : []; }
  catch { return []; }
}

export function save(project: Project) {
  const list = projects().filter(item => item.id !== project.id);
  try { localStorage.setItem(key, JSON.stringify([project, ...list])); return true; } catch { return false; }
}

export function createProject(fixture: Fixture, scenario: Scenario, entry: Project["entry"], topic: string): Project {
  const { domain, paperType, problem, objectives, researchQuestions, direction } = fixture;
  const contextual = topic !== fixture.topic;
  return { id: crypto.randomUUID(), scenario, entry, title: contextual ? topic : fixture.title,
    brief: { topic, domain: contextual ? "" : domain, paperType: contextual ? "" : paperType,
      problem: contextual ? "" : problem, objectives: contextual ? "" : objectives,
      researchQuestions: contextual ? "" : researchQuestions, direction: contextual ? "" : direction },
    stage: 0, approved: fixture.sources.map(source => source.id), sections: fixture.sections.map(section => ({ ...section, body: "" })),
    current: fixture.sections[0]?.id ?? "", history: {}, citationStyle: "numeric", completeReplay: false,
    disclosure: "This manuscript is replayed from a saved CiteWise validation run." };
}

export function renderMarkdown(project: Project, fixture: Fixture) {
  const references = new Map<string, { ordinal: number; source: Source }>();
  const sections = project.sections.filter(section => section.body.trim()).map(section => {
    const matches = new Map<number, string[]>();
    for (const claim of fixture.claims) {
      if (claim.sectionId !== section.id || !claim.text || !["Supported", "Partially supported"].includes(claim.status)) continue;
      const source = fixture.sources.find(row => row.id === claim.sourceId && row.verified && project.approved.includes(row.id));
      const start = section.body.indexOf(claim.text);
      if (!source || start < 0) continue;
      const last = start + claim.text.length;
      const position = /[.!?]/.test(section.body[last - 1]) ? last - 1 : last;
      const ids = matches.get(position) ?? [];
      if (!ids.includes(source.id)) ids.push(source.id);
      matches.set(position, ids);
    }
    let text = "", cursor = 0;
    for (const [offset, ids] of [...matches].sort(([a], [b]) => a - b)) {
      const refs = ids.map(id => {
        const source = fixture.sources.find(row => row.id === id)!;
        if (!references.has(id)) references.set(id, { ordinal: references.size + 1, source });
        return references.get(id)!.ordinal;
      });
      text += section.body.slice(cursor, offset) + (project.citationStyle === "numeric" ? ` [${refs.join(", ")}]` : "");
      cursor = offset;
    }
    return `## ${section.title}\n\n${text + section.body.slice(cursor)}`;
  });
  return [`# ${project.title}`, "> DEMO DRAFT — prepared research. Author edits and unchecked claims require review.",
    ...sections, ...(references.size ? ["## References", ...[...references.values()].map(({ ordinal, source }) => `[${ordinal}] ${source.reference}`)] : []),
    ...(project.disclosure.trim() ? ["## AI assistance disclosure", project.disclosure.trim()] : [])].join("\n\n") + "\n";
}
