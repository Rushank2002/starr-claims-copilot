import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, when } from '../api'
import type { AuditRow } from '../types'

export default function AuditPage() {
  const [rows, setRows] = useState<AuditRow[]>([])
  const [who, setWho] = useState<'all' | 'human' | 'system'>('all')
  useEffect(() => { api<AuditRow[]>('/api/audit?limit=500').then(setRows) }, [])
  const shown = rows.filter((r) => who === 'all' || r.actor_type === who)
  return (
    <div>
      <header className="page-head">
        <div>
          <h1>Audit trail</h1>
          <p className="muted">Every automated and human decision, append-only.</p>
        </div>
      </header>
      <div className="tabs">
        {(['all', 'human', 'system'] as const).map((w) => (
          <button key={w} className={who === w ? 'tab active' : 'tab'} onClick={() => setWho(w)}>{w}</button>
        ))}
      </div>
      <div className="card flush">
        <table className="table compact">
          <thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Claim</th><th>Details</th></tr></thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id}>
                <td className="small nowrap">{when(r.at)}</td>
                <td className={r.actor_type === 'human' ? 'strong' : 'muted'}>{r.actor}</td>
                <td>{r.action.replace(/_/g, ' ')}</td>
                <td>{r.claim_pk ? <Link to={`/claims/${r.claim_pk}`}>open</Link> : ''}</td>
                <td className="tiny">{r.details ? Object.entries(r.details).filter(([, v]) => v !== null && v !== '' && !(Array.isArray(v) && !v.length)).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`).join(' · ') : ''}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
