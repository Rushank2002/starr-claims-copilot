import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, inr, when } from '../api'

interface PlanNumbers {
  room_limit: { basis: string; normal: number; icu: number }
  cataract_sublimit: number
  copay: { pct: number; min_age: number } | null
}

interface Rules {
  daycare: boolean
  non_network_copay_pct: number
  copay_cap_pct: number | null
  initial_waiting_days: number
  specific_waiting_months: number
  plans: Record<string, PlanNumbers>
}

interface Version {
  id: string
  label: string
  status: 'draft' | 'active' | 'retired'
  builtin: boolean
  effective_from: string | null
  rules: Rules
  based_on: string | null
  changes: string[]
  note: string | null
  created_by: string
  created_at: string
  published_by: string | null
  published_at: string | null
  retired_by: string | null
  retired_at: string | null
}

interface Listing {
  can_edit: boolean
  plans: Record<string, { name: string; room_basis: string }>
  versions: Version[]
}

interface Change {
  id: string
  claim_id: string
  patient_name: string | null
  plan: string
  admission_date: string | null
  from_ruleset: string | null
  to_ruleset: string
  old_decision: string | null
  new_decision: string
  old_payable: number | null
  new_payable: number
}

interface Impact {
  changes: Change[]
  moved: number
  version_only: number
  unchanged: number
  skipped: number
}

const STATUS_CLASS: Record<string, string> = { draft: 'd-partial', active: 'd-approve', retired: 'd-query' }

const today = () => new Date().toISOString().slice(0, 10)

export default function RulesPage() {
  const [data, setData] = useState<Listing | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [newDate, setNewDate] = useState(today())
  const [newNote, setNewNote] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [preview, setPreview] = useState<{ id: string; mode: 'publish' | 'retire'; impact: Impact } | null>(null)
  const [done, setDone] = useState('')

  const load = () => api<Listing>('/api/rules').then(setData).catch((e) => setErr((e as Error).message))
  useEffect(() => { load() }, [])

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setErr('')
    try {
      await fn()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const create = () => run(async () => {
    const v = await api<Version>('/api/rules/drafts', { method: 'POST', body: JSON.stringify({ effective_from: newDate, note: newNote || null }) })
    setNewNote('')
    setDone('')
    await load()
    setEditing(v.id)
  })

  const showPreview = (v: Version, mode: 'publish' | 'retire') => run(async () => {
    const impact = await api<Impact>(`/api/rules/${v.id}/preview`)
    setPreview({ id: v.id, mode, impact })
  })

  const commit = (v: Version, mode: 'publish' | 'retire') => run(async () => {
    const n = preview?.id === v.id ? preview.impact.changes.length : null
    const what = mode === 'publish'
      ? `Publish ${v.id}? It applies to admissions from ${v.effective_from}.`
      : `Retire ${v.id}? Its claims go back to the version before it.`
    if (!window.confirm(`${what}${n !== null ? ` ${n} open claim(s) will be re-applied.` : ''} Decided claims do not change.`)) return
    const r = await api<{ impact: Impact }>(`/api/rules/${v.id}/${mode}`, { method: 'POST' })
    setPreview(null)
    setEditing(null)
    setDone(`${v.id} ${mode === 'publish' ? 'published' : 'retired'}: ${r.impact.changes.length} open claim(s) re-applied, ` +
      `${r.impact.moved} with a new decision or amount.`)
    await load()
  })

  const remove = (v: Version) => run(async () => {
    if (!window.confirm(`Delete draft ${v.id}?`)) return
    await api(`/api/rules/${v.id}`, { method: 'DELETE' })
    if (editing === v.id) setEditing(null)
    await load()
  })

  if (!data) return <div>{err ? <div className="error">{err}</div> : 'Loading…'}</div>

  return (
    <div>
      <header className="page-head">
        <div>
          <h1>Rule versions</h1>
          <p className="muted small">
            The engine picks the version by the claim's <strong>admission date</strong>: the latest version starting on or before it.
            Publishing re-applies the rules to open claims at once (no re-reading of documents); claims with a final decision never change.
            {' '}Wording and clauses: <Link to="/policies">Policy wordings</Link>.
          </p>
        </div>
      </header>

      {err && <div className="error">{err}</div>}
      {done && <div className="card soft small">{done}</div>}

      {data.can_edit ? (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>New version</h3>
          <div className="row" style={{ alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <label>For admissions from
              <input type="date" value={newDate} onChange={(e) => setNewDate(e.target.value)} />
            </label>
            <label style={{ flex: 1, minWidth: 240 }}>Reason (shown on every claim it applies to)
              <input value={newNote} maxLength={500} placeholder="e.g. Board approval 2027/04, revised Senior co-pay" onChange={(e) => setNewNote(e.target.value)} />
            </label>
            <button className="primary" disabled={busy || !newDate} onClick={create}>Create draft</button>
          </div>
          <p className="muted tiny">The draft starts as a copy of the version in force on that date. Edit it, preview its effect, then publish.</p>
        </div>
      ) : (
        <div className="card soft small">Read only: only the claims supervisor can create or publish rule versions.</div>
      )}

      {data.versions.map((v) => (
        <div key={v.id} className="card">
          <div className="row between">
            <div className="row">
              <strong>{v.id}</strong>
              <span className={`badge ${STATUS_CLASS[v.status]}`}>{v.status}</span>
              {v.builtin && <span className="chip">contracted</span>}
              <span className="muted small">{v.label}</span>
            </div>
            {data.can_edit && (
              <div className="row">
                {v.status === 'draft' && <>
                  <button disabled={busy} onClick={() => setEditing(editing === v.id ? null : v.id)}>{editing === v.id ? 'Close editor' : 'Edit'}</button>
                  <button disabled={busy || !v.changes.length} onClick={() => showPreview(v, 'publish')}>Preview impact</button>
                  <button className="primary" disabled={busy || !v.changes.length} onClick={() => commit(v, 'publish')}>Publish</button>
                  <button className="link" disabled={busy} onClick={() => remove(v)}>Delete</button>
                </>}
                {v.status === 'active' && !v.builtin && <>
                  <button disabled={busy} onClick={() => showPreview(v, 'retire')}>Preview retire</button>
                  <button className="danger" disabled={busy} onClick={() => commit(v, 'retire')}>Retire</button>
                </>}
              </div>
            )}
          </div>
          <div className="small muted" style={{ marginTop: 6 }}>
            Admissions from <strong>{v.effective_from ?? 'the start of cover'}</strong>
            {v.based_on && <> · based on {v.based_on}</>}
            {v.published_by && <> · published by {v.published_by}, {when(v.published_at)}</>}
            {v.retired_by && <> · retired by {v.retired_by}, {when(v.retired_at)}</>}
            {v.status === 'draft' && <> · draft by {v.created_by}</>}
          </div>
          {v.note && <p className="small">Reason: {v.note}</p>}
          {v.changes.length > 0
            ? <ul className="small">{v.changes.map((c) => <li key={c}>{c}</li>)}</ul>
            : !v.builtin && <p className="small muted">No numbers changed yet.</p>}
          {editing === v.id && v.status === 'draft' && <Editor v={v} plans={data.plans} busy={busy} run={run} reload={load} clearPreview={() => setPreview(null)} />}
          {preview?.id === v.id && <ImpactTable impact={preview.impact} mode={preview.mode} />}
          {(v.builtin || editing !== v.id) && <Numbers rules={v.rules} plans={data.plans} />}
        </div>
      ))}
    </div>
  )
}

function Numbers({ rules, plans }: { rules: Rules; plans: Listing['plans'] }) {
  return (
    <details className="small">
      <summary className="muted">All numbers in this version</summary>
      <table className="table compact" style={{ marginTop: 6 }}>
        <thead><tr><th>Plan</th><th>Room limit / day (4.1)</th><th>ICU / day</th><th>Cataract / eye (4.3)</th><th>Age co-pay (6.1)</th></tr></thead>
        <tbody>
          {Object.entries(rules.plans).map(([code, p]) => {
            const pct = p.room_limit.basis === 'pct_of_si'
            return (
              <tr key={code}>
                <td>{plans[code]?.name ?? code}</td>
                <td>{pct ? `${p.room_limit.normal}% of SI` : inr(p.room_limit.normal)}</td>
                <td>{pct ? `${p.room_limit.icu}% of SI` : inr(p.room_limit.icu)}</td>
                <td>{inr(p.cataract_sublimit)}</td>
                <td>{p.copay ? `${p.copay.pct}%${p.copay.min_age ? ` from age ${p.copay.min_age}` : ''}` : 'none'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="muted">
        Non-network co-pay {rules.non_network_copay_pct}% · total co-pay cap {rules.copay_cap_pct === null ? 'none' : `${rules.copay_cap_pct}%`}
        {' '}· day-care rules {rules.daycare ? 'on' : 'off'} · waiting periods {rules.initial_waiting_days} days / {rules.specific_waiting_months} months
      </p>
    </details>
  )
}

function Editor({ v, plans, busy, run, reload, clearPreview }: {
  v: Version
  plans: Listing['plans']
  busy: boolean
  run: (fn: () => Promise<unknown>) => Promise<void>
  reload: () => Promise<unknown>
  clearPreview: () => void
}) {
  const [r, setR] = useState<Rules>(() => JSON.parse(JSON.stringify(v.rules)))
  const [date, setDate] = useState(v.effective_from ?? '')
  const [note, setNote] = useState(v.note ?? '')

  const num = (s: string) => (s.trim() === '' ? NaN : Number(s))
  const setPlan = (code: string, fn: (p: PlanNumbers) => void) => setR((old) => {
    const next = JSON.parse(JSON.stringify(old)) as Rules
    fn(next.plans[code])
    return next
  })

  const save = () => run(async () => {
    const plansOut: Record<string, unknown> = {}
    for (const [code, p] of Object.entries(r.plans)) {
      plansOut[code] = { room_limit: { normal: p.room_limit.normal, icu: p.room_limit.icu }, cataract_sublimit: p.cataract_sublimit,
        copay: { pct: p.copay?.pct ?? 0, min_age: p.copay?.min_age ?? 0 } }
    }
    await api(`/api/rules/${v.id}`, { method: 'PUT', body: JSON.stringify({
      effective_from: date || null, note,
      rules: { daycare: r.daycare, non_network_copay_pct: r.non_network_copay_pct, copay_cap_pct: r.copay_cap_pct,
        initial_waiting_days: r.initial_waiting_days, specific_waiting_months: r.specific_waiting_months, plans: plansOut },
    }) })
    clearPreview()
    await reload()
  })

  return (
    <div className="card soft" style={{ marginTop: 10 }}>
      <div className="row" style={{ flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <label>Admissions from<input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></label>
        <label style={{ flex: 1, minWidth: 240 }}>Reason<input value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} /></label>
      </div>
      <table className="table compact" style={{ marginTop: 10 }}>
        <thead><tr><th>Plan</th><th>Room limit / day</th><th>ICU / day</th><th>Cataract / eye (₹)</th><th>Age co-pay %</th><th>From age</th></tr></thead>
        <tbody>
          {Object.entries(r.plans).map(([code, p]) => {
            const pct = p.room_limit.basis === 'pct_of_si'
            const unit = pct ? '% of SI' : '₹'
            return (
              <tr key={code}>
                <td>{plans[code]?.name ?? code}</td>
                <td><input type="number" step="any" value={p.room_limit.normal} title={unit} onChange={(e) => setPlan(code, (x) => { x.room_limit.normal = num(e.target.value) })} /> <span className="tiny muted">{unit}</span></td>
                <td><input type="number" step="any" value={p.room_limit.icu} title={unit} onChange={(e) => setPlan(code, (x) => { x.room_limit.icu = num(e.target.value) })} /> <span className="tiny muted">{unit}</span></td>
                <td><input type="number" value={p.cataract_sublimit} onChange={(e) => setPlan(code, (x) => { x.cataract_sublimit = num(e.target.value) })} /></td>
                <td><input type="number" step="any" value={p.copay?.pct ?? 0} onChange={(e) => setPlan(code, (x) => { x.copay = { pct: num(e.target.value), min_age: x.copay?.min_age ?? 0 } })} /></td>
                <td><input type="number" value={p.copay?.min_age ?? 0} title="0 = every age" onChange={(e) => setPlan(code, (x) => { x.copay = { pct: x.copay?.pct ?? 0, min_age: num(e.target.value) } })} /></td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <div className="row" style={{ flexWrap: 'wrap', marginTop: 10, alignItems: 'flex-end' }}>
        <label>Non-network co-pay %<input type="number" step="any" value={r.non_network_copay_pct} onChange={(e) => setR({ ...r, non_network_copay_pct: num(e.target.value) })} /></label>
        <label>Total co-pay cap % (blank = none)<input type="number" step="any" value={r.copay_cap_pct ?? ''} onChange={(e) => setR({ ...r, copay_cap_pct: e.target.value === '' ? null : num(e.target.value) })} /></label>
        <label>Initial waiting (days)<input type="number" value={r.initial_waiting_days} onChange={(e) => setR({ ...r, initial_waiting_days: num(e.target.value) })} /></label>
        <label>Listed conditions waiting (months)<input type="number" value={r.specific_waiting_months} onChange={(e) => setR({ ...r, specific_waiting_months: num(e.target.value) })} /></label>
        <label className="check"><input type="checkbox" checked={r.daycare} onChange={(e) => setR({ ...r, daycare: e.target.checked })} /> Day-care rules (E1)</label>
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        <button className="primary" disabled={busy} onClick={save}>Save draft</button>
        <span className="muted tiny">Saving lists what changed against {v.based_on}; then preview and publish.</span>
      </div>
    </div>
  )
}

function ImpactTable({ impact, mode }: { impact: Impact; mode: 'publish' | 'retire' }) {
  return (
    <div style={{ marginTop: 10 }}>
      <h3>{mode === 'publish' ? 'If published now' : 'If retired now'}</h3>
      <p className="small">
        <strong>{impact.moved}</strong> open claim(s) get a new decision or amount
        {impact.version_only > 0 && <>, {impact.version_only} change rule version only</>}
        ; {impact.unchanged} keep their version. Claims with a final decision are never changed.
      </p>
      {impact.changes.length > 0 && (
        <table className="table compact">
          <thead><tr><th>Claim</th><th>Patient</th><th>Admitted</th><th>Version</th><th>Decision</th><th>Payable</th></tr></thead>
          <tbody>
            {impact.changes.map((c) => {
              const moved = c.old_payable !== c.new_payable || c.old_decision !== c.new_decision
              return (
                <tr key={c.id} className={moved ? 'deducted' : ''}>
                  <td><Link to={`/claims/${c.id}`}>{c.claim_id}</Link></td>
                  <td>{c.patient_name ?? '—'}</td>
                  <td>{c.admission_date ?? '—'}</td>
                  <td className="small">{c.from_ruleset ?? '—'} → {c.to_ruleset}</td>
                  <td>{c.old_decision} → <strong>{c.new_decision}</strong></td>
                  <td>{inr(c.old_payable)} → <strong>{inr(c.new_payable)}</strong></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}
