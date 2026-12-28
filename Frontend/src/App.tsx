import { useState } from 'react'
import { Navigate, NavLink, Route, Routes, useNavigate } from 'react-router-dom'
import { setSession } from './api'
import type { User } from './types'
import AuditPage from './pages/AuditPage'
import ClaimView from './pages/ClaimView'
import Login from './pages/Login'
import MetricsPage from './pages/MetricsPage'
import PoliciesPage from './pages/PoliciesPage'
import Queue from './pages/Queue'
import RulesPage from './pages/RulesPage'
import Upload from './pages/Upload'

function loadUser(): User | null {
  try {
    return JSON.parse(localStorage.getItem('starr_user') || 'null')
  } catch {
    return null
  }
}

export default function App() {
  const [user, setUser] = useState<User | null>(loadUser)
  const nav = useNavigate()

  if (!user) {
    return (
      <Routes>
        <Route path="*" element={<Login onLogin={(u) => { setUser(u); nav('/') }} />} />
      </Routes>
    )
  }

  const logout = () => {
    setSession(null)
    setUser(null)
    nav('/login')
  }

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">S</span>
          <div>
            <div className="brand-name">Starr Claims</div>
            <div className="brand-sub">Copilot workbench</div>
          </div>
        </div>
        <nav>
          <NavLink to="/" end>Queue</NavLink>
          <NavLink to="/upload">New claim</NavLink>
          <NavLink to="/metrics">Metrics &amp; evals</NavLink>
          <NavLink to="/audit">Audit trail</NavLink>
          <NavLink to="/rules">Rule versions</NavLink>
          <NavLink to="/policies">Policy wordings</NavLink>
        </nav>
        <div className="sidebar-foot">
          <div className="who">{user.full_name}</div>
          <div className="muted small">{user.username} · {user.role}</div>
          <button className="link" onClick={logout}>Sign out</button>
        </div>
      </aside>
      <main className="main">
        <Routes>
          <Route path="/" element={<Queue />} />
          <Route path="/claims/:id" element={<ClaimView user={user} />} />
          <Route path="/upload" element={<Upload />} />
          <Route path="/metrics" element={<MetricsPage />} />
          <Route path="/audit" element={<AuditPage />} />
          <Route path="/policies" element={<PoliciesPage />} />
          <Route path="/rules" element={<RulesPage />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </div>
  )
}
