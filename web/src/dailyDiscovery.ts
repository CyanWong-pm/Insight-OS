/** Render the backend's historical comparison without recalculating it from browser activity. */
export type Discovery = {
  discovery_state?: "new" | "returning" | "repeat" | "stale" | "baseline";
  discovery_label?: string;
  last_seen_date?: string;
};

export function projectLists<T extends Discovery & { id: string }>(
  board?: { items: T[]; related_repositories?: T[]; status: string },
) {
  const primary = board?.items ?? [];
  const related = board?.related_repositories ?? [];
  const all = [...primary, ...related];
  // Old archives may have no comparison yet. An old Trending snapshot can
  // still be accompanied by genuinely new discoveries from another source.
  const eligible = (entry: T) => entry.discovery_state !== "repeat" && entry.discovery_state !== "stale";
  const freshPrimary = board?.status === "stale" ? [] : primary.filter(eligible);
  const freshRelated = related.filter(eligible);
  const fresh = [...freshPrimary, ...freshRelated];
  const previous = all.length - fresh.length;
  const discoveries = [
    ...fresh.filter(item => item.discovery_state !== "returning"),
    ...fresh.filter(item => item.discovery_state === "returning"),
  ];
  return { all, primary, related, fresh, freshPrimary, freshRelated, previous, discoveries };
}
