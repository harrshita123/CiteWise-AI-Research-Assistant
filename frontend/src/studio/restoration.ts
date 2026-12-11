/** Restoring a reopened Research Studio project from what it already saved, without repeating finished work. */

/** The inputs an evidence search depends on; an unchanged key means an automatic search would repeat the last one. */
export function recoveryKey(topic: string, approved: string[], target: number) {
  return JSON.stringify([topic.trim(), [...approved].sort(), target]);
}

/** The outline a reopened project already has: its saved prepared outline, else the titles of its written sections. */
export function savedOutline(project: { preparedOutline?: string[]; sections: { title: string; body?: string }[] }) {
  return project.preparedOutline?.length ? project.preparedOutline
    : project.sections.filter(section => section.body?.trim()).map(section => section.title);
}
