import type { Project } from "../studio/model";
import type { Conversation } from "../services/researchApi";
import type { SavedProject } from "../studio/studioApi";
import type { OrchestraRun } from "../studio/orchestraApi";

export const localDemo = import.meta.env.MODE === "recording";
export const demoUser = { id: "citewise-recording", email: "demo@citewise.example", name: "Research workspace", role: "user" } as const;
const key = "citewise.recording.v3";
export type StoredRun = { run: OrchestraRun; projectId: string; scenario: string; sectionIds: string[]; started: number; applied: number; preparing?: boolean };
type State = { signedIn: boolean; projects: SavedProject[]; scenario: Record<string, string>; runs: StoredRun[];
  conversations: Conversation[]; hiddenPapers: string[]; seeded: boolean; reviewExerciseInstalled?: boolean };
const initial = (): State => ({ signedIn: false, projects: [], scenario: {}, runs: [], conversations: [], hiddenPapers: [], seeded: false });
export function read(): State {
  try { const value = localStorage.getItem(key); return value ? { ...initial(), ...JSON.parse(value) } : initial(); }
  catch { return initial(); }
}
export function store(state: State) { localStorage.setItem(key, JSON.stringify(state)); }
export function resetDemo() {
  // Also remove the shared Studio's browser-side working copies and version ledger.
  for (const name of Object.keys(localStorage)) {
    if (name === key || name.startsWith("citewise") && name.endsWith(":" + demoUser.id)) localStorage.removeItem(name);
  }
  for (const name of Object.keys(sessionStorage)) {
    if (name === `citewise-research:${demoUser.id}` || name.startsWith(`citewise-research:${demoUser.id}:`)) sessionStorage.removeItem(name);
  }
  location.assign("/");
}

const files = new Map<string, Promise<unknown>>();
export function asset<T>(name: string): Promise<T> {
  let pending = files.get(name);
  if (!pending) {
    pending = fetch(`/demo/${name}`).then(response => {
      if (!response.ok) throw new Error("The prepared recording data could not be loaded.");
      return response.json();
    }).catch(error => { files.delete(name); throw error; });
    files.set(name, pending);
  }
  return pending as Promise<T>;
}
export const topicKey = (value: string) => value.normalize("NFKC").trim().replace(/\s+/g, " ").toLowerCase().replace(/[?!.]+$/, "");
export const fixtures = () => Promise.all(["social", "rag"].map(async kind => {
  const project = await asset<Project>(`${kind}-project-v3.json?edition=4`);
  const prose = [project.topic, project.problem, project.objectives, project.direction, project.researchQuestions,
    ...project.sections.filter(section => section.generated?.state !== "references").map(section => section.body)];
  if (prose.some(text => text?.includes("\u2014"))) throw new Error("A prepared manuscript contains unsupported punctuation.");
  return { kind, project };
}));
export function record(project: Project, version: number): SavedProject { return { project, version }; }
