/** Client for the support queue (/api/support-tickets) and customer
 *  notices (/api/notices). */
import { request, requestBlob } from './api'

export type TicketStatus = 'open' | 'pending' | 'resolved' | 'closed'
export type TicketPriority = 'low' | 'normal' | 'high' | 'urgent'

export const STATUS_LABEL: Record<TicketStatus, string> = {
  open: 'Waiting for support',
  pending: 'Waiting for customer',
  resolved: 'Resolved',
  closed: 'Closed',
}
export const PRIORITIES: TicketPriority[] = ['low', 'normal', 'high', 'urgent']
export const titleCase = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

export interface TicketComment {
  id: string
  kind: 'comment' | 'event'
  author_type: 'customer' | 'staff'
  author_name: string
  author_email: string
  body: string
  is_internal: boolean
  created_at: string
}

export interface TicketAttachment {
  id: string
  comment: string | null
  filename: string
  content_type: string
  size: number
  uploaded_by_type: 'customer' | 'staff'
  uploaded_by_name: string
  is_internal: boolean
  created_at: string
}

export interface Ticket {
  id: string
  key: string
  organization: string
  organization_name: string
  subject: string
  priority: TicketPriority
  status: TicketStatus
  status_label: string
  opened_by_type: 'customer' | 'staff'
  opened_by_name: string
  opened_by_email: string
  assignee_email: string
  /** The customer did something staff have not looked at yet. */
  unread: boolean
  /** Staff did something the customer has not looked at yet. */
  customer_unread: boolean
  created_at: string
  last_activity_at: string
  resolved_at: string | null
  closed_at: string | null
}

/** One email about the ticket: sent, or only recorded while sending is off. */
export interface TicketNotification {
  id: string
  audience: 'customer' | 'staff'
  reason: 'opened' | 'reply' | 'file' | 'status'
  email: string
  status: 'sent' | 'logged' | 'failed'
  detail: string
  created_at: string
}

export const NOTIFY_REASON: Record<TicketNotification['reason'], string> = {
  opened: 'Ticket opened',
  reply: 'Reply',
  file: 'File added',
  status: 'Status changed',
}

export interface TicketDetail extends Ticket {
  description: string
  comments: TicketComment[]
  attachments: TicketAttachment[]
  notifications: TicketNotification[]
}

export interface TicketSummary {
  by_status: Record<TicketStatus, number>
  unread: number
  urgent: number
  unassigned: number
}

export interface Notice {
  id: string
  organization: string
  organization_name: string
  title: string
  body: string
  severity: 'info' | 'warning' | 'critical'
  published_at: string
  expires_at: string | null
  created_by_email: string
  created_at: string
  is_active: boolean
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
})

export interface TicketFilters {
  status?: string
  organization?: string
  q?: string
  unread?: boolean
}

export function listTickets(f: TicketFilters = {}) {
  const qs = new URLSearchParams({ limit: '200' })
  if (f.status) qs.set('status', f.status)
  if (f.organization) qs.set('organization', f.organization)
  if (f.q) qs.set('q', f.q)
  if (f.unread) qs.set('unread', '1')
  return request<{ count: number; results: Ticket[] }>(`/support-tickets/?${qs}`)
}

export const getTicketSummary = () => request<TicketSummary>('/support-tickets/summary/')
export const getTicket = (id: string) => request<TicketDetail>(`/support-tickets/${id}/`)

export const createTicket = (body: {
  organization: string
  subject: string
  description: string
  priority: TicketPriority
}) => request<TicketDetail>('/support-tickets/', json('POST', body))

export const updateTicket = (
  id: string,
  patch: Partial<Pick<Ticket, 'status' | 'priority' | 'assignee_email' | 'subject'>>,
) => request<TicketDetail>(`/support-tickets/${id}/`, json('PATCH', patch))

export const addTicketComment = (
  id: string,
  body: { body: string; internal: boolean; status?: TicketStatus },
) => request<TicketDetail>(`/support-tickets/${id}/comments/`, json('POST', body))

export function uploadTicketFile(id: string, file: File, internal: boolean) {
  const form = new FormData()
  form.append('file', file)
  if (internal) form.append('internal', 'true')
  return request<TicketAttachment>(`/support-tickets/${id}/attachments/`, {
    method: 'POST',
    body: form,
  })
}

/** Fetch a file with the staff token and hand it to the browser to save. */
export async function downloadTicketFile(ticketId: string, a: TicketAttachment) {
  const blob = await requestBlob(
    `/support-tickets/${ticketId}/attachments/${a.id}/`,
    undefined,
    '*/*',
  )
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = a.filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

export const deleteTicket = (id: string) =>
  request<void>(`/support-tickets/${id}/`, json('DELETE'))

export const listNotices = (organization?: string) =>
  request<Notice[]>(`/notices/${organization ? `?organization=${organization}` : ''}`)

export const createNotice = (body: {
  organization: string
  title: string
  body: string
  severity: Notice['severity']
  expires_at: string | null
}) => request<Notice>('/notices/', json('POST', body))

export const deleteNotice = (id: string) => request<void>(`/notices/${id}/`, json('DELETE'))

export const fileSize = (bytes: number) =>
  bytes < 1024
    ? `${bytes} B`
    : bytes < 1024 * 1024
      ? `${(bytes / 1024).toFixed(0)} KB`
      : `${(bytes / 1024 / 1024).toFixed(1)} MB`

export const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '—'
