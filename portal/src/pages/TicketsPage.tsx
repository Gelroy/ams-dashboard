import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'

import {
  getMe,
  getTickets,
  openTicket,
  type Me,
  type PortalTicket,
  type TicketPriority,
} from '../api'
import { Shell } from '../components/Shell'
import { when } from '../format'

const PRIORITY_HELP: Record<TicketPriority, string> = {
  low: 'Low: a question or a small request',
  normal: 'Normal: something is not working as it should',
  high: 'High: work is seriously held up',
  urgent: 'Urgent: a production system is down',
}

/** The organization's support tickets, and the form to open a new one. */
export function TicketsPage() {
  const navigate = useNavigate()
  const [me, setMe] = useState<Me | null>(null)
  const [tickets, setTickets] = useState<PortalTicket[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [writing, setWriting] = useState(false)
  const [subject, setSubject] = useState('')
  const [description, setDescription] = useState('')
  const [priority, setPriority] = useState<TicketPriority>('normal')
  const [sending, setSending] = useState(false)
  const [showClosed, setShowClosed] = useState(false)

  useEffect(() => {
    let cancelled = false
    Promise.all([getMe(), getTickets()])
      .then(([m, t]) => {
        if (cancelled) return
        setMe(m)
        setTickets(t)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load your tickets.')
      })
    return () => {
      cancelled = true
    }
  }, [])

  async function submit(event: FormEvent) {
    event.preventDefault()
    setSending(true)
    setError(null)
    try {
      const made = await openTicket({ subject, description, priority })
      navigate(`/tickets/${made.id}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The ticket could not be opened.')
      setSending(false)
    }
  }

  const active = tickets?.filter((t) => t.is_active) ?? []
  const finished = tickets?.filter((t) => !t.is_active) ?? []

  const table = (rows: PortalTicket[]) => (
    <table>
      <thead>
        <tr>
          <th>Ticket</th>
          <th>Subject</th>
          <th>Status</th>
          <th>Last activity</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((t) => (
          <tr key={t.id}>
            <td className="nowrap">
              <Link to={`/tickets/${t.id}`}>{t.key}</Link>
            </td>
            <td>
              <Link to={`/tickets/${t.id}`} className={t.has_update ? 'strong' : undefined}>
                {t.subject}
              </Link>
              {t.has_update && <span className="pill pill-new">New reply</span>}
              <div className="muted small">
                Opened by {t.opened_by_me ? 'you' : t.opened_by}
                {t.priority === 'high' || t.priority === 'urgent'
                  ? ` · ${t.priority === 'urgent' ? 'Urgent' : 'High'} priority`
                  : ''}
              </div>
            </td>
            <td>
              <span className={`pill pill-${t.status}`}>{t.status_label}</span>
            </td>
            <td className="nowrap">{when(t.last_activity_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )

  return (
    <Shell email={me?.email ?? null}>
      {me && <p className="eyebrow">{me.organization.name}</p>}
      <div className="title-row">
        <h1>Support tickets</h1>
        {!writing && (
          <button type="button" className="primary compact" onClick={() => setWriting(true)}>
            New ticket
          </button>
        )}
      </div>
      <p className="muted">
        Requests your organization has raised with the AMS team. Everyone at your organization
        with portal access can see and reply to them.
      </p>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {writing && (
        <section className="card ticket-form">
          <h2>New ticket</h2>
          <form onSubmit={(e) => void submit(e)}>
            <label>
              Subject
              <input
                value={subject}
                maxLength={200}
                required
                autoFocus
                onChange={(e) => setSubject(e.target.value)}
              />
            </label>
            <label>
              What is happening?
              <span className="hint">
                {' '}
                Include the system or server, what you expected, and when it started.
              </span>
              <textarea
                value={description}
                rows={7}
                required
                onChange={(e) => setDescription(e.target.value)}
              />
            </label>
            <label>
              Priority
              <select value={priority} onChange={(e) => setPriority(e.target.value as TicketPriority)}>
                {(Object.keys(PRIORITY_HELP) as TicketPriority[]).map((p) => (
                  <option key={p} value={p}>
                    {PRIORITY_HELP[p]}
                  </option>
                ))}
              </select>
            </label>
            <p className="muted small">You can attach files once the ticket is open.</p>
            <div className="form-row">
              <button type="submit" className="primary" disabled={sending}>
                {sending ? 'Opening…' : 'Open ticket'}
              </button>
              <button type="button" className="quiet" disabled={sending} onClick={() => setWriting(false)}>
                Cancel
              </button>
            </div>
          </form>
        </section>
      )}

      {!tickets && !error && <p className="muted">Loading…</p>}

      {tickets && tickets.length === 0 && !writing && (
        <section className="card empty">
          <p>Your organization has no tickets yet.</p>
          <p className="muted">Use “New ticket” to ask the AMS team for help.</p>
        </section>
      )}

      {active.length > 0 && <section className="card documents">{table(active)}</section>}
      {tickets && tickets.length > 0 && active.length === 0 && (
        <section className="card empty">
          <p>Nothing is open at the moment.</p>
        </section>
      )}

      {finished.length > 0 && (
        <>
          <p className="section-toggle">
            <button type="button" className="quiet" onClick={() => setShowClosed((v) => !v)}>
              {showClosed ? 'Hide' : 'Show'} {finished.length} resolved or closed
            </button>
          </p>
          {showClosed && <section className="card documents">{table(finished)}</section>}
        </>
      )}
    </Shell>
  )
}
