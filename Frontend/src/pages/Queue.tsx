import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, inr, when } from '../api'
import { DecisionBadge, FlagChips, StatusPill } from '../components/Badges'
import type { ClaimSummary } from '../types'

const VIEWS = [
  ['queue', 'Awaiting decision'],
  ['flagged', 'Flagged (query)'],
  ['processing', 'In pipeline'],
  ['decided', 'Decided'],
  ['all', 'All'],
] as const

function age(from: string) {
  const mins = (Date.now() - new Date(from).getTime()) / 60000
  if (mins < 60) return `${Math.round(mins)}m`
  if (mins < 48 * 60) return `${Math.round(mins / 60)}h`
  return `${Math.round(mins / 1440)}d`
}

export default function Queue() {
  const [view, setView] = useState<string>('queue')
  const [q, setQ] = useState('')
  const [mine, setMine] = useState(false)
  const [rows, setRows] = useState<ClaimSummary[]>([])
  const [counts, setCounts] = useState<Record<string, number>>({})
  const [err, setErr] = useState('')

  useEffect(() => {
    let alive = true
    const load = () =>
      api<{ items: ClaimSummary[]; counts: Record<string, number> }>(
        `/api/claims?view=${view}&mine=${mine}${q ? `&q=${encodeURIComponent(q)}` : ''}`,
      )
        .then((r) => { if (alive) { setRows(r.items); setCounts(r.counts); setErr('') } })
        .catch((e) => alive && setErr(e.message))
    load()
    const t = setInterval(load, 4000)
    return () => { alive = false; clearInterval(t) }
  }, [view, q, mine])

  return (
    <div>
      <header className="page-head">
        <div>
          <h1>Claims queue</h1>
          <p className="muted">
            {counts.awaiting_decision ?? 0} awaiting decision · {(counts.queued ?? 0) + (counts.processing ?? 0)} in pipeline
            {counts.failed ? ` · ${counts.failed} failed` : ''}
          </p>
        </div>
        <Link className="button primary" to="/upload">+ New claim</Link>
      </header>

      <div className="toolbar">
        <div className="tabs">
          {VIEWS.map(([v, label]) => (
            <button key={v} className={view === v ? 'tab active' : 'tab'} onClick={() => setView(v)}>{label}</button>
          ))}
        </div>
        <div className="toolbar-right">
          <label className="check"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} /> Mine</label>
          <input className="search" placeholder="Claim or policy no." value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      </div>

      {err && <div className="error">{err}</div>}
      <div className="card flush">
        <table className="table">
          <thead>
            <tr>
              <th>Claim</th><th>Patient / diagnosis</th><th className="num">Billed</th><th>Copilot</th>
              <th className="num">Payable</th><th>Signals</th><th>Final</th><th>Status</th><th>Age</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <tr key={c.id}>
                <td>
                  <Link to={`/claims/${c.id}`} className="strong">{c.claim_id}</Link>
                  <div className="muted small">{c.policy_number}{c.claim_type === 'daycare' && <span className="chip type">Day-care</span>}</div>
                </td>
                <td>
                  {c.patient_name ?? <span className="muted">—</span>}
                  <div className="muted small">{c.diagnosis ?? ''}{c.hospital_name ? ` · ${c.hospital_name}` : ''}</div>
                </td>
                <td className="num">{inr(c.total_billed)}</td>
                <td><DecisionBadge d={c.auto_decision} /></td>
                <td className="num">{c.auto_payable !== null ? inr(c.auto_payable) : '—'}</td>
                <td><FlagChips flags={c.fraud_flags} /></td>
                <td>
                  <DecisionBadge d={c.final_decision} />
                  {c.final_by && <div className="muted small">{c.final_by}</div>}
                </td>
                <td><StatusPill status={c.status} stage={c.stage} progress={c.progress} /></td>
                <td className="muted small" title={when(c.created_at)}>{age(c.created_at)}</td>
              </tr>
            ))}
            {!rows.length && (
              <tr><td colSpan={9} className="empty">Nothing here.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
