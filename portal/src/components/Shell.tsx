import { useEffect, useState, type ReactNode } from 'react'
import { NavLink, useNavigate } from 'react-router-dom'

import { getNotices, signOut, type PortalNotice } from '../api'

/** Frame shared by every signed-in page: brand, navigation, sign out. */
export function Shell({ email, children }: { email: string | null; children: ReactNode }) {
  const navigate = useNavigate()
  const [notices, setNotices] = useState<PortalNotice[]>([])

  // Notices from the AMS team sit above every page. If they cannot be
  // loaded the page still works, so a failure here is silent.
  useEffect(() => {
    let cancelled = false
    getNotices()
      .then((n) => {
        if (!cancelled) setNotices(n)
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [])

  async function onSignOut() {
    await signOut()
    navigate('/login', { replace: true })
  }

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          AMS Customer Portal
        </div>
        <nav className="topnav" aria-label="Main">
          <NavLink to="/" end>
            Home
          </NavLink>
          <NavLink to="/documents">Documents</NavLink>
          <NavLink to="/tickets">Tickets</NavLink>
        </nav>
        <div className="who">
          {email && <span className="who-email">{email}</span>}
          <button type="button" className="quiet" onClick={onSignOut}>
            Sign out
          </button>
        </div>
      </header>
      <main className="page">
        {notices.map((n) => (
          <aside key={n.id} className={`notice notice-${n.severity}`} role="status">
            <strong>{n.title}</strong>
            {n.body && <p>{n.body}</p>}
          </aside>
        ))}
        {children}
      </main>
    </div>
  )
}
