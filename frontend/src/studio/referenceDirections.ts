import type { Project, Source } from "./model";
import type { Recommendation } from "./academicDiscovery";

export type ResearchDirection = {
  id: string;
  topic: string;
  relevance: string;
  gap: string;
  gap_status: "potential";
  approach: string;
  contribution: string;
  evidence_limitations: string;
  paperType: string;
  evidence: { kind: "reference passage" | "abstract" | "publication metadata"; title: string; page: number | null; text?: string | null }[];
  sources: Recommendation[];
};

export type ReferenceTopics = {
  directions: ResearchDirection[];
  literature: Recommendation[];
  ranking: "complete" | "no_candidates" | "embeddings_unavailable";
  literature_count: number;
  provider_errors: Record<string, string>;
  dispatch_count: number;
  origin: "literature_only" | "ai";
};

export function referencePlanFor(project: Project, reference: Source, idea?: ResearchDirection): Partial<Project> {
  const prior = project.localReferencePlan;
  if ((!idea && !prior) || (prior?.topic === project.topic && prior.sourceId === reference.id)) return {};
  const direction = !project.direction || project.direction === prior?.direction ? idea?.approach ?? "" : project.direction;
  const generic = project.planningTopic &&
    `Identify an underexamined aspect of ${project.planningTopic.trim().replace(/[.!?]+$/u, "")} after reviewing the evidence, then define an original question.`;
  const contribution = !project.contribution || project.contribution === prior?.contribution || project.contribution === generic
    ? idea?.contribution ?? "" : project.contribution;
  const paperType = idea && !project.sections.length && (!project.planningTopic || project.paperType === prior?.paperType)
    ? idea.paperType : undefined;
  const gaps = project.gaps.filter(gap =>
    (gap.kind !== "Local suggestion" && gap.kind !== "Potential gap") || gap.sourceId !== prior?.sourceId || gap.description !== prior?.gap);
  if (idea) gaps.push({ id: crypto.randomUUID(), kind: "Potential gap", sourceId: reference.id, description: idea.gap });
  return {
    direction, contribution, gaps, ...(paperType && { paperType }),
    localReferencePlan: idea ? {
      sourceId: reference.id, topic: project.topic, direction: idea.approach, contribution: idea.contribution,
      gap: idea.gap, paperType,
    } : undefined,
  };
}
