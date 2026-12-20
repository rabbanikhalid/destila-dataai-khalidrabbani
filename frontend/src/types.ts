export type SourceRef = {
  file: string
  locator: string
  source_record_id: number
}

export type AskResult = {
  answer: string
  sources: SourceRef[]
  tool_calls: { name: string; arguments: Record<string, unknown>; seconds: number; source_record_ids?: number[] }[]
  seconds: number
  tokens: number
  api_requests: number
}

export type EvaluationSummary = {
  available: boolean
  deterministic?: {
    total: number
    passed: number
    failed: number
    categories: Record<string, { total: number; passed: number }>
    cases: { id: string; type: string; question: string; verdict: string; gold_source_recall: number; baseline_source_recall: number }[]
  }
  retrieval_recall?: { metric: string; source_cases: number; graph: number; plain_text: number }
  python_tests?: { total: number; passed: number; failures: number; errors: number; skipped: number } | null
  frontend_build_present?: boolean
  llm_answer_accuracy?: number | null
  message?: string
}

export type GraphElement = { data: Record<string, unknown> }
export type GraphResponse = {
  elements: { nodes: GraphElement[]; edges: GraphElement[] }
  source_count: number
  claim_count: number
  total_matching_claims?: number
  truncated?: boolean
}

export type EvidenceRecord = {
  source_record_id: number
  relative_path: string
  locator: string
  source_kind: string
  observed_at?: string | null
  observed_at_raw?: string | null
  speaker_or_author?: string | null
  raw_text?: string | null
  raw_json?: unknown
  document_chunks: { heading?: string; text: string; page_start?: number; page_end?: number }[]
  claims: { claim_id: string; predicate: string; literal_value?: string; claim_origin: string; evidence_role: string; conflict_group_id?: string }[]
}
