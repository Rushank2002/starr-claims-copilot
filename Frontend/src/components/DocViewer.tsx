import { useEffect, useRef } from 'react'
import { apiUrl } from '../api'
import type { Box, PageMeta } from '../types'

export interface Highlight {
  pageId: string
  box: Box
  label: string
}

const TYPE_LABEL: Record<string, string> = {
  bill: 'Bill', discharge: 'Discharge', prescription: 'Rx', id: 'ID card', lab: 'Lab', other: 'Other',
}

export default function DocViewer({
  claimPk, pages, activePage, highlight, onSelectPage,
}: {
  claimPk: string
  pages: PageMeta[]
  activePage: string | null
  highlight: Highlight | null
  onSelectPage: (id: string) => void
}) {
  const page = pages.find((p) => p.id === activePage) ?? pages[0]
  const boxRef = useRef<HTMLDivElement>(null)
  const hl = highlight && page && highlight.pageId === page.id ? highlight : null

  useEffect(() => {
    boxRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [hl?.box, hl?.label])

  if (!page) return <div className="viewer empty">No pages yet.</div>
  return (
    <div className="viewer">
      <div className="thumbs">
        {pages.map((p) => (
          <button key={p.id} className={p.id === page.id ? 'thumb active' : 'thumb'} onClick={() => onSelectPage(p.id)}
            title={p.error ?? undefined}>
            <img src={apiUrl(`/api/claims/${claimPk}/pages/${p.id}/image`)} alt={`page ${p.seq}`} loading="lazy" />
            <span className={`ptype t-${p.doc_type ?? 'other'}`}>{p.seq}. {TYPE_LABEL[p.doc_type ?? ''] ?? '…'}</span>
            {p.duplicate_of && <span className="dup">dup</span>}
            {p.status === 'failed' && <span className="dup bad">!</span>}
          </button>
        ))}
      </div>
      <div className="page-stage">
        <div className="page-meta">
          Page {page.seq} · {TYPE_LABEL[page.doc_type ?? ''] ?? 'unclassified'}
          {page.extraction?.handwritten ? ' · handwritten' : ''}
          {page.extraction?.language && page.extraction.language !== 'en' ? ` · ${String(page.extraction.language)}` : ''}
          {page.duplicate_of && ` · duplicate of page ${pages.find((q) => q.id === page.duplicate_of)?.seq}`}
          {hl && <span className="hl-label"> · showing “{hl.label}”{!hl.box && ' (value is on this page)'}</span>}
        </div>
        <div className={hl && !hl.box ? 'page-img whole' : 'page-img'}>
          <img src={apiUrl(`/api/claims/${claimPk}/pages/${page.id}/image`)} alt={`page ${page.seq}`} />
          {hl?.box && (
            <div ref={boxRef} className="hl-box" style={{
              left: `${hl.box[0] * 100 - 0.6}%`, top: `${hl.box[1] * 100 - 0.4}%`,
              width: `${(hl.box[2] - hl.box[0]) * 100 + 1.2}%`, height: `${(hl.box[3] - hl.box[1]) * 100 + 0.8}%`,
            }} />
          )}
        </div>
      </div>
    </div>
  )
}
