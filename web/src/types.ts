export type Candidate = {
  id: string;
  name: string;
  tagline: string;
  description: string;
  url: string;
  website: string;
  source: string;
  source_event_type?: string;
  source_date: string;
  collected_at: string;
  score: number;
  recommended: boolean;
  recommendation_reason: string;
  read: boolean;
  disposition: "inbox" | "later" | "ignored";
  note: string;
  selected: boolean;
  latest_draft_id?: string;
  current_batch?: boolean;
  product_list_eligible?: boolean;
  stale?: boolean;
  stale_sources?: string[];
  source_urls?: string[];
  selected_at?: string;
  latest_draft_ids?: Partial<Record<Platform, string>>;
  sources?: Source[];
  signals?: ProductSignal[];
  feedback?: ProductFeedback[];
  source_coverage?: {
    producthunt?: boolean;
    reddit?: boolean;
    hackernews?: boolean;
    github?: boolean;
    official?: boolean;
    pricing?: boolean;
  };
  raw_english?: { name?: string; tagline?: string; description?: string };
  recommendation_rank?: number;
  latest_material_snapshot_id?: string | null;
  latest_insight_revision_id?: string | null;
  pinned_insight_revision_id?: string | null;
  insight_pin_version?: number;
  insight_summary?: { title: string; summary: string; summary_zh?: string; reader_question?: string; reading_status: string; media_status: string; created_at: string } | null;
  breakdown?: ProductBreakdown;
};
export type Job = {
  id: string;
  kind: string;
  candidate_id?: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  phase: string;
  retryable?: boolean;
  options?: { platform?: Platform; work_id?: string; work_revision?: number; daily_origin?: {edition_date: string; board: string; item_id: string; approved_revision_id?: string}; author_role?: string; query?: string; translate?: boolean; insight_revision_id?: string; budget?: { max_page_requests: number; max_model_calls: number } };
  message: string;
  error?: string;
  events: { at: string; phase: string; message: string }[];
  checkpoint: Record<string, unknown>;
  result?: { draft_id?: string; count?: number; search_id?: string; reason_code?: string; insight_revision_id?: string };
  created_at: string;
  updated_at: string;
};
export type Platform = "wechat" | "xiaohongshu";
export type DraftSummary = {
  platform?: Platform;
  id: string;
  candidate_id: string;
  product_name: string;
  title: string;
  current_revision: number;
  review_status: "needs_review" | "reviewed";
  created_at: string;
  updated_at: string;
};
export type Source = {
  id: string;
  url: string;
  title: string;
  excerpt: string;
  kind: string;
  fetched_at: string;
};
export type Revision = {
  platform?: Platform;
  revision: number;
  title: string;
  body_html: string;
  body_md: string;
  review_status: string;
  created_at: string;
  reason: string;
  research?: Draft["research"];
  research_unavailable?: boolean;
};
export type Export = {
  id: string;
  revision: number;
  files: { name: string; url: string }[];
  path: string;
  created_at: string;
};
export type Draft = DraftSummary & {
  review_hash?: string;
  body_html: string;
  body_md: string;
  content_plan?: Record<string, unknown>;
  xhs_pages?: {
    id: string;
    title: string;
    body_md: string;
    source_ids?: string[];
  }[];
  research: {
    work_id?: string;
    work_revision?: number;
    product_insight_revision_id?: string | null;
    product_insight_snapshot?: {id: string};
    approved_product?: {revision_id: string; title: string; sections: {heading: string; body: string; source_ids?: string[]}[];
      sources: {id: string; title: string; url: string}[]; figures: {url: string; caption: string}[]};
    case_id?: string;
    summary: string;
    angle: string;
    report_md: string;
    sources: Source[];
    claims?: unknown[];
    limitations: string[];
    product_brief?: ProductBriefSnapshotData;
  };
  revisions: Revision[];
  exports: Export[];
};
export type Settings = {
  trend_keywords?: string[];
  wechat_delivery?: { configured: boolean; enabled: boolean; personal_bound?: boolean; personal_connected?: boolean };
  source?: { configured: boolean; provider: string };
  sources?: {
    reddit?: { configured: boolean; provider: "scrapecreators" | "public" };
    hackernews?: { provider: "public"; requires_key: false };
    github?: { provider: "public"; requires_key: false };
    x?: { configured: boolean; provider: "x_official"; requires_key: true };
    xiaohongshu?: { configured: boolean; provider: string; interval_minutes: number; max_searches: number; window_hours: number; cache_hours: number };
    douyin?: { configured: boolean; provider: string };
  };
  model?: { configured: boolean; provider: string; model: string };
  reader?: string;
  direct?: boolean;
  data_dir?: string;
  days?: number;
};
export type Bootstrap = {
  product_editions?: Record<string, import("./productEditorial").ProductEditionRef & {intro?: string; leader_selected: boolean}>;
  candidates: Candidate[];
  jobs: Job[];
  drafts: DraftSummary[];
  preferences: Record<string, unknown>;
  source_status: Record<string, unknown>;
  settings: Settings;
  selected_candidate?: Candidate | null;
};

export type JobMaterials = {
  sources: Source[];
  limitations: string[];
  case_id?: string;
  status: Job["status"];
  phase: string;
};

export type XSearchSummary = {
  id: string;
  query: string;
  window_start: string;
  window_end: string;
  created_at: string;
  status: string;
  post_count: number;
  translation_status: string;
  has_more: boolean;
};
export type XPost = {
  id: string;
  text: string;
  url: string;
  created_at: string;
  author: { id: string; username?: string; name?: string };
  public_metrics: {
    like_count?: number;
    retweet_count?: number;
    reply_count?: number;
    quote_count?: number;
    [key: string]: number | undefined;
  };
  links?: string[];
  translation?: ProductFeedback["translation"];
};
export type XSearchRecord = XSearchSummary & {
  posts: XPost[];
  fetched_at?: string;
  job_id?: string;
  limitations: string[];
};

export type ProductSignal = {
  source: "producthunt" | "reddit" | "hackernews" | "github";
  created_at: string;
  collected_at: string;
  votes?: number;
  comments?: number;
  score?: number;
  rank?: number;
  stars?: number;
  forks?: number;
  open_issues?: number;
  event_type?: string;
  metrics_scope?: string;
};
export type ProductFeedback = {
  source: string;
  url: string;
  text: string;
  kind: "maker_statement" | "community_post" | "community_comment";
  author_role?: "maker" | "submitter" | "unknown";
  translation?: {
    status: "ready" | "failed" | "pending";
    text_zh?: string;
    source_hash: string;
    provider?: string;
    model?: string;
    translated_at?: string;
    error?: string;
  };
};
export type ProductBreakdown = {
  schema_version?: number;
  source_fingerprint?: string;
  pain_points?: string[];
  core_mechanism?: string;
  conclusion?: string;
  grounding?: Partial<
    Record<
      | "summary"
      | "pain_points"
      | "core_mechanism"
      | "audience"
      | "usage"
      | "commercialization"
      | "conclusion"
      | "recent_change"
      | "feedback_summary"
      | "recommendation_reason",
      string[]
    >
  >;
  status: "ready" | "failed" | "pending";
  summary: string;
  audience: string;
  usage: { input: string; actions: string[]; output: string };
  form: string[];
  recent_change: string;
  feedback_summary?: string;
  feedback_source_ids?: string[];
  recommendation_reason: string;
  commercialization: {
    customer: string;
    model: string;
    pricing: string;
    free_limits: string;
    analysis: string;
    source_ids: string[];
  };
  limitations: string[];
  source_ids: string[];
  generated_at?: string | null;
  model?: { provider: string; model: string };
  error?: string;
};

export type ProductBriefSnapshotData = {
  schema_version: number;
  candidate_id: string;
  product_name: string;
  generated_at?: string;
  source_fingerprint?: string;
  overview: string;
  pain_points?: string[];
  core_mechanism?: string;
  audience: string;
  usage?: { input: string; actions: string[]; output: string };
  form?: string[];
  recent_change?: string;
  commercialization?: ProductBreakdown["commercialization"];
  feedback_summary?: string;
  conclusion?: string;
  selection_reason?: string;
  limitations?: string[];
  source_refs: {
    id: string;
    discovery_source_id?: string;
    url: string;
    title: string;
    kind: string;
    fetched_at?: string;
    excerpt?: string;
    passages?: { id: string; text: string }[];
  }[];
  grounding?: Partial<
    Record<
      | "summary"
      | "pain_points"
      | "core_mechanism"
      | "audience"
      | "usage"
      | "commercialization"
      | "conclusion"
      | "recent_change"
      | "feedback_summary"
      | "recommendation_reason",
      string[]
    >
  >;
};

export type SourceRef = { material_snapshot_id: string; source_id: string; passage_id: string | null };
export type SnapshotSource = Source & {
  requested_url: string; passages: { id: string; text: string }[];
  source_date: string | null; truncated: boolean; attribution: string;
};
export type MaterialSnapshot = {
  id: string; candidate_id: string; created_at: string;
  sources: SnapshotSource[]; limitations: string[];
  web_research?: ProductWebResearch;
};
export type SearchRecord = {
  provider: string; status: string; searched_at?: string; error?: string;
};
export type ProductWebResearch = SearchRecord & {
  results?: { title: string; url: string; excerpt: string; kind?: string }[];
};
export type BlogWebSearch = SearchRecord & {
  url?: string; title?: string; previous_scope?: string; previous_chars?: number;
  body_chars?: number; block_count?: number; excerpt?: string;
};
export type InsightGap = {
  id: string; question: string; reason: string; reason_code: string;
  kind: string; source_refs: SourceRef[]; blocking: boolean;
};
export type InsightAsset = {
  id: string; kind: string; content_role: string; origin_page_url: string;
  source_refs: SourceRef[]; verification_status: string; adoption_status: string;
  url: string | null; filename: string | null; sha256: string | null;
  caption_zh: string; alt_zh: string; purpose: string; rights_note: string;
  capture?: {video_url?: string; timestamp_seconds?: number; duration_seconds?: number} | null;
  limitations: string[]; inspection: { result: string; file_sha256: string } | null;
};
export type ReadingBlock = {
  id: string; kind: 'text' | 'scenario' | 'steps' | 'comparison_table' | 'figure' | 'verdict';
  title: string; reader_question: string; purpose: string; body_md: string;
  source_refs: SourceRef[]; claim_refs: string[]; asset_refs: string[];
  limitations: string[]; visual_state: 'ready' | 'missing' | 'omitted'; omission_reason: string | null;
};
export type InsightPlan = {
  angle: string; reader: string; reader_promise: string; questions: string[];
  preliminary_claims: { id: string; text: string; kind: string; source_refs: SourceRef[] }[];
  block_plan: { id: string; title: string; reader_question: string; core_content: string }[];
  followup_tasks: { id: string; question: string; status: string; reason: string }[];
  visual_tasks: { id: string; purpose: string; status: string; fallback: string; reason: string }[];
  omissions: { topic: string; reason: string }[];
};
export type InsightRevisionSummary = {
  id: string; revision: number; title: string; milestone: 'text' | 'media';
  origin: string; reading_status: 'ready' | 'partial' | 'needs_materials';
  media_status: 'not_needed' | 'pending' | 'ready' | 'partial' | 'unavailable'; created_at: string;
};
export type ProductInsightRevision = InsightRevisionSummary & {
  candidate_id: string; job_id: string; material_snapshot_id: string; summary_zh?: string; plan: InsightPlan;
  blocks: ReadingBlock[]; assets: InsightAsset[]; adopted_asset_ids: string[]; gaps: InsightGap[];
};
export type ProductInsightData = {
  current: ProductInsightRevision | null; pinned_revision_id: string | null;
  available: InsightRevisionSummary[]; active_job_id: string | null; legacy_only: boolean;
  daily_editorial?: import("./productEditorial").ProductEditionRef;
};
