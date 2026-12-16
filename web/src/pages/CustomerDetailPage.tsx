import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'

import {
  createOrgDocument,
  deleteOrgDocument,
  getOrganization,
  listBaskets,
  listOrgUsers,
  apiErrorDetail,
  portalUserAction,
  type PortalUserAction,
  listPatchHistory,
  updateOrganization,
  updateOrgDocument,
  updateOrgUser,
} from '../api'
import { CustomerAnalyticsSection } from '../components/CustomerAnalyticsSection'
import { listTickets, STATUS_LABEL, titleCase, when, type Ticket } from '../supportApi'
import { CustomerSystemsSection } from '../components/CustomerSystemsSection'
import type {
  AmsLevel,
  Basket,
  Country,
  EditableOrgFields,
  Organization,
  OrgUser,
  PatchHistoryEntry,
} from '../types'

const AMS_LEVELS: AmsLevel[] = ['Essential', 'Enhanced', 'Expert']
const COUNTRIES: Country[] = ['US', 'CA']

export function CustomerDetailPage() {
  const { id = '' } = useParams<{ id: string }>()
  const [org, setOrg] = useState<Organization | null>(null)
  const [users, setUsers] = useState<OrgUser[]>([])
  const [baskets, setBaskets] = useState<Basket[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    // listBaskets is small and shared — fetched once with the org so the
    // Primary Basket dropdown is populated alongside everything else.
    Promise.all([getOrganization(id), listOrgUsers(id), listBaskets()])
      .then(([orgData, usersData, basketsData]) => {
        if (cancelled) return
        setOrg(orgData)
        setUsers(usersData.results)
        setBaskets(basketsData)
      })
      .catch((e: Error) => {
        if (cancelled) return
        setError(e.message)
      })
      .finally(() => {
        if (cancelled) return
        setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [id])

  if (loading) return <div className="state-cell">Loading…</div>
  if (error) return <div className="error-banner">Error: {error}</div>
  if (!org) return <div className="state-cell">Customer not found.</div>

  return (
    <div>
      <div className="breadcrumbs">
        <Link to="/customers">← Customers</Link>
      </div>
      <div className="panel-header-row">
        <span className="panel-title">{org.display_name}</span>
        <span className="panel-hint">
          JIRA: {org.jira_name} · ID: {org.jira_org_id}
        </span>
      </div>

      <CollapsibleSection title="Details">
        <DetailsSection org={org} baskets={baskets} onUpdated={setOrg} />
      </CollapsibleSection>
      <CollapsibleSection title="Customer Systems">
        <CustomerSystemsSection orgId={id} />
      </CollapsibleSection>
      <CollapsibleSection title="Users" defaultOpen={false}>
        <UsersSection orgId={id} users={users} onUsersChanged={setUsers} />
      </CollapsibleSection>
      <CollapsibleSection title="Analytics">
        <CustomerAnalyticsSection orgId={id} />
      </CollapsibleSection>
      <CollapsibleSection title="Support Tickets">
        <SupportTicketsSection orgId={id} />
      </CollapsibleSection>
      <CollapsibleSection title="Patch History">
        <PatchHistorySection orgId={id} />
      </CollapsibleSection>
    </div>
  )
}

function CollapsibleSection({
  title,
  defaultOpen = true,
  children,
}: {
  title: string
  defaultOpen?: boolean
  children: React.ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <section className="detail-section collapsible">
      <div
        className="section-header"
        role="button"
        tabIndex={0}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            setOpen(!open)
          }
        }}
      >
        <span className={open ? 'chevron-btn open' : 'chevron-btn'}>
          {open ? '▼' : '▶'}
        </span>
        <h3 className="section-title">{title}</h3>
      </div>
      <div className="section-body" style={{ display: open ? 'block' : 'none' }}>
        {children}
      </div>
    </section>
  )
}

function DetailsSection({
  org,
  baskets,
  onUpdated,
}: {
  org: Organization
  baskets: Basket[]
  onUpdated: (o: Organization) => void
}) {
  const [draft, setDraft] = useState<EditableOrgFields>({
    local_name: org.local_name,
    ams_level: org.ams_level,
    zabbix_status: org.zabbix_status,
    not_using_zabbix: org.not_using_zabbix,
    country: org.country,
    help_desk_phone: org.help_desk_phone,
    roadmap: org.roadmap,
    notes: org.notes,
    primary_basket: org.primary_basket,
  })
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [savedAt, setSavedAt] = useState<number | null>(null)
  // Primary basket auto-saves on dropdown change (separate from the
  // batched Save Changes flow); track its own error so a basket-save
  // failure doesn't pollute the global form's saveError.
  const [basketError, setBasketError] = useState<string | null>(null)

  const set = <K extends keyof EditableOrgFields>(key: K, value: EditableOrgFields[K]) =>
    setDraft((d) => ({ ...d, [key]: value }))

  const save = () => {
    setSaving(true)
    setSaveError(null)
    updateOrganization(org.id, draft)
      .then((updated) => {
        onUpdated(updated)
        setSavedAt(Date.now())
      })
      .catch((e: Error) => setSaveError(e.message))
      .finally(() => setSaving(false))
  }

  return (
    <>
      <div className="form-grid">
        <Field label="Company Name (override)">
          <input
            className="input"
            value={draft.local_name ?? ''}
            placeholder={org.jira_name}
            onChange={(e) => set('local_name', e.target.value || null)}
          />
        </Field>
        <Field label="AMS Level">
          <select
            className="input"
            value={draft.ams_level ?? ''}
            onChange={(e) => set('ams_level', (e.target.value as AmsLevel) || null)}
          >
            <option value="">— Not set —</option>
            {AMS_LEVELS.map((l) => (
              <option key={l} value={l}>
                {l}
              </option>
            ))}
          </select>
        </Field>
        {/* Zabbix / Country / Help Desk # moved to the bottom of the form
            so the most edit-frequent strategic fields (Roadmap, Notes,
            Primary Basket) sit higher in reading order. */}
        <Field label="Documents" wide>
          <DocumentsField org={org} onChanged={onUpdated} />
        </Field>
        <Field label={`SMEs${org.sme_staff.length ? ` (${org.sme_staff.length})` : ''}`} wide>
          {org.sme_staff.length === 0 ? (
            <span className="meta">
              None assigned. Set in the Staff panel.
            </span>
          ) : (
            <div className="sme-inline">
              {org.sme_staff.map((s) => (
                <span key={s.id} className="sme-chip">
                  {s.email ? (
                    <a href={`mailto:${s.email}`}>{s.name}</a>
                  ) : (
                    <strong>{s.name}</strong>
                  )}
                  {s.phone && (
                    <a className="meta" href={`tel:${s.phone}`}>
                      {formatPhone(s.phone)}
                    </a>
                  )}
                </span>
              ))}
            </div>
          )}
        </Field>
        <Field label="Primary Basket" wide>
          <PrimaryBasketField
            value={draft.primary_basket}
            baskets={baskets}
            // Server-derived snapshot from the FK; refreshes immediately
            // because the dropdown auto-PATCHes (below).
            softwares={org.primary_basket_softwares}
            error={basketError}
            onChange={(v) => {
              // Update local draft so the select stays controlled, then
              // PATCH right away so the chip list refreshes without
              // needing the global Save button. Other unsaved fields in
              // `draft` are left untouched — we send only primary_basket.
              set('primary_basket', v)
              setBasketError(null)
              updateOrganization(org.id, { primary_basket: v })
                .then(onUpdated)
                .catch((e: Error) => setBasketError(e.message))
            }}
          />
        </Field>
        <ExpandableField
          label="Roadmap"
          value={draft.roadmap ?? null}
          onChange={(v) => set('roadmap', v)}
        />
        <ExpandableField
          label="Notes"
          value={draft.notes ?? null}
          onChange={(v) => set('notes', v)}
        />
        <Field label="Open Tickets">
          <span className="meta">
            {org.open_ticket_count ?? '—'}
            {(org.automated_ticket_count != null || org.manual_ticket_count != null) && (
              <>
                {' · '}Automated {org.automated_ticket_count ?? '—'} / Manual{' '}
                {org.manual_ticket_count ?? '—'}
              </>
            )}
            {org.ticket_count_synced_at && (
              <> · synced {new Date(org.ticket_count_synced_at).toLocaleString()}</>
            )}
          </span>
        </Field>
        <Field label="Last JIRA Sync">
          <span className="meta">
            {org.jira_synced_at ? new Date(org.jira_synced_at).toLocaleString() : '—'}
          </span>
        </Field>
        {/* Contact / geo / monitoring opt-out — kept at the bottom of the
            form so the daily-edit strategic fields rise to the top. The
            2-column grid puts Help Desk # in column 1 and Country in
            column 2 on the same row; Not Using Zabbix occupies the next
            row by itself, sitting just above the Save button. */}
        <Field label="Help Desk #">
          <input
            className="input"
            value={draft.help_desk_phone ?? ''}
            placeholder="5551234567"
            onChange={(e) => set('help_desk_phone', e.target.value || null)}
          />
        </Field>
        <Field label="Country">
          <select
            className="input"
            value={draft.country ?? ''}
            onChange={(e) => set('country', (e.target.value as Country) || null)}
          >
            <option value="">— Not set —</option>
            {COUNTRIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Zabbix">
          <label
            style={{ display: 'inline-flex', alignItems: 'center', gap: 6, padding: '4px 0' }}
          >
            <input
              type="checkbox"
              checked={!!draft.not_using_zabbix}
              onChange={(e) => set('not_using_zabbix', e.target.checked)}
            />
            Not Using Zabbix
          </label>
        </Field>
      </div>
      <div className="form-actions">
        <button className="btn btn-primary" onClick={save} disabled={saving}>
          {saving ? 'Saving…' : 'Save Changes'}
        </button>
        {savedAt && !saving && <span className="saved-indicator">Saved</span>}
        {saveError && <span className="error-text">{saveError}</span>}
      </div>
    </>
  )
}

type DocsMode = 'view' | 'edit' | 'add'

function DocumentsField({
  org,
  onChanged,
}: {
  org: Organization
  onChanged: (o: Organization) => void
}) {
  const docs = org.documents
  const [selectedId, setSelectedId] = useState<string>(docs[0]?.id ?? '')
  const [mode, setMode] = useState<DocsMode>('view')
  const [formDescription, setFormDescription] = useState('')
  const [formUrl, setFormUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const selected = docs.find((d) => d.id === selectedId) ?? docs[0]

  const refresh = async () => {
    const fresh = await getOrganization(org.id)
    onChanged(fresh)
  }

  const open = () => {
    if (!selected) return
    window.open(selected.url, '_blank', 'noopener,noreferrer')
  }

  const startEdit = () => {
    if (!selected) return
    setFormDescription(selected.description)
    setFormUrl(selected.url)
    setError(null)
    setMode('edit')
  }

  const startAdd = () => {
    setFormDescription('')
    setFormUrl('')
    setError(null)
    setMode('add')
  }

  const closeForm = () => {
    setMode('view')
    setError(null)
  }

  const submitDone = async () => {
    const description = formDescription.trim()
    const url = formUrl.trim()
    if (!description || !url) return
    setBusy(true)
    setError(null)
    try {
      if (mode === 'edit' && selected) {
        await updateOrgDocument(org.id, selected.id, { description, url })
      } else if (mode === 'add') {
        const created = await createOrgDocument(org.id, {
          description,
          url,
          position: docs.length,
        })
        setSelectedId(created.id)
      }
      await refresh()
      closeForm()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const submitDelete = async () => {
    if (mode === 'add') {
      // Nothing persisted yet — just discard the form.
      closeForm()
      return
    }
    if (!selected) return
    if (!window.confirm(`Delete "${selected.description}"?`)) return
    setBusy(true)
    setError(null)
    try {
      await deleteOrgDocument(org.id, selected.id)
      await refresh()
      // Select the next remaining doc, if any.
      const remaining = docs.filter((d) => d.id !== selected.id)
      setSelectedId(remaining[0]?.id ?? '')
      closeForm()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="documents-field">
      <div className="documents-row">
        {docs.length > 0 && (
          <>
            <select
              className="input"
              style={{ minWidth: 240 }}
              value={selected?.id ?? ''}
              onChange={(e) => {
                setSelectedId(e.target.value)
                if (mode !== 'view') closeForm()
              }}
              disabled={mode !== 'view'}
            >
              {docs.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.description}
                </option>
              ))}
            </select>
            <button className="btn" onClick={open} disabled={!selected || mode !== 'view'}>
              Open
            </button>
            <button
              className={mode === 'edit' ? 'btn btn-primary' : 'btn'}
              onClick={mode === 'edit' ? closeForm : startEdit}
              disabled={!selected || mode === 'add'}
            >
              Edit
            </button>
          </>
        )}
        {docs.length === 0 && <span className="meta">No documents yet.</span>}
        <button
          className={mode === 'add' ? 'btn btn-primary' : 'btn'}
          onClick={mode === 'add' ? closeForm : startAdd}
          disabled={mode === 'edit'}
        >
          Add
        </button>
      </div>

      {mode !== 'view' && (
        <div className="documents-form">
          <div className="field">
            <div className="field-label">Description</div>
            <input
              className="input"
              value={formDescription}
              autoFocus
              onChange={(e) => setFormDescription(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') submitDone()
              }}
            />
          </div>
          <div className="field">
            <div className="field-label">URL</div>
            <input
              className="input"
              type="url"
              placeholder="https://…"
              value={formUrl}
              onChange={(e) => setFormUrl(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') submitDone()
              }}
            />
          </div>
          <div className="form-actions">
            <button
              className="btn btn-primary"
              disabled={busy || !formDescription.trim() || !formUrl.trim()}
              onClick={submitDone}
            >
              Done
            </button>
            <button className="btn" disabled={busy} onClick={submitDelete}>
              Delete
            </button>
            {error && <span className="error-text">{error}</span>}
          </div>
        </div>
      )}
    </div>
  )
}

function formatPhone(raw: string): string {
  const d = raw.replace(/\D/g, '')
  if (d.length === 10) return `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}`
  return raw
}

/** Copy `text` to the system clipboard. Prefers the async Clipboard API
 *  (only available in secure contexts — i.e., HTTPS or localhost), and
 *  falls back to the older execCommand path with a hidden textarea so the
 *  header-click email copy works during the HTTP-only window before our
 *  cert lands. Returns true if the copy succeeded. */
async function copyToClipboard(text: string): Promise<boolean> {
  // Prefer the async API when allowed.
  if (typeof navigator !== 'undefined' && navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // fall through to legacy path
    }
  }
  // Legacy fallback — works on http:// pages where the async API is gated.
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.top = '-1000px'
    ta.style.opacity = '0'
    ta.setAttribute('readonly', '')
    document.body.appendChild(ta)
    ta.select()
    ta.setSelectionRange(0, text.length)
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}

function UsersSection({
  orgId,
  users,
  onUsersChanged,
}: {
  orgId: string
  users: OrgUser[]
  onUsersChanged: (u: OrgUser[]) => void
}) {
  const [savingId, setSavingId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // JIRA syncs every user assigned to an org, but the AMS team only deals
  // with a subset. Hidden rows stay in the DB (so sync keeps them current
  // in case they become relevant again) but disappear from the table until
  // this is toggled on.
  const [showHidden, setShowHidden] = useState(false)
  // Transient feedback after a header-click copy. Cleared by a timer.
  const [copyMsg, setCopyMsg] = useState<string | null>(null)

  const visibleUsers = showHidden ? users : users.filter((u) => !u.is_hidden)
  const hiddenCount = users.filter((u) => u.is_hidden).length

  const patchUser = (userId: string, patch: Partial<OrgUser>) => {
    // Optimistic update
    onUsersChanged(users.map((u) => (u.id === userId ? { ...u, ...patch } : u)))
    setSavingId(userId)
    setError(null)
    updateOrgUser(orgId, userId, patch)
      .then((updated) => {
        onUsersChanged(users.map((u) => (u.id === userId ? updated : u)))
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => setSavingId(null))
  }

  // Customer Portal access. Invite and disable have visible consequences
  // for the customer (an email, an immediate sign-out), so both confirm.
  const [portalBusyId, setPortalBusyId] = useState<string | null>(null)
  const runPortalAction = (u: OrgUser, action: PortalUserAction) => {
    const email = u.local_email || u.email || 'this user'
    if (
      action === 'invite' &&
      !window.confirm(
        `Send a Customer Portal invitation to ${email}?\n\n` +
          'They will receive an email with a temporary password.',
      )
    ) {
      return
    }
    if (
      action === 'disable' &&
      !window.confirm(`Disable portal access for ${email}? They are signed out immediately.`)
    ) {
      return
    }
    setPortalBusyId(u.id)
    setError(null)
    portalUserAction(orgId, u.id, action)
      .then((updated) => {
        onUsersChanged(users.map((x) => (x.id === u.id ? updated : x)))
      })
      .catch((e: unknown) => setError(apiErrorDetail(e)))
      .finally(() => setPortalBusyId(null))
  }

  const copyEmailsForFlag = (
    flag: 'alerts_enabled' | 'is_primary' | 'ams_report',
    label: string,
  ) => {
    // Prefer the local override; fall back to the JIRA email.
    const emails = users
      .filter((u) => u[flag])
      .map((u) => (u.local_email ?? u.email ?? '').trim())
      .filter(Boolean)
    if (emails.length === 0) {
      flashCopyMsg(`No users have ${label} checked.`)
      return
    }
    const text = emails.join('; ')
    copyToClipboard(text)
      .then((ok) => {
        flashCopyMsg(
          ok
            ? `Copied ${emails.length} ${label} email${emails.length === 1 ? '' : 's'}`
            : 'Copy failed — your browser blocked clipboard access.',
        )
      })
      .catch(() => flashCopyMsg('Copy failed — your browser blocked clipboard access.'))
  }

  const flashCopyMsg = (msg: string) => {
    setCopyMsg(msg)
    window.setTimeout(() => setCopyMsg(null), 2500)
  }

  return (
    <>
      {error && <div className="error-banner">{error}</div>}

      <div className="filter-bar">
        <label className="filter-checkbox">
          <input
            type="checkbox"
            checked={showHidden}
            onChange={(e) => setShowHidden(e.target.checked)}
          />
          Show hidden users
          {hiddenCount > 0 && (
            <span className="meta"> ({hiddenCount} hidden)</span>
          )}
        </label>
        {copyMsg && <span className="meta">· {copyMsg}</span>}
      </div>

      {users.length === 0 ? (
        <div className="state-cell">
          No users synced yet. Run <code>python manage.py sync_jira_users</code>.
        </div>
      ) : visibleUsers.length === 0 ? (
        <div className="state-cell">
          All {users.length} users are hidden. Toggle &ldquo;Show hidden users&rdquo; above
          to bring them back.
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Email</th>
                <th style={{ width: 120 }}>Role</th>
                <th
                  style={{ width: 80, cursor: 'pointer' }}
                  onClick={() => copyEmailsForFlag('alerts_enabled', 'Alerts')}
                  title="Click to copy emails of users with Alerts checked"
                >
                  Alerts <span className="meta">⧉</span>
                </th>
                <th
                  style={{ width: 80, cursor: 'pointer' }}
                  onClick={() => copyEmailsForFlag('is_primary', 'Primary')}
                  title="Click to copy emails of users with Primary checked"
                >
                  Primary <span className="meta">⧉</span>
                </th>
                <th
                  style={{ width: 100, cursor: 'pointer' }}
                  onClick={() => copyEmailsForFlag('ams_report', 'AMS Report')}
                  title="Click to copy emails of users with AMS Report checked"
                >
                  AMS Report <span className="meta">⧉</span>
                </th>
                <th style={{ width: 190 }} title="Customer Portal access">
                  Portal
                </th>
                <th style={{ width: 60 }}>Hide</th>
              </tr>
            </thead>
            <tbody>
              {visibleUsers.map((u) => (
                <tr key={u.id} style={u.is_hidden ? { opacity: 0.5 } : undefined}>
                  <td>
                    <input
                      key={`name-${u.id}-${u.local_display_name ?? ''}-${u.display_name ?? ''}`}
                      className="input compact"
                      defaultValue={u.local_display_name ?? u.display_name ?? ''}
                      placeholder={u.display_name ?? '—'}
                      title={
                        u.display_name
                          ? `JIRA: ${u.display_name}`
                          : 'No JIRA display name'
                      }
                      onBlur={(e) => {
                        const typed = e.target.value.trim()
                        const desired = typed || null
                        // Typing the JIRA value back == clearing the override.
                        const normalized =
                          desired !== null && desired === u.display_name ? null : desired
                        if (normalized !== (u.local_display_name ?? null)) {
                          patchUser(u.id, { local_display_name: normalized })
                        }
                      }}
                    />
                    {savingId === u.id && <span className="meta"> · saving…</span>}
                  </td>
                  <td>
                    <input
                      key={`email-${u.id}-${u.local_email ?? ''}-${u.email ?? ''}`}
                      className="input compact"
                      defaultValue={u.local_email ?? u.email ?? ''}
                      placeholder={u.email ?? '—'}
                      title={u.email ? `JIRA: ${u.email}` : 'No JIRA email'}
                      onBlur={(e) => {
                        const typed = e.target.value.trim()
                        const desired = typed || null
                        const normalized =
                          desired !== null && desired === u.email ? null : desired
                        if (normalized !== (u.local_email ?? null)) {
                          patchUser(u.id, { local_email: normalized })
                        }
                      }}
                    />
                  </td>
                  <td>
                    <input
                      className="input compact"
                      style={{ width: 100 }}
                      value={u.role ?? ''}
                      placeholder="—"
                      onChange={(e) =>
                        onUsersChanged(
                          users.map((x) => (x.id === u.id ? { ...x, role: e.target.value } : x)),
                        )
                      }
                      onBlur={(e) => patchUser(u.id, { role: e.target.value || null })}
                    />
                  </td>
                  <td style={{ textAlign: 'center' }}>
                    <input
                      type="checkbox"
                      checked={u.alerts_enabled}
                      onChange={(e) => patchUser(u.id, { alerts_enabled: e.target.checked })}
                    />
                  </td>
                  <td style={{ textAlign: 'center' }}>
                    <input
                      type="checkbox"
                      checked={u.is_primary}
                      onChange={(e) => patchUser(u.id, { is_primary: e.target.checked })}
                    />
                  </td>
                  <td style={{ textAlign: 'center' }}>
                    <input
                      type="checkbox"
                      checked={u.ams_report}
                      onChange={(e) => patchUser(u.id, { ams_report: e.target.checked })}
                    />
                  </td>
                  <td>
                    <PortalCell
                      user={u}
                      busy={portalBusyId === u.id}
                      onAction={(action) => runPortalAction(u, action)}
                    />
                  </td>
                  <td style={{ textAlign: 'center' }}>
                    <input
                      type="checkbox"
                      checked={u.is_hidden}
                      onChange={(e) => patchUser(u.id, { is_hidden: e.target.checked })}
                      title={u.is_hidden ? 'Currently hidden — uncheck to restore' : 'Hide this user from the default view'}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}

/** Portal status + the one or two actions that make sense in that state. */
function PortalCell({
  user,
  busy,
  onAction,
}: {
  user: OrgUser
  busy: boolean
  onAction: (action: PortalUserAction) => void
}) {
  const account = user.portal_account
  const hasEmail = Boolean(user.local_email || user.email)
  const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString() : '—')

  if (!account) {
    return (
      <button
        className="btn-link"
        disabled={busy || !hasEmail}
        onClick={() => onAction('invite')}
        title={
          hasEmail
            ? 'Email this user an invitation to the Customer Portal'
            : 'Add an email address before inviting this user'
        }
      >
        {busy ? 'Inviting…' : 'Invite to Portal'}
      </button>
    )
  }

  const label = { invited: 'Invited', active: 'Active', disabled: 'Disabled' }[account.status]
  const title =
    `${account.email}\nInvited ${fmt(account.invited_at)}` +
    (account.invited_by ? ` by ${account.invited_by}` : '') +
    `\nLast sign-in: ${fmt(account.last_login_at)}`
  return (
    <span className="portal-cell">
      <span className={`badge badge-portal-${account.status}`} title={title}>
        {label}
      </span>
      {account.status === 'invited' && (
        <button className="btn-link" disabled={busy} onClick={() => onAction('resend')}>
          Resend
        </button>
      )}
      {account.status === 'disabled' ? (
        <button className="btn-link" disabled={busy} onClick={() => onAction('enable')}>
          Enable
        </button>
      ) : (
        <button className="btn-link" disabled={busy} onClick={() => onAction('disable')}>
          Disable
        </button>
      )}
    </span>
  )
}

/** This customer's portal tickets: what is open, then the recent rest. */
function SupportTicketsSection({ orgId }: { orgId: string }) {
  const [tickets, setTickets] = useState<Ticket[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    listTickets({ organization: orgId, status: 'all' })
      .then((r) => {
        if (!cancelled) setTickets(r.results)
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message)
      })
    return () => {
      cancelled = true
    }
  }, [orgId])

  if (error) return <div className="error-banner">{error}</div>
  if (!tickets) return <div className="state-cell">Loading…</div>
  if (tickets.length === 0) {
    return (
      <div className="state-cell">
        No tickets yet. They appear here when this customer raises one in the portal, or when
        staff open one for them from <Link to="/tickets">Tickets</Link>.
      </div>
    )
  }
  const active = tickets.filter((t) => t.status === 'open' || t.status === 'pending')
  const rest = tickets.filter((t) => t.status !== 'open' && t.status !== 'pending').slice(0, 10)
  return (
    <>
      <p className="meta" style={{ marginTop: 0 }}>
        {active.length} open · {tickets.length - active.length} resolved or closed ·{' '}
        <Link className="row-link" to={`/tickets?organization=${orgId}&status=all`}>
          See all in the queue
        </Link>
      </p>
      <table className="data-table">
        <thead>
          <tr>
            <th style={{ width: 100 }}>Ticket</th>
            <th>Subject</th>
            <th style={{ width: 90 }}>Priority</th>
            <th style={{ width: 170 }}>Status</th>
            <th style={{ width: 170 }}>Last activity</th>
          </tr>
        </thead>
        <tbody>
          {[...active, ...rest].map((t) => (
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
              </td>
              <td>
                <span className={`badge badge-priority-${t.priority}`}>{titleCase(t.priority)}</span>
              </td>
              <td>
                <span className={`badge badge-ticket-${t.status}`}>{STATUS_LABEL[t.status]}</span>
              </td>
              <td>{when(t.last_activity_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}

function PatchHistorySection({ orgId }: { orgId: string }) {
  const [entries, setEntries] = useState<PatchHistoryEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [envFilter, setEnvFilter] = useState('')

  useEffect(() => {
    setLoading(true)
    setError(null)
    listPatchHistory({ organization: orgId })
      .then(setEntries)
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false))
  }, [orgId])

  if (loading) return <div className="state-cell">Loading…</div>
  if (error) return <div className="error-banner">{error}</div>
  if (entries.length === 0) {
    return (
      <div className="state-cell">
        No patches recorded yet for this customer. Rows appear here when a
        Patch Execution is finalized (one row per software release applied).
      </div>
    )
  }

  // Distinct envs for the filter dropdown.
  const envNames = Array.from(new Set(entries.map((e) => e.environment_name))).sort()

  // Apply env filter.
  const visible = envFilter
    ? entries.filter((e) => e.environment_name === envFilter)
    : entries

  // Group by software_name. Within each, sort ascending by patched_on so
  // the row order *is* the evolution story (oldest → newest, .10 → .11 → .12).
  const bySoftware = new Map<string, PatchHistoryEntry[]>()
  for (const e of visible) {
    const arr = bySoftware.get(e.software_name) ?? []
    arr.push(e)
    bySoftware.set(e.software_name, arr)
  }
  for (const arr of bySoftware.values()) {
    arr.sort((a, b) => a.patched_on.localeCompare(b.patched_on))
  }
  const softwareNames = Array.from(bySoftware.keys()).sort()

  return (
    <>
      <div className="filter-bar">
        <label className="filter-checkbox">
          Environment:
          <select
            className="input compact"
            value={envFilter}
            onChange={(e) => setEnvFilter(e.target.value)}
            style={{ marginLeft: '0.5rem' }}
          >
            <option value="">All</option>
            {envNames.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <span className="meta">
          {visible.length} patch{visible.length === 1 ? '' : 'es'} across{' '}
          {softwareNames.length} software item{softwareNames.length === 1 ? '' : 's'}
        </span>
      </div>

      {softwareNames.map((name) => {
        const rows = bySoftware.get(name)!
        return (
          <div key={name} className="patch-history-software">
            <h4 className="patch-history-heading">{name}</h4>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th style={{ width: 130 }}>Date</th>
                    <th style={{ width: 110 }}>Environment</th>
                    <th>Release</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((e) => (
                    <tr key={e.id}>
                      <td>{formatPatchDate(e.patched_on)}</td>
                      <td>{e.environment_name}</td>
                      <td>
                        {e.from_release ? (
                          <>
                            <span className="meta">{e.from_release}</span>
                            {' → '}
                            <strong>{e.to_release}</strong>
                          </>
                        ) : (
                          <>
                            <span className="meta">initial</span>
                            {' → '}
                            <strong>{e.to_release}</strong>
                          </>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )
      })}
    </>
  )
}

function formatPatchDate(iso: string): string {
  // PatchHistory.patched_on is a date-only string (YYYY-MM-DD). Anchor to
  // local midnight so Date() doesn't apply a TZ shift.
  const d = new Date(iso + 'T00:00:00')
  return d.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })
}

function Field({
  label,
  wide,
  children,
}: {
  label: string
  wide?: boolean
  children: React.ReactNode
}) {
  return (
    <div className={wide ? 'field field-wide' : 'field'}>
      <div className="field-label">{label}</div>
      <div className="field-control">{children}</div>
    </div>
  )
}

/** Primary Basket dropdown + the basket's softwares preview. The softwares
 *  list is rendered from the org's server-derived snapshot, so it lags by
 *  one Save round-trip when the user picks a different basket — until they
 *  click Save the dropdown reflects the draft choice but the list still
 *  shows the previously-saved basket's contents. Acceptable tradeoff vs
 *  fetching basket details on every dropdown change. */
function PrimaryBasketField({
  value,
  baskets,
  softwares,
  error,
  onChange,
}: {
  value: string | null | undefined
  baskets: Basket[]
  softwares: Organization['primary_basket_softwares']
  error: string | null
  onChange: (next: string | null) => void
}) {
  return (
    <div>
      <select
        className="input"
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value || null)}
      >
        <option value="">— Not set —</option>
        {baskets.map((b) => (
          <option key={b.id} value={b.id}>
            {b.name}
          </option>
        ))}
      </select>
      {error && <div className="error-text" style={{ marginTop: 6 }}>{error}</div>}
      {value && softwares.length === 0 && (
        <div className="meta" style={{ marginTop: 6 }}>
          This basket has no software pinned yet.
        </div>
      )}
      {softwares.length > 0 && (
        <div className="env-chips" style={{ marginTop: 6 }}>
          {softwares.map((s) => (
            <span key={s.id} className="env-chip" title={`Status: ${s.status}`}>
              {s.name} ({s.version})
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

/** Collapsible long-form text field. Wide by default (spans the form grid),
 *  collapsed when first rendered. Summary shows the label + a short status
 *  hint so users can tell at a glance whether content exists. */
function ExpandableField({
  label,
  value,
  onChange,
  rows = 6,
}: {
  label: string
  value: string | null
  onChange: (next: string | null) => void
  rows?: number
}) {
  const trimmed = (value ?? '').trim()
  const hint = trimmed ? `${trimmed.length} chars` : 'empty'
  return (
    <details className="field field-wide expandable-field">
      <summary className="field-label expandable-summary">
        {label}
        <span className="meta" style={{ marginLeft: 8 }}>· {hint}</span>
      </summary>
      <textarea
        className="input textarea"
        rows={rows}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value || null)}
        style={{ marginTop: 6, width: '100%' }}
      />
    </details>
  )
}
