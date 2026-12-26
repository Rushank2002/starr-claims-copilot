import { useEffect, useState } from 'react'
import { api, when } from '../api'

type Stats = { n: number; avg?: number; p50?: number; p90?: number; max?: number }
interface Metrics {
  claims: { total: number; by_status: Record<string, number>; by_auto_decision: Record<string, number>; by_final_decision: Record<string, number>; awaiting_decision: number; flagged: number }
  turnaround: { received_to_ready_seconds: Stats; ready_to_decision_minutes: Stats; received_to_decision_hours: Stats; baseline_days: number }
  officers: { decisions: number; overrides: number; override_rate: number | null; per_officer: Record<string, { decided: number; overrides: number }> }
  pipeline: { step_latency_ms: Record<string, Stats>; cost_inr_per_claim: Stats; jobs: Record<string, number>; pages_by_extractor: { ocr: number; llm: number; ocr_share: number | null }; llm_providers: Record<string, { model: string; cooling_down_s: number }> }
  core: { submissions: Record<string, number>; client: Record<string, number> }
}
interface EvalRunT { id: number; created_at: string; label: string; metrics: Record<string, any> }

const fmt = (s: Stats, unit: string, digits = 1) =>
  s.n ? `${s.p50?.toFixed(digits)}${unit} median · ${s.p90?.toFixed(digits)}${unit} p90 · n=${s.n}` : 'no data yet'

function Tile({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return <div className="tile"><div className="tile-label">{label}</div><div className="tile-value">{value}</div>{sub && <div className="tile-sub">{sub}</div>}</div>
}

function Counts({ m }: { m: Record<string, number> }) {
  const e = Object.entries(m)
  return e.length ? <span>{e.map(([k, v]) => `${k} ${v}`).join(' · ')}</span> : <span className="muted">—</span>
}

export default function MetricsPage() {
  const [m, setM] = useState<Metrics | null>(null)
  const [runs, setRuns] = useState<EvalRunT[]>([])
  const [detail, setDetail] = useState<{ per_claim: Record<string, any>[] } | null>(null)
  useEffect(() => {
    api<Metrics>('/api/metrics').then(setM)
    api<EvalRunT[]>('/api/evals').then(setRuns)
  }, [])
  if (!m) return <div className="muted">Loading…</div>
  const t = m.turnaround
  const latest = runs[0]?.metrics
  return (
    <div>
      <header className="page-head"><h1>Metrics &amp; evals</h1></header>
      <div className="tiles">
        <Tile label="Documents → recommendation" value={t.received_to_ready_seconds.n ? `${Math.round(t.received_to_ready_seconds.p50 ?? 0)} s` : '—'} sub={fmt(t.received_to_ready_seconds, 's', 0)} />
        <Tile label="Officer time per claim" value={t.ready_to_decision_minutes.n ? `${(t.ready_to_decision_minutes.p50 ?? 0).toFixed(1)} min` : '—'} sub={fmt(t.ready_to_decision_minutes, 'm')} />
        <Tile label="Received → decided" value={t.received_to_decision_hours.n ? `${(t.received_to_decision_hours.p50 ?? 0).toFixed(1)} h` : '—'} sub={`baseline ${t.baseline_days} days`} />
        <Tile label="Override rate" value={m.officers.override_rate === null ? '—' : `${(m.officers.override_rate * 100).toFixed(0)}%`} sub={`${m.officers.overrides} of ${m.officers.decisions} decisions`} />
        <Tile label="LLM cost per claim" value={m.pipeline.cost_inr_per_claim.n ? `₹${m.pipeline.cost_inr_per_claim.avg?.toFixed(2)}` : '—'} sub={fmt(m.pipeline.cost_inr_per_claim, '', 2)} />
        <Tile label="Pages read without LLM" value={m.pipeline.pages_by_extractor.ocr_share === null ? '—' : `${(m.pipeline.pages_by_extractor.ocr_share * 100).toFixed(0)}%`}
          sub={`OCR ${m.pipeline.pages_by_extractor.ocr} · LLM ${m.pipeline.pages_by_extractor.llm} · ` + Object.entries(m.pipeline.llm_providers).map(([k, v]) => `${k}${v.cooling_down_s ? ' (quota, ' + Math.ceil(v.cooling_down_s / 60) + 'm)' : ''}`).join(', ')} />
        <Tile label="Awaiting decision" value={m.claims.awaiting_decision} sub={`${m.claims.flagged} with fraud signals · ${m.claims.total} total`} />
      </div>

      <div className="grid2">
        <div className="card">
          <h3>Claims</h3>
          <p className="small">Status: <Counts m={m.claims.by_status} /></p>
          <p className="small">Copilot decisions: <Counts m={m.claims.by_auto_decision} /></p>
          <p className="small">Final decisions: <Counts m={m.claims.by_final_decision} /></p>
          <h3>Officers</h3>
          <table className="table compact"><thead><tr><th>Officer</th><th className="num">Decided</th><th className="num">Overrides</th></tr></thead>
            <tbody>{Object.entries(m.officers.per_officer).map(([k, v]) => <tr key={k}><td>{k}</td><td className="num">{v.decided}</td><td className="num">{v.overrides}</td></tr>)}</tbody></table>
        </div>
        <div className="card">
          <h3>Latency per pipeline step</h3>
          <table className="table compact"><thead><tr><th>Step</th><th className="num">median</th><th className="num">p90</th><th className="num">n</th></tr></thead>
            <tbody>{Object.entries(m.pipeline.step_latency_ms).map(([k, v]) => (
              <tr key={k}><td>{k}</td><td className="num">{((v.p50 ?? 0) / 1000).toFixed(2)} s</td><td className="num">{((v.p90 ?? 0) / 1000).toFixed(2)} s</td><td className="num">{v.n}</td></tr>))}</tbody></table>
          <h3>Core system</h3>
          <p className="small">Submissions: <Counts m={m.core.submissions} /></p>
          <p className="small">Client: <Counts m={m.core.client} /></p>
          <p className="small">Jobs: <Counts m={m.pipeline.jobs} /></p>
        </div>
      </div>

      <div className="card">
        <h3>Gold-set evals</h3>
        {!latest && <p className="muted">No eval runs yet. Run <code>python -m evals.run_evals</code> in backend/.</p>}
        {latest && (
          <div className="tiles">
            <Tile label="Decision accuracy" value={`${(latest.decision_accuracy * 100).toFixed(0)}%`} sub={runs[0].label} />
            <Tile label="Payable exact (±₹1)" value={`${(latest.payable_exact_rate * 100).toFixed(0)}%`} sub={`MAE ₹${latest.payable_mae_inr}`} />
            <Tile label="Field F1 (micro)" value={latest.field_f1_micro.f1} sub={Object.entries(latest.field_f1).map(([k, v]: [string, any]) => `${k} ${v.f1}`).join(' · ')} />
            <Tile label="Fraud flags P / R" value={`${latest.fraud_flags.precision ?? '—'} / ${latest.fraud_flags.recall ?? '—'}`} sub={`tp ${latest.fraud_flags.tp} · fp ${latest.fraud_flags.fp} · fn ${latest.fraud_flags.fn}`} />
            <Tile label="Cost per claim" value={latest.cost_inr_per_claim.avg !== null ? `₹${latest.cost_inr_per_claim.avg}` : '—'} />
          </div>
        )}
        <table className="table compact">
          <thead><tr><th>Run</th><th>When</th><th className="num">Decision acc.</th><th className="num">Payable exact</th><th className="num">Field F1</th><th /></tr></thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id}>
                <td>{r.label}</td><td className="small">{when(r.created_at)}</td>
                <td className="num">{r.metrics.decision_accuracy}</td><td className="num">{r.metrics.payable_exact_rate}</td>
                <td className="num">{r.metrics.field_f1_micro?.f1}</td>
                <td><button className="link" onClick={() => api<{ per_claim: any[] }>(`/api/evals/${r.id}`).then(setDetail)}>per claim</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        {detail && (
          <table className="table compact">
            <thead><tr><th>Claim</th><th>Gold</th><th>Got</th><th className="num">Gold ₹</th><th className="num">Got ₹</th><th>Flags exp.</th><th>Flags got</th><th>Fields wrong</th></tr></thead>
            <tbody>
              {detail.per_claim.map((r) => (
                <tr key={r.claim_id} className={r.decision_ok && r.payable_error <= 1 ? '' : 'deducted'}>
                  <td>{r.claim_id}</td><td>{r.gold_decision}</td><td>{r.decision ?? 'missing'}</td>
                  <td className="num">{r.gold_payable}</td><td className="num">{r.payable ?? '—'}</td>
                  <td className="small">{(r.flags_expected ?? []).join(', ')}</td><td className="small">{(r.flags_got ?? []).join(', ')}</td>
                  <td className="small">{['patient_name', 'admission_date', 'discharge_date', 'diagnosis', 'total_billed'].filter((f) => r[f] && !r[f].ok).map((f) => `${f}: ${r[f].pred} ≠ ${r[f].gold}`).join('; ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}
