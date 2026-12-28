import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'

interface Plan {
  code: string
  name: string
  room_limit: { basis: string; normal: number; icu: number }
  cataract_sublimit: number
  copay: { pct: number; min_age: number } | null
  clauses: Record<string, string>
  endorsements?: Record<string, string>
}

export default function PoliciesPage() {
  const [plans, setPlans] = useState<Plan[]>([])
  const [sel, setSel] = useState(0)
  useEffect(() => { api<Plan[]>('/api/policies').then(setPlans) }, [])
  const p = plans[sel]
  return (
    <div>
      <header className="page-head"><h1>Policy wordings</h1></header>
      <div className="tabs">
        {plans.map((pl, i) => <button key={pl.code} className={i === sel ? 'tab active' : 'tab'} onClick={() => setSel(i)}>{pl.name}</button>)}
      </div>
      {p && (
        <div className="grid2">
          <div className="card">
            <h3>Contracted rules (built-in versions)</h3>
            <p className="muted tiny">Changes published by the supervisor, and which claims they apply to, are on <Link to="/rules">Rule versions</Link>.</p>
            <table className="kv"><tbody>
              <tr><th>Room rent limit (4.1)</th><td>{p.room_limit.basis === 'pct_of_si' ? `${p.room_limit.normal}% of SI / day (ICU ${p.room_limit.icu}%)` : `₹${p.room_limit.normal.toLocaleString('en-IN')} / day (ICU ₹${p.room_limit.icu.toLocaleString('en-IN')})`}</td></tr>
              <tr><th>Proportionate deduction (4.2)</th><td>nursing, doctor, surgeon, anaesthetist, OT follow the room proportion</td></tr>
              <tr><th>Cataract sub-limit (4.3)</th><td>₹{p.cataract_sublimit.toLocaleString('en-IN')} per eye</td></tr>
              <tr><th>Co-pay (6.1)</th><td>{p.copay ? `${p.copay.pct}%${p.copay.min_age ? ` from age ${p.copay.min_age}` : ' on every claim'}` : 'none'}</td></tr>
              <tr><th>Waiting periods (3.1, 3.2)</th><td>30 days (not accidents); 24 months for listed conditions</td></tr>
              <tr><th>Day-care (E1, from 1 Jan 2027)</th><td>no room-rent cap or proportion; other rules apply</td></tr>
              <tr><th>Non-network co-pay (E2, from 1 Jan 2027)</th><td>15% on top of any age co-pay, total capped at 30%</td></tr>
            </tbody></table>
            {p.endorsements && (
              <>
                <h3>Endorsements (change request M7, admissions from 1 Jan 2027)</h3>
                {Object.entries(p.endorsements).map(([k, v]) => <p key={k} className="small"><span className="clause">{k}</span> {v}</p>)}
              </>
            )}
          </div>
          <div className="card">
            <h3>Wording</h3>
            {Object.entries(p.clauses).map(([k, v]) => <p key={k} className="small"><span className="clause">{k}</span> {v}</p>)}
          </div>
        </div>
      )}
    </div>
  )
}
