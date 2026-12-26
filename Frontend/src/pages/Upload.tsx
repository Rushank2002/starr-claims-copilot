import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, apiUrl, getToken } from '../api'
import { StatusPill } from '../components/Badges'
import type { ClaimSummary } from '../types'

function uploadWithProgress(form: FormData, onProgress: (pct: number) => void): Promise<ClaimSummary> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', apiUrl('/api/claims'))
    xhr.setRequestHeader('Authorization', `Bearer ${getToken()}`)
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((100 * e.loaded) / e.total))
    xhr.onload = () => {
      let body: { detail?: string } & ClaimSummary
      try { body = JSON.parse(xhr.responseText) } catch { body = {} as never }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body)
      else reject(new Error(body.detail || xhr.statusText))
    }
    xhr.onerror = () => reject(new Error('Network error'))
    xhr.send(form)
  })
}

export default function Upload() {
  const [claimId, setClaimId] = useState('')
  const [policy, setPolicy] = useState('')
  const [network, setNetwork] = useState<'' | 'true' | 'false'>('')
  const [files, setFiles] = useState<File[]>([])
  const [pct, setPct] = useState(0)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [created, setCreated] = useState<ClaimSummary | null>(null)
  const [over, setOver] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!created || created.status === 'ready' || created.status === 'failed') return
    const t = setInterval(() => api<ClaimSummary>(`/api/claims/${created.id}`).then(setCreated).catch(() => {}), 2000)
    return () => clearInterval(t)
  }, [created])

  const add = (list: FileList | null) => list && setFiles((f) => [...f, ...Array.from(list)])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!files.length) return setErr('Attach the claim documents')
    const fd = new FormData()
    fd.append('claim_id', claimId)
    fd.append('policy_number', policy)
    if (network) fd.append('network', network)  // omitted = from the hospital registry, else asked on the claim
    files.forEach((f) => fd.append('files', f))
    setBusy(true)
    setErr('')
    try {
      setCreated(await uploadWithProgress(fd, setPct))
      setFiles([])
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="narrow">
      <header className="page-head"><h1>New claim</h1></header>
      <form className="card form" onSubmit={submit}>
        <div className="grid2">
          <label>Claim number<input required value={claimId} onChange={(e) => setClaimId(e.target.value)} placeholder="CLM061" /></label>
          <label>Policy number<input required value={policy} onChange={(e) => setPolicy(e.target.value)} placeholder="STH2400074" /></label>
          <label>Hospital network
            <select value={network} onChange={(e) => setNetwork(e.target.value as '' | 'true' | 'false')}>
              <option value="">From the hospital registry (ask if unknown)</option>
              <option value="true">Network hospital</option>
              <option value="false">Non-network hospital (15% co-pay from 1 Jan 2027)</option>
            </select>
          </label>
          <p className="muted small span2">Claim type (inpatient or day-care) is decided by the rules from the documents.</p>
        </div>
        <div
          className={over ? 'drop over' : 'drop'}
          onClick={() => input.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true) }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); add(e.dataTransfer.files) }}
        >
          <input ref={input} type="file" multiple accept=".pdf,image/*" hidden onChange={(e) => add(e.target.files)} />
          <strong>Drop bills, discharge summary, prescriptions, reports, ID</strong>
          <span className="muted small">PDF scans or phone photos, any order. Pages are classified automatically.</span>
        </div>
        {files.length > 0 && (
          <ul className="filelist">
            {files.map((f, i) => (
              <li key={i}>
                {f.name} <span className="muted small">{(f.size / 1024).toFixed(0)} KB</span>
                <button type="button" className="link" onClick={() => setFiles(files.filter((_, j) => j !== i))}>remove</button>
              </li>
            ))}
          </ul>
        )}
        {busy && <div className="bar big"><span style={{ width: `${pct}%` }} /></div>}
        {err && <div className="error">{err}</div>}
        <button className="primary" disabled={busy}>{busy ? `Uploading ${pct}%` : 'Submit claim'}</button>
      </form>

      {created && (
        <div className="card">
          <div className="row between">
            <div>Claim <strong>{created.claim_id}</strong> received.</div>
            <StatusPill status={created.status} stage={created.stage} progress={created.progress} />
          </div>
          {created.status === 'failed' && <div className="error">{created.error}</div>}
          <p><Link to={`/claims/${created.id}`}>Open claim →</Link></p>
        </div>
      )}
    </div>
  )
}
