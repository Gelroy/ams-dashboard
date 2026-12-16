import { useEffect, useState } from 'react'

import { apiErrorDetail, listOrganizations } from '../api'
import { createNotice, deleteNotice, listNotices, when, type Notice } from '../supportApi'
import type { Organization } from '../types'

const BLANK = {
  organization: '',
  title: '',
  body: '',
  severity: 'info' as Notice['severity'],
  expires: '',
}

/** Notices: short messages staff post to one customer's portal, such as a
 *  planned outage. They stay until they expire or are removed. */
export function NoticesPage() {
  const [notices, setNotices] = useState<Notice[] | null>(null)
  const [orgs, setOrgs] = useState<Organization[]>([])
  const [draft, setDraft] = useState(BLANK)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    Promise.all([listNotices(), listOrganizations({ limit: 200, has_ams_level: true })])
      .then(([list, organizations]) => {
        if (cancelled) return
        setNotices(list)
        setOrgs(organizations.results)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(apiErrorDetail(e))
      })
    return () => {
      cancelled = true
    }
  }, [])

  const run = async (tag: string, work: () => Promise<void>) => {
    setBusy(tag)
    setError(null)
    try {
      await work()
      setNotices(await listNotices())
    } catch (e) {
      setError(apiErrorDetail(e))
    } finally {
      setBusy(null)
    }
  }

  const post = () =>
    run('post', async () => {
      await createNotice({
        organization: draft.organization,
        title: draft.title,
        body: draft.body,
        severity: draft.severity,
        expires_at: draft.expires ? new Date(draft.expires).toISOString() : null,
      })
      setDraft(BLANK)
    })

  return (
    <div>
      <div className="panel-header-row">
        <span className="panel-title">Notices</span>
        <span className="panel-hint">
          Messages shown at the top of one customer's portal until they expire or are removed.
        </span>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <div className="detail-section">
        <h3 className="section-title">Post a notice</h3>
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
            <div className="field-label">Severity</div>
            <select
              className="input"
              value={draft.severity}
              onChange={(e) => setDraft({ ...draft, severity: e.target.value as Notice['severity'] })}
            >
              <option value="info">Information</option>
              <option value="warning">Warning</option>
              <option value="critical">Critical</option>
            </select>
          </div>
          <div className="field field-wide">
            <div className="field-label">Title</div>
            <input
              className="input"
              maxLength={200}
              value={draft.title}
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            />
          </div>
          <div className="field field-wide">
            <div className="field-label">Message</div>
            <textarea
              className="input textarea"
              rows={3}
              value={draft.body}
              onChange={(e) => setDraft({ ...draft, body: e.target.value })}
            />
          </div>
          <div className="field">
            <div className="field-label">Expires (optional)</div>
            <input
              className="input"
              type="datetime-local"
              value={draft.expires}
              onChange={(e) => setDraft({ ...draft, expires: e.target.value })}
            />
          </div>
        </div>
        <div className="form-actions">
          <button
            className="btn btn-primary"
            disabled={busy !== null || !draft.organization || !draft.title.trim()}
            onClick={() => void post()}
          >
            {busy === 'post' ? 'Posting…' : 'Post notice'}
          </button>
        </div>
      </div>

      <div className="table-wrap scroll-x">
        <table className="data-table ticket-table">
          <thead>
            <tr>
              <th>Notice</th>
              <th style={{ width: 110 }}>State</th>
              <th style={{ width: 160 }}>Posted</th>
              <th style={{ width: 150 }}>Expires</th>
              <th style={{ width: 80 }} />
            </tr>
          </thead>
          <tbody>
            {!notices && !error && (
              <tr>
                <td colSpan={5} className="state-cell">
                  Loading…
                </td>
              </tr>
            )}
            {notices?.length === 0 && (
              <tr>
                <td colSpan={5} className="state-cell">
                  No notices have been posted.
                </td>
              </tr>
            )}
            {notices?.map((n) => (
              <tr key={n.id}>
                <td>
                  <strong>{n.title}</strong>{' '}
                  <span className={`badge badge-notice-${n.severity}`}>
                    {n.severity === 'info' ? 'Information' : n.severity === 'warning' ? 'Warning' : 'Critical'}
                  </span>
                  <div className="meta">For {n.organization_name}</div>
                  {n.body && <div className="notice-text">{n.body}</div>}
                </td>
                <td>
                  <span className={n.is_active ? 'badge badge-portal-active' : 'badge'}>
                    {n.is_active ? 'Showing' : 'Not showing'}
                  </span>
                </td>
                <td>
                  {when(n.published_at)}
                  <div className="meta">{n.created_by_email}</div>
                </td>
                <td>{n.expires_at ? when(n.expires_at) : <span className="meta">Never</span>}</td>
                <td>
                  <button
                    className="btn-link"
                    disabled={busy !== null}
                    onClick={() => {
                      if (window.confirm(`Remove “${n.title}” from ${n.organization_name}'s portal?`))
                        void run(n.id, () => deleteNotice(n.id))
                    }}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
