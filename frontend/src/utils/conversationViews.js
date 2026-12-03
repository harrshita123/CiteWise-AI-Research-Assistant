export function conversationViews(conversations, papers = []) {
  const recents = [...conversations].sort((a, b) =>
    Date.parse(b.updated_at) - Date.parse(a.updated_at) || a.id.localeCompare(b.id));
  const folders = new Map();
  for (const paper of papers) folders.set(paper.id, []);
  for (const conversation of recents) {
    const items = folders.get(conversation.paper_id) ?? [];
    items.push(conversation);
    folders.set(conversation.paper_id, items);
  }
  return { saved: recents.filter((item) => item.saved === true), pinned: recents.filter((item) => item.pinned === true), folders, recents };
}


// Keep the independent groupings available to other consumers. The sidebar gives each
// conversation a single home, with older unsaved conversations filed under their PDFs.
export function sidebarConversationViews(conversations, papers = []) {
  const unique = new Map();
  for (const item of conversations) {
    const existing = unique.get(item.id);
    if (!existing || Date.parse(item.updated_at) > Date.parse(existing.updated_at)) unique.set(item.id, item);
  }
  const views = conversationViews([...unique.values()], papers);
  const pinned = views.pinned;
  const saved = views.saved.filter(item => !item.pinned);
  const recents = views.recents.filter(item => !item.pinned && !item.saved).slice(0, 5);
  const displayed = new Set([...pinned, ...saved, ...recents].map(item => item.id));
  const libraryIds = new Set(papers.map(paper => paper.id));
  const folders = new Map([...views.folders].flatMap(([id, items]) => {
    const remaining = items.filter(item => !displayed.has(item.id));
    return remaining.length || libraryIds.has(id) ? [[id, remaining]] : [];
  }));
  return { pinned, saved, recents, folders };
}
