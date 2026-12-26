import type { Decision } from '../types'

const FLAG_LABEL: Record<string, string> = {
  duplicate_bill: 'Duplicate bill',
  impossible_dates: 'Impossible dates',
  total_mismatch: 'Total mismatch',
  name_age_mismatch: 'Name/age mismatch',
}

export function DecisionBadge({ d, title }: { d: Decision | null | undefined; title?: string }) {
  if (!d) return <span className="muted">—</span>
  return <span className={`badge d-${d}`} title={title}>{d}</span>
}

export function FlagChips({ flags }: { flags: string[] }) {
  if (!flags?.length) return null
  return (
    <span className="chips">
      {flags.map((f) => <span key={f} className="chip flag">{FLAG_LABEL[f] ?? f}</span>)}
    </span>
  )
}

export function StatusPill({ status, stage, progress }: { status: string; stage?: string; progress?: number }) {
  if (status === 'ready') return <span className="pill ok">ready</span>
  if (status === 'failed') return <span className="pill bad">failed</span>
  return (
    <span className="pill busy" title={stage}>
      {stage || status} {progress ? `${progress}%` : ''}
      <span className="bar"><span style={{ width: `${progress || 2}%` }} /></span>
    </span>
  )
}

export const flagLabel = (f: string) => FLAG_LABEL[f] ?? f
