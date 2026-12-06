export type Concept = {
  id: string;
  name: string;
  description: string;
};

export type AuthSession = {
  access_token: string;
  token_type: string;
  expires_in: number;
  user_id: string;
  email: string;
  display_name: string;
};

export type LearningSession = {
  id: string;
  user_id: string;
  resource_id: string;
  status: string;
  clarification_question: string | null;
  concepts: Concept[];
};

export type Resource = {
  id: string;
  user_id: string;
  source_type: string;
  title: string;
  source_url: string | null;
  canonical_url: string | null;
  ingestion_status: "processing" | "completed" | "failed" | string;
  ingestion_attempts: number;
  last_ingestion_error: string | null;
  metadata: Record<string, unknown>;
};

export type SourceCitation = {
  resource_id: string;
  resource_title: string;
  source_url: string | null;
  content_unit_id: string;
  page: number | null;
  page_end: number | null;
  section: string | null;
  repo: string | null;
  path: string | null;
  language: string | null;
  symbol: string | null;
  line_start: number | null;
  line_end: number | null;
  commit_sha: string | null;
  snippet: string;
};

export type Question = {
  id: string;
  concept_id: string;
  question_type: string;
  prompt: string;
  difficulty: number;
};

export type Quiz = {
  id: string;
  session_id: string;
  status: string;
  questions: Question[];
};

export type Evaluation = {
  question_id: string;
  reference_answer: string;
  explanation: string;
  sources: SourceCitation[];
  correctness: number;
  completeness: number;
  reasoning_quality: number;
  covered_points: string[];
  missing_points: string[];
  misconceptions: string[];
  old_mastery: number;
  new_mastery: number;
};

export type QuizResult = {
  quiz_id: string;
  average_score: number;
  evaluations: Evaluation[];
  review_tasks_created: number;
};

export type Mastery = {
  concept_id: string;
  concept_name: string;
  mastery_score: number;
  level: number;
  confidence: number;
  correct_count: number;
  incorrect_count: number;
  misconceptions: string[];
  last_reviewed_at: string | null;
};

export type Memory = {
  id: string;
  scope_type: string;
  concept_id: string | null;
  concept_name: string | null;
  summary: string;
  evidence: Record<string, unknown>;
  updated_at: string;
};

export type Review = {
  id: string;
  concept_id: string;
  concept_name: string;
  due_at: string;
  priority: number;
  reason: string;
  status: string;
};

export type ConceptRelationType =
  | "prerequisite_of"
  | "is_a"
  | "applies_to"
  | "part_of"
  | "related_to"
  | "similar_to";

export type GraphNeighbor = {
  concept_id: string;
  concept_name: string;
  relation_type: ConceptRelationType;
  confidence: number;
};

export type ConceptGraphNode = {
  canonical_name?: string | null;
  aliases?: string[];
  category?: string | null;
  concept_type?: string | null;
  id: string;
  name: string;
  description: string;
  mastery_score: number;
  confidence: number;
  weakness: boolean;
  weakness_reasons: string[];
  prerequisites: GraphNeighbor[];
  prerequisite_for: GraphNeighbor[];
  related_concepts: GraphNeighbor[];
  source_evidence: SourceCitation[];
};

export type ConceptGraphEdge = {
  id: string;
  source_concept_id: string;
  target_concept_id: string;
  relation_type: ConceptRelationType;
  confidence: number;
  evidence: SourceCitation;
  evidence_items?: (SourceCitation & { evidence_text: string; extraction_method: string; semantic_support: string; model_confidence: number | null })[];
  evidence_count?: number;
  independent_source_count?: number;
  reliability_score?: number;
  verification_status?: string;
  extraction_method?: string;
};

export type ConceptGraph = {
  nodes: ConceptGraphNode[];
  edges: ConceptGraphEdge[];
};


export type AgentToolResult = {
  call_id: string;
  tool: string;
  status: "success" | "error";
  error_type: string | null;
  results: Array<Record<string, unknown> & { evidence_id?: string }>;
};

export type AgentRun = {
  run_id: string;
  trace_id: string;
  status: "completed" | "stopped" | "interrupted";
  final: { answer: string; citations: string[]; insufficient_evidence: boolean } | null;
  termination_reason: string | null;
  evidence: string[];
  tool_results: AgentToolResult[];
  telemetry: {
    tool_calls?: number;
    execution_seconds?: number;
    execution_ms?: number;
    turn_depth?: number;
    total_tokens?: number | null;
    usage_missing?: boolean;
  };
};

export type AgentRequest = {
  task: string;
  resource_ids: string[];
  parent_run_id?: string;
};
