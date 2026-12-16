import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'

import {
  attachToTicket,
  getMe,
  getTicket,
  getTicketFile,
  replyToTicket,
  resolveTicket,
  type Me,
  type PortalTicketDetail,
  type TicketFile,
} from '../api'
import { Shell } from '../components/Shell'
import { when } from '../format'

const size = (bytes: number) =>
  bytes < 1_048_576 ? `${Math.ceil(bytes / 1024)} KB` : `${(bytes / 1_048_576).toFixed(1)} MB`

/** One ticket: the conversation with the AMS team, a reply box, files. */
export function TicketPage() {
  const { id = '' } = useParams()
  const [me, setMe] = useState<Me | null>(null)
  const [ticket, setTicket] = useState<PortalTicketDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [reply, setReply] = useState('')
  const file = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let cancelled = false
    Promise.all([getMe(), getTicket(id)])
      .then(([m, t]) => {
        if (cancelled) return
        setMe(m)
        setTicket(t)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load this ticket.')
      })
    return () => {
      cancelled = true
    }
  }, [id])

  async function run(tag: string, work: () => Promise<void>) {
    setBusy(tag)
    setError(null)
    try {
      await work()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong. Please try again.')
    } finally {
      setBusy(null)
    }
  }

  const sendReply = () =>
    run('reply', async () => {
      setTicket(await replyToTicket(id, reply))
      setReply('')
    })

  const attach = (chosen: File | undefined) => {
    if (!chosen) return
    void run('attach', async () => {
      await attachToTicket(id, chosen)
      setTicket(await getTicket(id))
      if (file.current) file.current.value = ''
    })
  }

  const download = (f: TicketFile) =>
    run(f.id, async () => {
      const url = URL.createObjectURL(await getTicketFile(id, f.id))
      const link = document.createElement('a')
      link.href = url
      link.download = f.filename
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
    })

  const files = (commentId: string | null) => {
    const list = ticket?.attachments.filter((a) => a.comment === commentId) ?? []
    if (list.length === 0) return null
    return (
      <ul className="files">
        {list.map((f) => (
          <li key={f.id}>
            <button type="button" className="link" disabled={busy !== null} onClick={() => void download(f)}>
              {f.filename}
            </button>{' '}
            <span className="muted small">
              {size(f.size)} · added by {f.uploaded_by} · {when(f.created_at)}
            </span>
          </li>
        ))}
      </ul>
    )
  }

  return (
    <Shell email={me?.email ?? null}>
      <p className="eyebrow">
        <Link to="/tickets">Support tickets</Link>
        {ticket ? ` / ${ticket.key}` : ''}
      </p>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!ticket && !error && <p className="muted">Loading…</p>}

      {ticket && (
        <>
          <div className="title-row">
            <h1>{ticket.subject}</h1>
            <span className={`pill pill-${ticket.status}`}>{ticket.status_label}</span>
          </div>
          <p className="muted">
            {ticket.key} · opened {when(ticket.created_at)} by{' '}
            {ticket.opened_by_me ? 'you' : ticket.opened_by}
            {ticket.priority !== 'normal' ? ` · ${ticket.priority} priority` : ''}
          </p>

          <section className="card message">
            <p className="message-head">
              <strong>{ticket.opened_by_me ? 'You' : ticket.opened_by}</strong>
              <span className="muted small"> · {when(ticket.created_at)}</span>
            </p>
            <div className="message-body">{ticket.description}</div>
            {files(null)}
          </section>

          {ticket.comments.map((c) =>
            c.kind === 'event' ? (
              <p key={c.id} className="event muted small">
                {c.body} {when(c.created_at)}
              </p>
            ) : (
              <section key={c.id} className={c.from_support ? 'card message from-support' : 'card message'}>
                <p className="message-head">
                  <strong>{c.is_me ? 'You' : c.author}</strong>
                  <span className="muted small"> · {when(c.created_at)}</span>
                </p>
                <div className="message-body">{c.body}</div>
                {files(c.id)}
              </section>
            ),
          )}

          {ticket.can_reply ? (
            <section className="card ticket-form">
              <h2>{ticket.status === 'resolved' ? 'Reply to reopen this ticket' : 'Reply'}</h2>
              <label>
                <span className="visually-hidden">Your reply</span>
                <textarea
                  value={reply}
                  rows={5}
                  placeholder="Write to the AMS team…"
                  onChange={(e) => setReply(e.target.value)}
                />
              </label>
              <div className="form-row">
                <button
                  type="button"
                  className="primary"
                  disabled={busy !== null || !reply.trim()}
                  onClick={() => void sendReply()}
                >
                  {busy === 'reply' ? 'Sending…' : 'Send reply'}
                </button>
                <button type="button" className="quiet" disabled={busy !== null} onClick={() => file.current?.click()}>
                  {busy === 'attach' ? 'Uploading…' : 'Attach a file'}
                </button>
                <input ref={file} type="file" hidden onChange={(e) => attach(e.target.files?.[0])} />
                {ticket.is_active && (
                  <button
                    type="button"
                    className="quiet push-right"
                    disabled={busy !== null}
                    onClick={() =>
                      void run('resolve', async () => setTicket(await resolveTicket(id)))
                    }
                  >
                    {busy === 'resolve' ? 'Saving…' : 'This is fixed'}
                  </button>
                )}
              </div>
              <p className="muted small">
                Files up to 10 MB: PDF, images, text and log files, Office documents, ZIP.
              </p>
            </section>
          ) : (
            <section className="card empty">
              <p>This ticket is closed.</p>
              <p className="muted">
                If it is still a problem, <Link to="/tickets">open a new ticket</Link> and mention{' '}
                {ticket.key}.
              </p>
            </section>
          )}
        </>
      )}
    </Shell>
  )
}
