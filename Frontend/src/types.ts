export type Decision = 'approve' | 'partial' | 'reject' | 'query'

export interface User {
  username: string
  full_name: string
  role: 'officer' | 'supervisor'
}

export interface ClaimSummary {
  id: string
  claim_id: string
  policy_number: string
  claim_type: string
  source: string
  status: 'queued' | 'processing' | 'ready' | 'failed'
  stage: string
  progress: number
  error: string | null
  patient_name: string | null
  diagnosis: string | null
  hospital_name: string | null
  total_billed: number | null
  auto_decision: Decision | null
  auto_payable: number | null
  final_decision: Decision | null
  final_payable: number | null
  final_by: string | null
  assigned_to: string | null
  fraud_flags: string[]
  core_status: string | null
  created_at: string
  ready_at: string | null
  decided_at: string | null
  cost_inr: number
}

export type Box = [number, number, number, number] | null

export interface Source {
  page_id: string
  seq: number
  doc_type: string
  value: unknown
  box: Box
}

export interface Field {
  value: unknown
  sources: Source[]
  conflict: boolean
  items_sum?: number
}

export interface Line {
  id: string
  description: string
  amount: number
  category: string
  classified_by: string
  page_id: string
  seq: number
  box: Box
  payable: number
  deduction: number
  clause: string
  reason: string
}

export interface Step {
  step: string
  label: string
  amount: number
  clause: string | null
}

export interface Adjudication {
  plan?: string
  plan_name?: string
  eligible?: boolean
  reject_reasons?: { clause: string; reason: string }[]
  lines: Line[]
  steps: Step[]
  billed: number
  payable: number
  citations: { clause: string; text: string | null }[]
  notes?: string[]
  params?: Record<string, unknown>
  condition?: Record<string, unknown>
  decision: Decision
  reasons: string[]
  blockers: string[]
  ruleset?: string
  claim_type?: 'inpatient' | 'daycare'
}

export interface FraudFlag {
  code: string
  detail: string
  evidence: Record<string, unknown>
}

export interface PageMeta {
  id: string
  seq: number
  document_id: string
  page_no: number
  doc_type: string | null
  status: string
  width: number
  height: number
  duplicate_of: string | null
  error: string | null
  extraction: Record<string, unknown> | null
  has_ocr: boolean
}

export interface CoreSubmission {
  id: number
  request_id: string
  decision: string
  payable_amount: number
  status: string
  core_status: string | null
  reference_number: string | null
  attempts: number
  last_error: string | null
  created_at: string
  reconciled_at: string | null
}

export interface ClaimDetail extends ClaimSummary {
  network: boolean | null
  fields: (Record<string, Field> & { line_items?: unknown; room?: Record<string, unknown> | null; bills?: unknown }) | null
  policy: Record<string, unknown> | null
  adjudication: Adjudication | null
  fraud_flag_details: FraudFlag[]
  quality_notes: string[]
  final_reason: string | null
  timings: Record<string, number> | null
  llm_tokens: { in: number; out: number }
  pages: PageMeta[]
  documents: { id: string; filename: string; content_type: string; sha256: string }[]
  core_reference: string | null
  core_submissions: CoreSubmission[]
}

export interface AuditRow {
  id: number
  at: string
  claim_pk?: string | null
  actor: string
  actor_type: 'system' | 'human'
  action: string
  details: Record<string, unknown> | null
}
