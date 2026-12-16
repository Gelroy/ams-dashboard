import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'

import { apiErrorDetail, listOrganizations } from '../api'
import {
  createTicket,
  getTicketSummary,
  listTickets,
  PRIORITIES,
  STATUS_LABEL,
  titleCase,
  when,
  type Ticket,
  type TicketPriority,
  type TicketSummary,
} from '../supportApi'
import type { Organization } from '../types'

const VIEWS: { key: string; label: string }[] = [
  { key: 'active', label: 'Active' },
  { key: 'open', label: 'Waiting for support' },
  { key: 'pending', label: 'Waiting for customer' },
  { key: 'resolved', label: 'Resolved' },
  { key: 'closed', label: 'Closed' },
  { key: 'all', label: 'All' },
]

/** The support queue: every customer's tickets, newest activity first. */
export function TicketsPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const view = params.get('status') ?? 'active'
  const organization = params.get('organization') ?? ''
  const [search, setSearch] = useState(params.get('q') ?? '')
  const q = params.get('q') ?? ''
  const [tickets, setTickets] = useState<Ticket[] | null>(null)
  const [summary, setSummary] = useState<TicketSummary | null>(null)
  const [orgs, setOrgs] = useState<Organization[]>([])
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [draft, setDraft] = useState({
    organization: '',
    subject: '',
    description: '',
    priority: 'normal' as TicketPriority,
  })
  const [busy, setBusy] = useState(false)

  const set = (patch: Record<string, string>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) {
      if (v) next.set(k, v)
      else next.delete(k)
    }
    setParams(next)
  }

  useEffect(() => {
    let cancelled = false
    Promise.all([listTickets({ status: view, organization, q }), getTicketSummary()])
      .then(([list, counts]) => {
        if (cancelled) return
        setTickets(list.results)
        setSummary(counts)
        setError(null)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(apiErrorDetail(e))
      })
    return () => {
      cancelled = true
    }
  }, [view, organization, q])

  useEffect(() => {
    listOrganizations({ limit: 200, has_ams_level: true })
      .then((r) => setOrgs(r.results))
      .catch(() => setOrgs([]))
  }, [])

  const create = async () => {
    setBusy(true)
    setError(null)
    try {
      const made = await createTicket(draft)
      navigate(`/tickets/${made.id}`)
    } catch (e) {
      setError(apiErrorDetail(e))
    } finally {
      setBusy(false)
    }
  }

  const count = (key: string) =>
    !summary
      ? null
      : key === 'active'
        ? summary.by_status.open + summary.by_status.pending
        : key === 'all'
          ? Object.values(summary.by_status).reduce((a, b) => a + b, 0)
          : summary.by_status[key as keyof TicketSummary['by_status']]

  return (
    <div>
      <div className="panel-header-row">
        <span className="panel-title">Tickets</span>
        <span className="panel-hint">
          Requests customers raise in the portal.
          {summary &&
            ` ${summary.unread} with a new customer reply · ${summary.urgent} urgent · ${summary.unassigned} unassigned.`}
        </span>
      </div>

      <div className="tabs">
        {VIEWS.map((v) => (
          <button
            key={v.key}
            className={v.key === view ? 'tab tab-active' : 'tab'}
            onClick={() => set({ status: v.key === 'active' ? '' : v.key })}
          >
            {v.label}
            {count(v.key) !== null && <span className="meta"> {count(v.key)}</span>}
          </button>
        ))}
      </div>

      <div className="filter-bar">
        <select
          className="input"
          aria-label="Customer"
          value={organization}
          onChange={(e) => set({ organization: e.target.value })}
        >
          <option value="">All customers</option>
          {orgs.map((o) => (
            <option key={o.id} value={o.id}>
              {o.display_name}
            </option>
          ))}
        </select>
        <input
          className="input"
          aria-label="Search tickets"
          placeholder="Search subject, customer or SUP-number"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && set({ q: search.trim() })}
        />
        <button className="btn" onClick={() => set({ q: search.trim() })}>
          Search
        </button>
        <button className="btn btn-primary" onClick={() => setCreating((v) => !v)}>
          {creating ? 'Cancel' : 'New ticket'}
        </button>
      </div>

      {error && <div className="error-banner">{error}</div>}

      {creating && (
        <div className="detail-section">
          <h3 className="section-title">Open a ticket on a customer's behalf</h3>
          <div className="form-grid">
            <div className="field">
              <div className="field-label">Customer</div>
              <select
                className="input"
                value={draft.organization}
                onChange={(e) => setDraft({ ...draft, organization: e.target.value })}
              >
                <option value="">Choose…</option>
                {orgs.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.display_name}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <div className="field-label">Priority</div>
              <select
                className="input"
                value={draft.priority}
                onChange={(e) => setDraft({ ...draft, priority: e.target.value as TicketPriority })}
              >
                {PRIORITIES.map((p) => (
                  <option key={p} value={p}>
                    {titleCase(p)}
                  </option>
                ))}
              </select>
            </div>
            <div className="field field-wide">
              <div className="field-label">Subject</div>
              <input
                className="input"
                maxLength={200}
                value={draft.subject}
                onChange={(e) => setDraft({ ...draft, subject: e.target.value })}
              />
            </div>
            <div className="field field-wide">
              <div className="field-label">Description (the customer sees this)</div>
              <textarea
                className="input textarea"
                rows={5}
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              />
            </div>
          </div>
          <div className="form-actions">
            <button
              className="btn btn-primary"
              disabled={
                busy || !draft.organization || !draft.subject.trim() || !draft.description.trim()
              }
              onClick={() => void create()}
            >
              {busy ? 'Opening…' : 'Open ticket'}
            </button>
          </div>
        </div>
      )}

      <div className="table-wrap scroll-x">
        <table className="data-table ticket-table">
          <thead>
            <tr>
              <th style={{ width: 90 }}>Ticket</th>
              <th>Subject and customer</th>
              <th style={{ width: 80 }}>Priority</th>
              <th style={{ width: 165 }}>Status</th>
              <th style={{ width: 150 }}>Assignee</th>
              <th style={{ width: 150 }}>Last activity</th>
            </tr>
          </thead>
          <tbody>
            {!tickets && !error && (
              <tr>
                <td colSpan={6} className="state-cell">
                  Loading…
                </td>
              </tr>
            )}
            {tickets?.length === 0 && (
              <tr>
                <td colSpan={6} className="state-cell">
                  No tickets here.
                </td>
              </tr>
            )}
            {tickets?.map((t) => (
              <tr key={t.id} className={t.unread ? 'ticket-unread' : undefined}>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <Link className="row-link" to={`/tickets/${t.id}`}>
                    {t.key}
                  </Link>
                </td>
                <td>
                  {t.unread && <span className="unread-dot" title="New customer activity" />}
                  <Link className="row-link" to={`/tickets/${t.id}`}>
                    {t.subject}
                  </Link>
                  <div className="meta">
                    <Link className="row-link" to={`/customers/${t.organization}`}>
                      {t.organization_name}
                    </Link>
                  </div>
                </td>
                <td>
                  <span className={`badge badge-priority-${t.priority}`}>{titleCase(t.priority)}</span>
                </td>
                <td>
                  <span className={`badge badge-ticket-${t.status}`}>{STATUS_LABEL[t.status]}</span>
                </td>
                <td>{t.assignee_email || <span className="meta">Unassigned</span>}</td>
                <td>{when(t.last_activity_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
