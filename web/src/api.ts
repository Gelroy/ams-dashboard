import type {
  Basket,
  EditableOrgFields,
  EditableServerFields,
  EditableUserFields,
  Environment,
  Organization,
  OrgDocument,
  OrgUser,
  Paginated,
  Server,
  ServerInstalledSoftwareEntry,
  Software,
  SoftwareRelease,
  SoftwareVersionStatus,
} from './types'

import { clearTokenAndRedirectToLogin, getToken, tryRefresh } from './auth'

const API_BASE = '/api'

// Paths exempt from the silent-refresh / 401-redirect dance: the auth flow
// endpoints themselves. A 401 from /auth/login means "bad credentials" and
// should surface to the caller, not redirect to a page they're already on.
const AUTH_PATHS = new Set(['/auth/login', '/auth/challenge', '/auth/refresh'])

function buildHeaders(init: RequestInit | undefined, token: string | null): HeadersInit {
  // A file upload must let the browser write its own multipart Content-Type.
  const isForm = typeof FormData !== 'undefined' && init?.body instanceof FormData
  return {
    ...(isForm ? {} : { 'Content-Type': 'application/json' }),
    Accept: 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(init?.headers ?? {}),
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let r = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: buildHeaders(init, getToken()),
  })

  // Silent refresh: on a 401 to a non-auth endpoint, try minting a new
  // id_token from the refresh_token and retry the original call. If the
  // refresh succeeds the user never sees an interruption; if it fails (no
  // refresh token, Cognito rejected it, etc.) we fall through to the
  // login bounce.
  if (r.status === 401 && !AUTH_PATHS.has(path)) {
    const newToken = await tryRefresh()
    if (newToken) {
      r = await fetch(`${API_BASE}${path}`, {
        ...init,
        headers: buildHeaders(init, newToken),
      })
    }
    if (r.status === 401) {
      clearTokenAndRedirectToLogin()
      throw new Error('Unauthorized')
    }
  }

  if (!r.ok) {
    let detail = ''
    try {
      detail = ` — ${await r.text()}`
    } catch {
      // ignore
    }
    throw new Error(`HTTP ${r.status} ${r.statusText}${detail}`)
  }
  // 204 No Content (typical for DELETE) has no JSON body; calling r.json()
  // would throw "Unexpected end of JSON input". Return undefined so callers
  // that type T as void get something sensible.
  if (r.status === 204) {
    return undefined as T
  }
  return r.json() as Promise<T>
}

/** Like request(), for endpoints that answer with a file (report PDFs).
 *  Goes through the same bearer token + silent-refresh path, so a PDF is
 *  never fetched by a plain link the browser could open without auth. */
export async function requestBlob(
  path: string,
  init?: RequestInit,
  accept = 'application/pdf',
): Promise<Blob> {
  const call = (token: string | null) =>
    fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { ...buildHeaders(init, token), Accept: accept },
    })
  let r = await call(getToken())
  if (r.status === 401) {
    const newToken = await tryRefresh()
    if (newToken) r = await call(newToken)
    if (r.status === 401) {
      clearTokenAndRedirectToLogin()
      throw new Error('Unauthorized')
    }
  }
  if (!r.ok) {
    let detail = ''
    try {
      detail = ` — ${await r.text()}`
    } catch {
      // ignore
    }
    throw new Error(`HTTP ${r.status} ${r.statusText}${detail}`)
  }
  return r.blob()
}

// ── Auth endpoints — exposed for the LoginPage / NewPasswordPage. ─────
export interface LoginSuccess {
  id_token: string
  access_token: string
  refresh_token?: string
  expires_in?: number
  token_type?: string
}

export interface NewPasswordChallenge {
  challenge: 'NEW_PASSWORD_REQUIRED'
  session: string
  username: string
}

export type LoginResponse = LoginSuccess | NewPasswordChallenge

export function isNewPasswordChallenge(r: LoginResponse): r is NewPasswordChallenge {
  return (r as NewPasswordChallenge).challenge === 'NEW_PASSWORD_REQUIRED'
}

export async function login(username: string, password: string): Promise<LoginResponse> {
  return request<LoginResponse>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

export async function respondToNewPassword(
  session: string,
  username: string,
  newPassword: string,
): Promise<LoginSuccess> {
  return request<LoginSuccess>('/auth/challenge', {
    method: 'POST',
    body: JSON.stringify({ session, username, new_password: newPassword }),
  })
}

// In-app role gate — the SPA renders a "read-only" banner when is_admin is
// false. Write controls still attempt their PATCH/POST/DELETE; the backend
// is the source of truth and returns 403 for non-admins.
export interface MeResponse {
  username: string | null
  email: string | null
  groups: string[]
  is_admin: boolean
}

export function getMe(): Promise<MeResponse> {
  return request<MeResponse>('/me/')
}

export interface ListOrganizationsParams {
  q?: string
  ams_level?: string
  has_ams_level?: boolean
  limit?: number
  offset?: number
}

export function listOrganizations(
  params: ListOrganizationsParams = {},
): Promise<Paginated<Organization>> {
  const qs = new URLSearchParams()
  if (params.q) qs.set('q', params.q)
  if (params.ams_level) qs.set('ams_level', params.ams_level)
  if (params.has_ams_level) qs.set('has_ams_level', 'true')
  if (params.limit != null) qs.set('limit', String(params.limit))
  if (params.offset != null) qs.set('offset', String(params.offset))
  const tail = qs.toString() ? `?${qs.toString()}` : ''
  return request<Paginated<Organization>>(`/organizations/${tail}`)
}

export function getOrganization(id: string): Promise<Organization> {
  return request<Organization>(`/organizations/${id}/`)
}

export function updateOrganization(
  id: string,
  patch: Partial<EditableOrgFields>,
): Promise<Organization> {
  return request<Organization>(`/organizations/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function listOrgUsers(orgId: string): Promise<Paginated<OrgUser>> {
  return request<Paginated<OrgUser>>(`/organizations/${orgId}/users/`)
}

// Per-customer document links
export function createOrgDocument(
  orgId: string,
  payload: { description: string; url: string; position?: number },
): Promise<OrgDocument> {
  return request<OrgDocument>(`/organizations/${orgId}/documents/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateOrgDocument(
  orgId: string,
  documentId: string,
  patch: Partial<Pick<OrgDocument, 'description' | 'url' | 'position'>>,
): Promise<OrgDocument> {
  return request<OrgDocument>(`/organizations/${orgId}/documents/${documentId}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deleteOrgDocument(orgId: string, documentId: string): Promise<void> {
  return request<void>(`/organizations/${orgId}/documents/${documentId}/`, { method: 'DELETE' })
}

export function updateOrgUser(
  orgId: string,
  userId: string,
  patch: Partial<EditableUserFields>,
): Promise<OrgUser> {
  return request<OrgUser>(`/organizations/${orgId}/users/${userId}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

// Customer Portal access for one user. Admin-only on the backend; the
// business rules (email required, no staff domains, one customer per
// email) are enforced there and come back as {detail} with a 4xx.
export type PortalUserAction = 'invite' | 'resend' | 'disable' | 'enable'

export function portalUserAction(
  orgId: string,
  userId: string,
  action: PortalUserAction,
): Promise<OrgUser> {
  return request<OrgUser>(`/organizations/${orgId}/users/${userId}/portal-${action}/`, {
    method: 'POST',
  })
}

/** request() throws `HTTP 409 Conflict — {"detail":"…"}`. Pull out the
 *  human-readable detail when there is one. */
export function apiErrorDetail(e: unknown): string {
  const message = e instanceof Error ? e.message : String(e)
  const jsonStart = message.indexOf('{')
  if (jsonStart >= 0) {
    try {
      const body = JSON.parse(message.slice(jsonStart)) as { detail?: unknown }
      if (typeof body.detail === 'string') return body.detail
    } catch {
      // not JSON — fall through
    }
  }
  return message
}

// Environments are non-paginated.
export function listEnvironments(orgId: string): Promise<Environment[]> {
  return request<Environment[]>(`/organizations/${orgId}/environments/`)
}

export function createEnvironment(orgId: string, name: string, position: number): Promise<Environment> {
  return request<Environment>(`/organizations/${orgId}/environments/`, {
    method: 'POST',
    body: JSON.stringify({ name, position }),
  })
}

export function deleteEnvironment(orgId: string, envId: string): Promise<void> {
  return request<void>(`/organizations/${orgId}/environments/${envId}/`, { method: 'DELETE' })
}

export function listServers(orgId: string): Promise<Server[]> {
  return request<Server[]>(`/organizations/${orgId}/servers/`)
}

export function createServer(
  orgId: string,
  payload: { environment: string; name: string; cert_expires_on?: string | null; notes?: string | null },
): Promise<Server> {
  return request<Server>(`/organizations/${orgId}/servers/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateServer(
  orgId: string,
  serverId: string,
  patch: Partial<EditableServerFields>,
): Promise<Server> {
  return request<Server>(`/organizations/${orgId}/servers/${serverId}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deleteServer(orgId: string, serverId: string): Promise<void> {
  return request<void>(`/organizations/${orgId}/servers/${serverId}/`, { method: 'DELETE' })
}

export function copyServerToEnvPeers(
  orgId: string,
  serverId: string,
): Promise<{ updated: number }> {
  return request<{ updated: number }>(
    `/organizations/${orgId}/servers/${serverId}/copy-to-env/`,
    { method: 'POST' },
  )
}

// Software catalog. /api/software/ returns the full nested tree.
export function listSoftware(): Promise<Software[]> {
  return request<Software[]>(`/software/`)
}

export function createSoftware(payload: {
  name: string
  version: string
  status?: SoftwareVersionStatus
  description?: string | null
}): Promise<Software> {
  return request<Software>(`/software/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateSoftware(
  id: string,
  patch: Partial<Pick<Software, 'name' | 'version' | 'status' | 'description'>>,
): Promise<Software> {
  return request<Software>(`/software/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deleteSoftware(id: string): Promise<void> {
  return request<void>(`/software/${id}/`, { method: 'DELETE' })
}

// Releases are direct children of Software now — no more /versions/ segment.
export function createRelease(
  softwareId: string,
  payload: {
    release_name: string
    released_on?: string | null
    status?: SoftwareVersionStatus
    position?: number
  },
): Promise<SoftwareRelease> {
  return request<SoftwareRelease>(
    `/software/${softwareId}/releases/`,
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

export function updateRelease(
  softwareId: string,
  releaseId: string,
  patch: Partial<Pick<SoftwareRelease, 'release_name' | 'released_on' | 'status' | 'position'>>,
): Promise<SoftwareRelease> {
  return request<SoftwareRelease>(
    `/software/${softwareId}/releases/${releaseId}/`,
    { method: 'PATCH', body: JSON.stringify(patch) },
  )
}

export function deleteRelease(softwareId: string, releaseId: string): Promise<void> {
  return request<void>(`/software/${softwareId}/releases/${releaseId}/`, { method: 'DELETE' })
}

// Baskets
export function listBaskets(): Promise<Basket[]> {
  return request<Basket[]>(`/baskets/`)
}

export function createBasket(name: string, description?: string): Promise<Basket> {
  return request<Basket>(`/baskets/`, {
    method: 'POST',
    body: JSON.stringify({ name, description: description ?? null }),
  })
}

export function updateBasket(
  id: string,
  patch: Partial<Pick<Basket, 'name' | 'description'>>,
): Promise<Basket> {
  return request<Basket>(`/baskets/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deleteBasket(id: string): Promise<void> {
  return request<void>(`/baskets/${id}/`, { method: 'DELETE' })
}

export function addBasketSoftware(
  basketId: string,
  payload: { software: string },
): Promise<unknown> {
  return request(`/baskets/${basketId}/software/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// No updateBasketSoftware after the SoftwareVersion squash — a basket pin
// is now just (basket, software) with no version dropdown to edit. To change
// the version, swap the pinned Software (DELETE + POST).

export function removeBasketSoftware(basketId: string, softwareId: string): Promise<void> {
  return request<void>(`/baskets/${basketId}/software/${softwareId}/`, { method: 'DELETE' })
}

// Per-server basket assignment
export function getServerBaskets(orgId: string, serverId: string): Promise<{ basket_ids: string[] }> {
  return request<{ basket_ids: string[] }>(
    `/organizations/${orgId}/servers/${serverId}/baskets/`,
  )
}

export function setServerBaskets(
  orgId: string,
  serverId: string,
  basketIds: string[],
): Promise<{ basket_ids: string[] }> {
  return request<{ basket_ids: string[] }>(
    `/organizations/${orgId}/servers/${serverId}/baskets/`,
    { method: 'PUT', body: JSON.stringify({ basket_ids: basketIds }) },
  )
}

// Per-server installed software
export function listInstalledSoftware(
  orgId: string,
  serverId: string,
): Promise<ServerInstalledSoftwareEntry[]> {
  return request<ServerInstalledSoftwareEntry[]>(
    `/organizations/${orgId}/servers/${serverId}/installed/`,
  )
}

export function addInstalledSoftware(
  orgId: string,
  serverId: string,
  payload: { software: string; software_release?: string | null },
): Promise<ServerInstalledSoftwareEntry> {
  return request<ServerInstalledSoftwareEntry>(
    `/organizations/${orgId}/servers/${serverId}/installed/`,
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

export function updateInstalledSoftware(
  orgId: string,
  serverId: string,
  id: string,
  patch: { software_release?: string | null; functionally_latest?: boolean },
): Promise<ServerInstalledSoftwareEntry> {
  return request<ServerInstalledSoftwareEntry>(
    `/organizations/${orgId}/servers/${serverId}/installed/${id}/`,
    { method: 'PATCH', body: JSON.stringify(patch) },
  )
}

export function removeInstalledSoftware(
  orgId: string,
  serverId: string,
  id: string,
): Promise<void> {
  return request<void>(`/organizations/${orgId}/servers/${serverId}/installed/${id}/`, { method: 'DELETE' })
}

export function copyInstalledSoftwareFrom(
  orgId: string,
  destServerId: string,
  sourceServerId: string,
): Promise<ServerInstalledSoftwareEntry[]> {
  return request<ServerInstalledSoftwareEntry[]>(
    `/organizations/${orgId}/servers/${destServerId}/installed/copy-from/`,
    { method: 'POST', body: JSON.stringify({ source_server_id: sourceServerId }) },
  )
}

// Patch Groups
export function listPatchGroups(): Promise<import('./types').PatchGroup[]> {
  return request(`/patch-groups/`)
}

export function createPatchGroup(name: string): Promise<import('./types').PatchGroup> {
  return request(`/patch-groups/`, {
    method: 'POST',
    body: JSON.stringify({ name }),
  })
}

export function updatePatchGroup(
  id: string,
  patch: { name?: string; software_ids?: string[] },
): Promise<import('./types').PatchGroup> {
  return request(`/patch-groups/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deletePatchGroup(id: string): Promise<void> {
  return request<void>(`/patch-groups/${id}/`, { method: 'DELETE' })
}

export function createPatchGroupStep(
  groupId: string,
  payload: {
    step_num: number
    description: string
    est_time?: string | null
    per_server?: boolean
    not_timed?: boolean
  },
): Promise<import('./types').PatchGroupStep> {
  return request(`/patch-groups/${groupId}/steps/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updatePatchGroupStep(
  groupId: string,
  stepId: string,
  patch: Partial<
    Pick<
      import('./types').PatchGroupStep,
      'description' | 'est_time' | 'per_server' | 'step_num' | 'not_timed'
    >
  >,
): Promise<import('./types').PatchGroupStep> {
  return request(`/patch-groups/${groupId}/steps/${stepId}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deletePatchGroupStep(groupId: string, stepId: string): Promise<void> {
  return request<void>(`/patch-groups/${groupId}/steps/${stepId}/`, { method: 'DELETE' })
}

// Patch Plans
export function listPatchPlans(): Promise<import('./types').PatchPlan[]> {
  return request(`/patch-plans/`)
}

export function createPatchPlan(name: string): Promise<import('./types').PatchPlan> {
  return request(`/patch-plans/`, {
    method: 'POST',
    body: JSON.stringify({ name }),
  })
}

export function updatePatchPlan(
  id: string,
  patch: { name?: string; software_ids?: string[] },
): Promise<import('./types').PatchPlan> {
  return request(`/patch-plans/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deletePatchPlan(id: string): Promise<void> {
  return request<void>(`/patch-plans/${id}/`, { method: 'DELETE' })
}

// One-shot import: copies the group's steps onto the end of the plan's
// step list and unions the group's softwares into the plan's software list.
// The group is forgotten by the plan after this call (no persistent link).
export function importGroupIntoPlan(
  planId: string,
  groupId: string,
): Promise<import('./types').PatchPlan> {
  return request(`/patch-plans/${planId}/import-group/`, {
    method: 'POST',
    body: JSON.stringify({ patch_group: groupId }),
  })
}

// Plan-owned step CRUD. Replaces the old "add/remove group" flow.
export function createPatchPlanStep(
  planId: string,
  payload: {
    step_num: number
    description: string
    est_time?: string | null
    per_server?: boolean
    not_timed?: boolean
  },
): Promise<import('./types').PatchPlanStep> {
  return request(`/patch-plans/${planId}/steps/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updatePatchPlanStep(
  planId: string,
  stepId: string,
  patch: Partial<
    Pick<
      import('./types').PatchPlanStep,
      'description' | 'est_time' | 'per_server' | 'step_num' | 'not_timed'
    >
  >,
): Promise<import('./types').PatchPlanStep> {
  return request(`/patch-plans/${planId}/steps/${stepId}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deletePatchPlanStep(planId: string, stepId: string): Promise<void> {
  return request<void>(`/patch-plans/${planId}/steps/${stepId}/`, { method: 'DELETE' })
}

// Patch Executions
export function listPatchExecutions(
  status: 'active' | 'completed' | 'aborted' | 'all' = 'active',
): Promise<import('./types').PatchExecution[]> {
  const qs = status === 'all' ? '' : `?status=${status}`
  return request(`/patch-executions/${qs}`)
}

export function createPatchExecution(payload: {
  organization: string
  environment: string
  patch_plan?: string | null
  planned_date?: string | null
}): Promise<import('./types').PatchExecution> {
  return request(`/patch-executions/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// Manual trigger — walks AMS-contracted customers, finds stale
// (server, software) pairs, and creates Executions per (env, plan).
// Returns a result list the SPA renders as a summary banner.
export function checkForNeededExecutions(): Promise<{
  results: import('./types').PatchExecutionCheckResult[]
}> {
  return request(`/patch-executions/check/`, { method: 'POST' })
}

export function updatePatchExecution(
  id: string,
  patch: { planned_date?: string | null },
): Promise<import('./types').PatchExecution> {
  return request(`/patch-executions/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function markStepDone(
  executionId: string,
  stepId: string,
): Promise<{ finalized: boolean; execution: import('./types').PatchExecution }> {
  return request(`/patch-executions/${executionId}/steps/${stepId}/done/`, { method: 'POST' })
}

export function abortPatchExecution(
  executionId: string,
  notes: string,
): Promise<import('./types').PatchExecution> {
  return request(`/patch-executions/${executionId}/abort/`, {
    method: 'POST',
    body: JSON.stringify({ notes }),
  })
}

export function resetPatchExecution(
  executionId: string,
): Promise<import('./types').PatchExecution> {
  return request(`/patch-executions/${executionId}/reset/`, { method: 'POST' })
}

export function deletePatchExecution(executionId: string): Promise<void> {
  return request<void>(`/patch-executions/${executionId}/`, { method: 'DELETE' })
}

export function setStepElapsed(
  executionId: string,
  stepId: string,
  totalTime: string | null,
): Promise<import('./types').PatchExecution> {
  return request(`/patch-executions/${executionId}/steps/${stepId}/elapsed/`, {
    method: 'PATCH',
    body: JSON.stringify({ total_time: totalTime }),
  })
}

// Patch History
export function listPatchHistory(filter?: {
  organization?: string
  environment?: string
}): Promise<import('./types').PatchHistoryEntry[]> {
  const qs = new URLSearchParams()
  if (filter?.organization) qs.set('organization', filter.organization)
  if (filter?.environment) qs.set('environment', filter.environment)
  const tail = qs.toString() ? `?${qs.toString()}` : ''
  return request(`/patch-history/${tail}`)
}

// Analytics
export function listAnalyticDefinitions(): Promise<import('./types').AnalyticDefinition[]> {
  return request(`/analytic-definitions/`)
}

export function createAnalyticDefinition(payload: {
  name: string
  frequency: import('./types').AnalyticFrequency
  scope?: import('./types').AnalyticScope
}): Promise<import('./types').AnalyticDefinition> {
  return request(`/analytic-definitions/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateAnalyticDefinition(
  id: string,
  patch: Partial<{
    name: string
    frequency: import('./types').AnalyticFrequency
    scope: import('./types').AnalyticScope
  }>,
): Promise<import('./types').AnalyticDefinition> {
  return request(`/analytic-definitions/${id}/`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export function deleteAnalyticDefinition(id: string): Promise<void> {
  return request<void>(`/analytic-definitions/${id}/`, { method: 'DELETE' })
}

export function listCustomerAnalytics(
  organizationId: string,
): Promise<import('./types').CustomerAnalytic[]> {
  return request(`/customer-analytics/?organization=${organizationId}`)
}

export function createCustomerAnalytic(payload: {
  organization: string
  environment: string
  analytic_definition: string
  server?: string | null
}): Promise<import('./types').CustomerAnalytic> {
  return request(`/customer-analytics/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function deleteCustomerAnalytic(id: string): Promise<void> {
  return request<void>(`/customer-analytics/${id}/`, { method: 'DELETE' })
}

export function recordAnalyticHistory(
  customerAnalyticId: string,
  payload: { value?: number | string | null; description?: string | null },
): Promise<import('./types').CustomerAnalyticHistoryEntry> {
  return request(`/customer-analytics/${customerAnalyticId}/history/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function deleteAnalyticHistory(
  customerAnalyticId: string,
  historyId: string,
): Promise<void> {
  return request<void>(`/customer-analytics/${customerAnalyticId}/history/${historyId}/`, { method: 'DELETE' })
}

// Staff
export function listStaff(): Promise<import('./types').Staff[]> {
  return request(`/staff/`)
}

export function createStaff(payload: {
  name: string
  email?: string | null
  phone?: string | null
}): Promise<import('./types').Staff> {
  return request(`/staff/`, { method: 'POST', body: JSON.stringify(payload) })
}

export function updateStaff(
  id: string,
  patch: Partial<Pick<import('./types').Staff, 'name' | 'email' | 'phone' | 'cognito_sub'>>,
): Promise<import('./types').Staff> {
  return request(`/staff/${id}/`, { method: 'PATCH', body: JSON.stringify(patch) })
}

export function deleteStaff(id: string): Promise<void> {
  return request<void>(`/staff/${id}/`, { method: 'DELETE' })
}

export function setStaffSmeOrganizations(
  id: string,
  organizationIds: string[],
): Promise<import('./types').Staff> {
  return request(`/staff/${id}/sme-organizations/`, {
    method: 'PUT',
    body: JSON.stringify({ organization_ids: organizationIds }),
  })
}

// Activities
export function listActivities(
  status?: import('./types').ActivityStatus | 'all',
): Promise<import('./types').Activity[]> {
  const tail = status && status !== 'all' ? `?status=${status}` : ''
  return request(`/activities/${tail}`)
}

export function createActivity(payload: {
  name: string
  scheduled_at: string
  organization?: string | null
  assigned_staff?: string | null
  type?: import('./types').ActivityType
  priority?: import('./types').ActivityPriority
  duration?: string | null
  notes?: string | null
}): Promise<import('./types').Activity> {
  return request(`/activities/`, { method: 'POST', body: JSON.stringify(payload) })
}

export function updateActivity(
  id: string,
  patch: Partial<{
    name: string
    scheduled_at: string
    organization: string | null
    assigned_staff: string | null
    type: import('./types').ActivityType
    priority: import('./types').ActivityPriority
    duration: string | null
    notes: string | null
  }>,
): Promise<import('./types').Activity> {
  return request(`/activities/${id}/`, { method: 'PATCH', body: JSON.stringify(patch) })
}

export function deleteActivity(id: string): Promise<void> {
  return request<void>(`/activities/${id}/`, { method: 'DELETE' })
}

export function completeActivity(id: string): Promise<import('./types').Activity> {
  return request(`/activities/${id}/complete/`, { method: 'POST' })
}

// Critical calendar
export function getCriticalCalendar(weeks = 6): Promise<import('./types').CriticalCalendar> {
  return request(`/critical/?weeks=${weeks}`)
}
