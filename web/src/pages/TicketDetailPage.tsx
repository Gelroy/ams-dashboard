import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'

import { apiErrorDetail } from '../api'
import {
  addTicketComment,
  deleteTicket,
  downloadTicketFile,
  fileSize,
  getTicket,
  NOTIFY_REASON,
  PRIORITIES,
  STATUS_LABEL,
  titleCase,
  updateTicket,
  uploadTicketFile,
  when,
  type TicketAttachment,
  type TicketDetail,
  type TicketPriority,
  type TicketStatus,
} from '../supportApi'

const STATUSES: TicketStatus[] = ['open', 'pending', 'resolved', 'closed']

/** One ticket: the thread, a reply box, and the controls staff use to
 *  move it along. Internal notes are tinted and never reach the customer. */
export function TicketDetailPage() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const [ticket, setTicket] = useState<TicketDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [reply, setReply] = useState('')
  const [internal, setInternal] = useState(false)
  const [after, setAfter] = useState<'' | TicketStatus>('')
  const [assignee, setAssignee] = useState('')
  const file = useRef<HTMLInputElement>(null)

  const adopt = (t: TicketDetail) => {
    setTicket(t)
    setAssignee(t.assignee_email)
  }

  useEffect(() => {
    let cancelled = false
    getTicket(id)
      .then((t) => {
        if (!cancelled) adopt(t)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(apiErrorDetail(e))
      })
    return () => {
      cancelled = true
    }
  }, [id])

  const run = async (tag: string, work: () => Promise<void>) => {
    setBusy(tag)
    setError(null)
    try {
      await work()
    } catch (e) {
      setError(apiErrorDetail(e))
    } finally {
      setBusy(null)
    }
  }

  if (!ticket) {
    return error ? <div className="error-banner">{error}</div> : <div className="state-cell">Loading…</div>
  }

  const send = () =>
    run('send', async () => {
      adopt(
        await addTicketComment(ticket.id, {
          body: reply,
          internal,
          ...(after && !internal ? { status: after } : {}),
        }),
      )
      setReply('')
      setAfter('')
    })

  const change = (patch: Parameters<typeof updateTicket>[1]) =>
    run('change', async () => adopt(await updateTicket(ticket.id, patch)))

  const upload = (chosen: File | undefined) => {
    if (!chosen) return
    void run('upload', async () => {
      await uploadTicketFile(ticket.id, chosen, internal)
      adopt(await getTicket(ticket.id))
      if (file.current) file.current.value = ''
    })
  }

  const filesFor = (commentId: string | null) =>
    ticket.attachments.filter((a) => a.comment === commentId)

  const fileChip = (a: TicketAttachment) => (
    <button
      key={a.id}
      className="btn-link file-chip"
      title={`Added by ${a.uploaded_by_name} · ${when(a.created_at)}`}
      onClick={() => void run(a.id, () => downloadTicketFile(ticket.id, a))}
    >
      {a.filename} <span className="meta">({fileSize(a.size)})</span>
      {a.is_internal && <span className="badge badge-internal">Internal</span>}
    </button>
  )

  const closedForCustomer = ticket.status === 'closed'

  return (
    <div>
      <div className="breadcrumbs">
        <Link to="/tickets">Tickets</Link> / {ticket.key}
      </div>

      <div className="panel-header-row">
        <span className="panel-title">{ticket.subject}</span>
        <span className={`badge badge-ticket-${ticket.status}`}>{STATUS_LABEL[ticket.status]}</span>
        <span className={`badge badge-priority-${ticket.priority}`}>{titleCase(ticket.priority)}</span>
        <span className="panel-hint">
          {ticket.key} ·{' '}
          <Link className="row-link" to={`/customers/${ticket.organization}`}>
            {ticket.organization_name}
          </Link>{' '}
          · opened {when(ticket.created_at)} by {ticket.opened_by_name}
          {ticket.opened_by_type === 'staff' ? ' (staff, on the customer’s behalf)' : ''}
          {ticket.customer_unread ? ' · customer has not read the latest update' : ''}
        </span>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <div className="template-layout">
        <div>
          <div className="detail-section">
            <div className="thread-meta">
              <strong>{ticket.opened_by_name}</strong>
              <span className="meta"> · {when(ticket.created_at)}</span>
            </div>
            <div className="thread-body">{ticket.description}</div>
            {filesFor(null).length > 0 && <div className="file-row">{filesFor(null).map(fileChip)}</div>}
          </div>

          {ticket.comments.map((c) =>
            c.kind === 'event' ? (
              <div key={c.id} className="thread-event">
                {c.body} <span className="meta">· {c.author_name} · {when(c.created_at)}</span>
              </div>
            ) : (
              <div
                key={c.id}
                className={
                  c.is_internal
                    ? 'detail-section thread-internal'
                    : c.author_type === 'staff'
                      ? 'detail-section thread-staff'
                      : 'detail-section'
                }
              >
                <div className="thread-meta">
                  <strong>{c.author_name}</strong>
                  <span className="meta">
                    {' '}
                    · {c.author_type === 'staff' ? 'Staff' : 'Customer'} · {when(c.created_at)}
                  </span>
                  {c.is_internal && <span className="badge badge-internal">Internal note</span>}
                </div>
                <div className="thread-body">{c.body}</div>
                {filesFor(c.id).length > 0 && <div className="file-row">{filesFor(c.id).map(fileChip)}</div>}
              </div>
            ),
          )}

          <div className={internal ? 'detail-section thread-internal' : 'detail-section'}>
            <h3 className="section-title">{internal ? 'Internal note' : 'Reply to the customer'}</h3>
            <textarea
              className="input textarea"
              style={{ width: '100%' }}
              rows={5}
              aria-label={internal ? 'Internal note' : 'Reply'}
              placeholder={
                internal
                  ? 'Only staff will see this.'
                  : closedForCustomer
                    ? 'This ticket is closed. Reopen it to reply, or leave an internal note.'
                    : 'The customer sees this in the portal.'
              }
              value={reply}
              onChange={(e) => setReply(e.target.value)}
            />
            <div className="form-actions" style={{ flexWrap: 'wrap' }}>
              <label className="filter-checkbox">
                <input
                  type="checkbox"
                  checked={internal}
                  onChange={(e) => setInternal(e.target.checked)}
                />{' '}
                Internal note
              </label>
              {!internal && (
                <select
                  className="input"
                  aria-label="Status after sending"
                  value={after}
                  onChange={(e) => setAfter(e.target.value as '' | TicketStatus)}
                >
                  <option value="">Keep status</option>
                  <option value="pending">Then wait for the customer</option>
                  <option value="resolved">Then mark resolved</option>
                </select>
              )}
              <button
                className="btn btn-primary"
                disabled={busy !== null || !reply.trim() || (closedForCustomer && !internal)}
                onClick={() => void send()}
              >
                {busy === 'send' ? 'Sending…' : internal ? 'Add note' : 'Send reply'}
              </button>
              <button
                className="btn"
                disabled={busy !== null || (closedForCustomer && !internal)}
                onClick={() => file.current?.click()}
              >
                {busy === 'upload' ? 'Uploading…' : internal ? 'Attach internal file' : 'Attach file'}
              </button>
              <input ref={file} type="file" hidden onChange={(e) => upload(e.target.files?.[0])} />
            </div>
          </div>

          <div className="detail-section">
            <h3 className="section-title">Emails</h3>
            {ticket.notifications.length === 0 ? (
              <p className="meta">
                Nobody has been emailed about this ticket. Internal notes are never emailed.
              </p>
            ) : (
              <ul className="notify-list">
                {ticket.notifications.map((n) => (
                  <li key={n.id}>
                    <span className={`badge badge-notify-${n.status}`} title={n.detail}>
                      {n.status === 'sent' ? 'Sent' : n.status === 'failed' ? 'Failed' : 'Not sent'}
                    </span>
                    <span>
                      {NOTIFY_REASON[n.reason]} · to {n.email}
                      <span className="meta">
                        {' '}
                        · {n.audience === 'staff' ? 'Staff' : 'Customer'} · {when(n.created_at)}
                      </span>
                      {n.status === 'failed' && <div className="meta">{n.detail}</div>}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p className="meta">
              Emails name the ticket and link to it. They never include what the ticket says.
            </p>
          </div>
        </div>

        <div className="detail-section">
          <div className="field">
            <div className="field-label">Status</div>
            <select
              className="input"
              value={ticket.status}
              disabled={busy !== null}
              onChange={(e) => void change({ status: e.target.value as TicketStatus })}
            >
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {STATUS_LABEL[s]}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <div className="field-label">Priority</div>
            <select
              className="input"
              value={ticket.priority}
              disabled={busy !== null}
              onChange={(e) => void change({ priority: e.target.value as TicketPriority })}
            >
              {PRIORITIES.map((p) => (
                <option key={p} value={p}>
                  {titleCase(p)}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <div className="field-label">Assignee (staff email)</div>
            <input
              className="input"
              value={assignee}
              placeholder="Unassigned"
              onChange={(e) => setAssignee(e.target.value)}
              onBlur={() =>
                assignee.trim().toLowerCase() !== ticket.assignee_email &&
                void change({ assignee_email: assignee.trim() })
              }
            />
          </div>
          <p className="meta">
            Opened by {ticket.opened_by_email || ticket.opened_by_name}
            <br />
            Last activity {when(ticket.last_activity_at)}
            {ticket.resolved_at && (
              <>
                <br />
                Resolved {when(ticket.resolved_at)}
              </>
            )}
          </p>
          <button
            className="btn-link"
            disabled={busy !== null}
            onClick={() => {
              if (
                window.confirm(
                  `Delete ${ticket.key}? It disappears from the queue and from the customer's portal.`,
                )
              )
                void run('delete', async () => {
                  await deleteTicket(ticket.id)
                  navigate('/tickets')
                })
            }}
          >
            Delete ticket
          </button>
        </div>
      </div>
    </div>
  )
}
