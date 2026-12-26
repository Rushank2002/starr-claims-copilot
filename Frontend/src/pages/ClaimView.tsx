import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, inr, when } from '../api'
import { DecisionBadge, FlagChips, StatusPill, flagLabel } from '../components/Badges'
import DocViewer, { type Highlight } from '../components/DocViewer'
import type { AuditRow, ClaimDetail, Decision, Field, Source, User } from '../types'

const FIELD_ROWS: [string, string][] = [
  ['patient_name', 'Patient'], ['age', 'Age'], ['sex', 'Sex'], ['policy_number', 'Policy no. (documents)'],
  ['hospital_name', 'Hospital'], ['admission_date', 'Admission'], ['discharge_date', 'Discharge'],
  ['diagnosis', 'Diagnosis'], ['procedure', 'Procedure'], ['bill_number', 'Bill no.'], ['bill_date', 'Bill date'],
  ['total_billed', 'Total billed'], ['plan', 'Plan (ID card)'], ['sum_insured', 'Sum insured (ID card)'], ['dob', 'DOB (ID card)'],
]
const TABS = ['Summary', 'Adjudication', 'Signals', 'Decision', 'Core', 'Audit', 'Chat'] as const
type Tab = (typeof TABS)[number]

const show = (v: unknown) => (v === null || v === undefined || v === '' ? '—' : typeof v === 'number' ? v.toLocaleString('en-IN') : String(v))

const NETWORK_SOURCE: Record<string, string> = { claim: 'set on the claim', registry: 'from the hospital registry', unknown: 'unknown' }

function NetworkControl({ c, onChange }: { c: ClaimDetail; onChange: () => void }) {
  const p = (c.adjudication?.params ?? {}) as { network?: boolean | null; network_source?: string; hospital?: string | null }
  const [remember, setRemember] = useState(true)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const value = p.network_source ? p.network : c.network
  const set = async (network: boolean) => {
    setBusy(true)
    setErr('')
    try {
      await api(`/api/claims/${c.id}/network`, { method: 'POST', body: JSON.stringify({ network, remember }) })
      onChange()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const label = value === true ? 'Network hospital' : value === false ? 'Non-network hospital' : 'Network status unknown'
  return (
    <div className={value === null || value === undefined ? 'network unknown' : 'network'}>
      <strong>{label}</strong>
      {p.network_source && <span className="muted small"> ({NETWORK_SOURCE[p.network_source] ?? p.network_source}{p.hospital ? `: ${p.hospital}` : ''})</span>}
      {!c.final_decision && (
        <span className="network-set">
          <button className="small" disabled={busy || value === true} onClick={() => set(true)}>Network</button>
          <button className="small" disabled={busy || value === false} onClick={() => set(false)}>Non-network</button>
          {p.hospital && <label className="check inline small"><input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} /> remember for this hospital</label>}
        </span>
      )}
      {err && <span className="error small">{err}</span>}
    </div>
  )
}

export default function ClaimView({ user }: { user: User }) {
  const { id } = useParams()
  const [c, setC] = useState<ClaimDetail | null>(null)
  const [err, setErr] = useState('')
  const [tab, setTab] = useState<Tab>('Summary')
  const [activePage, setActivePage] = useState<string | null>(null)
  const [hl, setHl] = useState<Highlight | null>(null)

  const load = useCallback(() => api<ClaimDetail>(`/api/claims/${id}`).then((d) => { setC(d); setErr('') }).catch((e) => setErr(e.message)), [id])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!c || (c.status === 'ready' && !c.core_submissions.some((s) => s.status === 'pending')) || c.status === 'failed') return
    const t = setInterval(load, 2500)
    return () => clearInterval(t)
  }, [c, load])

  const goto = (pageId: string, box: Highlight['box'], label: string) => {
    setActivePage(pageId)
    setHl({ pageId, box, label })
  }

  if (err) return <div className="error">{err}</div>
  if (!c) return <div className="muted">Loading…</div>
  const adj = c.adjudication

  return (
    <div className="claim">
      <header className="claim-head">
        <div>
          <Link to="/" className="muted small">← Queue</Link>
          <h1>{c.claim_id} <span className="muted thin">· {show(c.patient_name)}</span></h1>
          <div className="muted small">
            Policy {c.policy_number} · {adj?.plan_name ?? 'plan ?'} ·{' '}
            <span className={c.claim_type === 'daycare' ? 'chip type' : 'chip'}>{c.claim_type === 'daycare' ? 'Day-care' : 'Inpatient'}</span>
            {adj?.ruleset && <span className="chip" title="Rule version, chosen by admission date">rules {adj.ruleset}</span>}
            {' '}· received {when(c.created_at)}
          </div>
          <NetworkControl c={c} onChange={load} />
        </div>
        <div className="head-right">
          <StatusPill status={c.status} stage={c.stage} progress={c.progress} />
          {c.auto_decision && (
            <div className="reco">
              <span className="muted small">Copilot</span>
              <DecisionBadge d={c.auto_decision} />
              <strong>{inr(c.auto_payable)}</strong>
              <span className="muted small">of {inr(c.total_billed)}</span>
            </div>
          )}
          {c.final_decision && (
            <div className="reco final">
              <span className="muted small">Final ({c.final_by})</span>
              <DecisionBadge d={c.final_decision} />
              <strong>{inr(c.final_payable)}</strong>
            </div>
          )}
        </div>
      </header>
      {c.status === 'failed' && <div className="error">Pipeline failed: {c.error}</div>}
      {c.fraud_flags.length > 0 && (
        <div className="alert">
          <strong>Sent to officer (query):</strong> <FlagChips flags={c.fraud_flags} />
          <button className="link" onClick={() => setTab('Signals')}>see evidence</button>
        </div>
      )}

      <div className="split">
        <DocViewer claimPk={c.id} pages={c.pages} activePage={activePage} highlight={hl} onSelectPage={(p) => { setActivePage(p); setHl(null) }} />
        <section className="panel">
          <div className="tabs">
            {TABS.map((t) => (
              <button key={t} className={tab === t ? 'tab active' : 'tab'} onClick={() => setTab(t)}>
                {t}{t === 'Signals' && (c.fraud_flags.length + c.quality_notes.length) ? ` (${c.fraud_flags.length + c.quality_notes.length})` : ''}
              </button>
            ))}
          </div>
          <div className="panel-body">
            {tab === 'Summary' && <Summary c={c} goto={goto} />}
            {tab === 'Adjudication' && <AdjudicationTab c={c} goto={goto} />}
            {tab === 'Signals' && <Signals c={c} goto={goto} />}
            {tab === 'Decision' && <DecisionTab c={c} user={user} onDone={load} />}
            {tab === 'Core' && <CoreTab c={c} onChange={load} />}
            {tab === 'Audit' && <AuditTab claimPk={c.id} />}
            {tab === 'Chat' && <ChatTab c={c} goto={goto} />}
          </div>
        </section>
      </div>
    </div>
  )
}

type Goto = (pageId: string, box: Highlight['box'], label: string) => void

function SourceLinks({ f, label, goto }: { f: Field; label: string; goto: Goto }) {
  return (
    <span className="sources">
      {f.sources.map((s: Source, i) => (
        <button key={i} className={`src t-${s.doc_type}`} title={`${s.doc_type} page ${s.seq}: ${show(s.value)}`}
          onClick={() => goto(s.page_id, s.box, `${label}: ${show(s.value)}`)}>
          p{s.seq}{s.box ? '' : '*'}
        </button>
      ))}
    </span>
  )
}

function Summary({ c, goto }: { c: ClaimDetail; goto: Goto }) {
  const f = c.fields
  if (!f) return <p className="muted">Extraction in progress…</p>
  return (
    <div>
      <table className="kv">
        <tbody>
          {FIELD_ROWS.map(([k, label]) => {
            const fld = f[k] as Field | undefined
            if (!fld || (fld.value === null && !fld.sources?.length)) return null
            return (
              <tr key={k} className={fld.conflict ? 'conflict' : ''}>
                <th>{label}</th>
                <td>
                  {k === 'total_billed' ? inr(fld.value as number) : show(fld.value)}
                  {fld.conflict && (
                    <div className="small warn">
                      Documents disagree: {fld.sources.map((s) => `p${s.seq} ${show(s.value)}`).join(' · ')}
                    </div>
                  )}
                  {k === 'total_billed' && fld.items_sum !== undefined && Math.abs((fld.items_sum ?? 0) - Number(fld.value)) > 1 && (
                    <div className="small warn">Line items add up to {inr(fld.items_sum)}</div>
                  )}
                </td>
                <td className="right"><SourceLinks f={fld} label={label} goto={goto} /></td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="muted small">p3 = page the value was read from (click to view). * = page-level link (no word box from OCR).</p>
      {c.policy && (
        <>
          <h3>Policy record (core system)</h3>
          <table className="kv">
            <tbody>
              {Object.entries(c.policy).map(([k, v]) => <tr key={k}><th>{k.replace(/_/g, ' ')}</th><td>{show(v)}</td><td /></tr>)}
            </tbody>
          </table>
        </>
      )}
      <h3>Pipeline</h3>
      <div className="muted small">
        {Object.entries(c.timings ?? {}).map(([k, v]) => `${k.replace('_ms', '')}: ${k.endsWith('_ms') ? (v / 1000).toFixed(1) + 's' : v}`).join(' · ')}
        {' · '}LLM tokens {c.llm_tokens.in.toLocaleString()} in / {c.llm_tokens.out.toLocaleString()} out · cost ₹{c.cost_inr.toFixed(2)}
      </div>
    </div>
  )
}

function AdjudicationTab({ c, goto }: { c: ClaimDetail; goto: Goto }) {
  const a = c.adjudication
  if (!a) return <p className="muted">Not adjudicated yet.</p>
  const room = a.params as Record<string, number | string> | undefined
  return (
    <div>
      <div className="reasons">
        <DecisionBadge d={a.decision} /> {a.reasons.map((r, i) => <div key={i}>{r}</div>)}
      </div>
      {room?.room_limit !== undefined && (
        <p className="small">
          Room: {String(room.room_type)} at {inr(Number(room.room_rate))}/day vs limit {inr(Number(room.room_limit))}/day
          {room.proportion ? ` → proportion ${Number(room.proportion).toFixed(4)} applied to linked charges` : ' (within limit)'}
          {room.age_at_admission !== undefined && room.age_at_admission !== null ? ` · age at admission ${room.age_at_admission}` : ''}
        </p>
      )}
      <table className="table compact">
        <thead><tr><th>Bill line</th><th className="num">Billed</th><th className="num">Payable</th><th>Clause</th><th>Reason</th></tr></thead>
        <tbody>
          {a.lines.map((l) => (
            <tr key={l.id} className={l.deduction > 0 ? 'deducted' : ''}>
              <td>
                <button className="link" onClick={() => goto(l.page_id, l.box, l.description)}>{l.description}</button>
                <div className="muted tiny">{l.category}{l.classified_by !== 'rule' ? ` · by ${l.classified_by}` : ''}</div>
              </td>
              <td className="num">{inr(l.amount)}</td>
              <td className="num">{inr(l.payable)}</td>
              <td><span className="clause">{l.clause}</span></td>
              <td className="small">{l.reason}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3>How the payable was reached</h3>
      <ol className="waterfall">
        {a.steps.map((s, i) => (
          <li key={i}><span>{s.label}{s.clause && <span className="clause">{s.clause}</span>}</span><strong>{inr(s.amount)}</strong></li>
        ))}
      </ol>
      {a.notes && a.notes.length > 0 && <ul className="notes">{a.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
      <h3>Policy clauses cited ({a.plan_name})</h3>
      {a.citations.map((ct) => (
        <blockquote key={ct.clause}><span className="clause">{ct.clause}</span> {ct.text}</blockquote>
      ))}
      {a.condition && (
        <p className="muted small">
          Condition: {a.condition.specific_condition ? `specific (${String(a.condition.specific_condition)})` : 'general'}
          {a.condition.accident ? ' · accident' : ''}{a.condition.excluded ? ' · excluded' : ''} · decided by {String(a.condition.by)}
        </p>
      )}
    </div>
  )
}

function Signals({ c, goto }: { c: ClaimDetail; goto: Goto }) {
  const pageBySeq = (seq: unknown) => c.pages.find((p) => p.seq === Number(seq))
  return (
    <div>
      <h3>Fraud signals</h3>
      {c.fraud_flag_details.length === 0 && <p className="muted">None raised.</p>}
      {c.fraud_flag_details.map((f, i) => {
        const p = pageBySeq(f.evidence.page_seq)
        return (
          <div key={i} className="signal">
            <span className="chip flag">{flagLabel(f.code)}</span> {f.detail}
            {p && <button className="link" onClick={() => goto(p.id, null, flagLabel(f.code))}> view page {p.seq}</button>}
            {typeof f.evidence.other_claim_pk === 'string' && (
              <Link to={`/claims/${f.evidence.other_claim_pk}`}> open {String(f.evidence.other_claim)}</Link>
            )}
          </div>
        )
      })}
      <h3>Quality notes</h3>
      {c.quality_notes.length === 0 ? <p className="muted">None.</p> : <ul className="notes">{c.quality_notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
      {c.adjudication?.blockers && c.adjudication.blockers.length > 0 && (
        <>
          <h3>Blockers</h3>
          <ul className="notes">{c.adjudication.blockers.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </>
      )}
    </div>
  )
}

function DecisionTab({ c, user, onDone }: { c: ClaimDetail; user: User; onDone: () => void }) {
  const [decision, setDecision] = useState<Decision>((c.final_decision ?? c.auto_decision ?? 'query') as Decision)
  const [amount, setAmount] = useState<string>(String(c.final_payable ?? c.auto_payable ?? 0))
  const [reason, setReason] = useState('')
  const [push, setPush] = useState(true)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  if (c.status !== 'ready') return <p className="muted">The copilot is still processing this claim.</p>
  const isOverride = decision !== c.auto_decision || Math.abs(Number(amount) - Number(c.auto_payable ?? 0)) > 0.5

  const send = async (d: Decision, amt: number, why: string) => {
    setBusy(true)
    setMsg('')
    try {
      await api(`/api/claims/${c.id}/decision`, { method: 'POST', body: JSON.stringify({ decision: d, payable_amount: amt, reason: why, push_to_core: push }) })
      setMsg('Decision recorded' + (push ? ' and queued for the core system.' : '.'))
      onDone()
    } catch (e) {
      setMsg((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      {c.final_decision && (
        <div className="card soft">
          Decided <DecisionBadge d={c.final_decision} /> {inr(c.final_payable)} by {c.final_by} on {when(c.decided_at)}
          {c.final_reason && <div className="small">“{c.final_reason}”</div>}
        </div>
      )}
      <div className="card soft">
        <div className="muted small">Copilot recommendation</div>
        <div className="row"><DecisionBadge d={c.auto_decision} /> <strong>{inr(c.auto_payable)}</strong></div>
        <ul className="small">{c.adjudication?.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
        <button className="primary" disabled={busy || !c.auto_decision}
          onClick={() => send(c.auto_decision as Decision, Number(c.auto_payable ?? 0), reason)}>
          Accept recommendation
        </button>
      </div>
      <form className="card form" onSubmit={(e) => { e.preventDefault(); send(decision, Number(amount), reason) }}>
        <div className="muted small">Or decide differently (an override needs a reason; it is logged against {user.username})</div>
        <div className="grid2">
          <label>Decision
            <select value={decision} onChange={(e) => { const d = e.target.value as Decision; setDecision(d); if (d === 'reject') setAmount('0') }}>
              {['approve', 'partial', 'reject', 'query'].map((d) => <option key={d}>{d}</option>)}
            </select>
          </label>
          <label>Payable (₹)<input type="number" min={0} step="1" value={amount} onChange={(e) => setAmount(e.target.value)} /></label>
        </div>
        <label>Reason{isOverride && <span className="warn"> (required for override)</span>}
          <textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Hospital confirmed room was semi-private; rent within limit" />
        </label>
        <label className="check"><input type="checkbox" checked={push} onChange={(e) => setPush(e.target.checked)} /> Push decision to core system</label>
        <button className={isOverride ? 'danger' : 'primary'} disabled={busy}>{isOverride ? 'Record override' : 'Record decision'}</button>
      </form>
      {msg && <div className="info">{msg}</div>}
    </div>
  )
}

function CoreTab({ c, onChange }: { c: ClaimDetail; onChange: () => void }) {
  const [busy, setBusy] = useState(false)
  return (
    <div>
      <p>Core status: <strong>{c.core_status ?? 'not sent'}</strong>{c.core_reference && <> · reference <code>{c.core_reference}</code></>}</p>
      <button disabled={busy} onClick={async () => { setBusy(true); await api(`/api/claims/${c.id}/core/reconcile`, { method: 'POST' }); setTimeout(() => { onChange(); setBusy(false) }, 1500) }}>
        Reconcile with core now
      </button>
      <table className="table compact">
        <thead><tr><th>#</th><th>RequestId (idempotency key)</th><th>Decision</th><th className="num">Amount</th><th>Status</th><th>Core</th><th>Tries</th></tr></thead>
        <tbody>
          {c.core_submissions.map((s) => (
            <tr key={s.id}>
              <td>{s.id}</td><td><code className="tiny">{s.request_id}</code></td><td>{s.decision}</td>
              <td className="num">{inr(s.payable_amount)}</td>
              <td>{s.status}{s.last_error && <div className="tiny warn">{s.last_error}</div>}</td>
              <td>{s.core_status ?? '—'}{s.reference_number && <div className="tiny">{s.reference_number}</div>}{s.reconciled_at && <div className="tiny muted">checked {when(s.reconciled_at)}</div>}</td>
              <td>{s.attempts}</td>
            </tr>
          ))}
          {!c.core_submissions.length && <tr><td colSpan={7} className="empty">No decision pushed yet.</td></tr>}
        </tbody>
      </table>
    </div>
  )
}

function AuditTab({ claimPk }: { claimPk: string }) {
  const [rows, setRows] = useState<AuditRow[]>([])
  useEffect(() => { api<AuditRow[]>(`/api/claims/${claimPk}/audit`).then(setRows) }, [claimPk])
  return <AuditList rows={rows} />
}

export function AuditList({ rows }: { rows: AuditRow[] }) {
  return (
    <ol className="audit">
      {rows.map((r) => (
        <li key={r.id} className={r.actor_type}>
          <div className="row between">
            <span><strong>{r.action.replace(/_/g, ' ')}</strong> · {r.actor}</span>
            <span className="muted tiny">{when(r.at)}</span>
          </div>
          {r.details && (
            <div className="tiny muted">
              {Object.entries(r.details).filter(([, v]) => v !== null && v !== undefined && v !== '' && !(Array.isArray(v) && !v.length))
                .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`).join(' · ')}
            </div>
          )}
        </li>
      ))}
    </ol>
  )
}

function ChatTab({ c, goto }: { c: ClaimDetail; goto: Goto }) {
  const [q, setQ] = useState('')
  const [log, setLog] = useState<{ role: 'user' | 'assistant'; content: string; grounded?: boolean }[]>([])
  const [busy, setBusy] = useState(false)
  const ask = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!q.trim()) return
    const history = log.map(({ role, content }) => ({ role, content }))
    setLog((l) => [...l, { role: 'user', content: q }])
    setQ('')
    setBusy(true)
    try {
      const r = await api<{ answer: string; grounded: boolean }>(`/api/claims/${c.id}/chat`, { method: 'POST', body: JSON.stringify({ question: q, history }) })
      setLog((l) => [...l, { role: 'assistant', content: r.answer, grounded: r.grounded }])
    } catch (err) {
      setLog((l) => [...l, { role: 'assistant', content: `Error: ${(err as Error).message}`, grounded: false }])
    } finally {
      setBusy(false)
    }
  }
  const renderAnswer = (text: string) =>
    text.split(/(\[page \d+\])/g).map((part, i) => {
      const m = part.match(/\[page (\d+)\]/)
      const p = m && c.pages.find((pg) => pg.seq === Number(m[1]))
      return p ? <button key={i} className="src" onClick={() => goto(p.id, null, `page ${p.seq}`)}>{part}</button> : <span key={i}>{part}</span>
    })
  return (
    <div className="chat">
      <p className="muted small">Ask about this claim only. Answers cite pages and clauses; the copilot cannot change the numbers.</p>
      <div className="chat-log">
        {log.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>
            {m.role === 'assistant' ? renderAnswer(m.content) : m.content}
            {m.role === 'assistant' && m.grounded === false && <div className="tiny warn">Not grounded in a cited page or clause: verify.</div>}
          </div>
        ))}
        {busy && <div className="msg assistant muted">Thinking…</div>}
      </div>
      <form className="row" onSubmit={ask}>
        <input className="grow" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Why was nursing reduced? / क्या कमरे का किराया सीमा से अधिक था?" />
        <button className="primary" disabled={busy}>Ask</button>
      </form>
    </div>
  )
}
