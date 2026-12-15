export type EditorialReview = {
  decision?: string; reason?: string; revision?: number;
  issues?: {location?: string; problem?: string; requirement?: string}[];
};
export type ProductEditorial = {
  state: string;
  approved_revision_id?: string | null;
  commission?: {reason?: string; question?: string; unknowns?: string[]} | null;
  review?: EditorialReview | null;
  review_history?: EditorialReview[];
  progress?: string[];
  updated_at?: string;
};

export const editorialLabels: Record<string, string> = {
  candidate: "未安排深读", selected: "等待调研", researching: "研究中", reviewing: "审稿中", revising: "退回修订",
  approved: "已通过", needs_materials: "待补材料", retry: "待重试",
};

export function editorialActive(state?: string) {
  return state === "selected" || state === "researching" || state === "reviewing" || state === "revising";
}

export type ProductEditionRef = Pick<ProductEditorial, "state" | "approved_revision_id"> & {edition_date: string; item_id: string};
export function dailyEntryPath(day: string, board: string, id: string) {
  return `/daily/${encodeURIComponent(day)}/${encodeURIComponent(board)}/${encodeURIComponent(id)}`;
}
export function productEditionPath(ref: ProductEditionRef) {
  return dailyEntryPath(ref.edition_date, "products", ref.item_id);
}
