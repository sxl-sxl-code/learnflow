export type AuthSession = {
  access_token: string;
  token_type: string;
  expires_in: number;
  user_id: string;
  email: string;
  display_name: string;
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
