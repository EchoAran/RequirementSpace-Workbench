import { http } from './http';

export interface ScopeInfo {
  scope: string;
  title: string;
  description: string;
}

export interface OAuthProjectOption {
  projectId: string;
  name: string;
}

export interface AuthorizationRequestDetails {
  clientId: string;
  clientName: string;
  redirectUri: string;
  redirectHost: string;
  requestedScopes: ScopeInfo[];
  resource: string;
  state?: string | null;
  issuer: string;
  projects: OAuthProjectOption[];
  allowProjectCreation: boolean;
}

export interface AuthorizationDecisionRequest {
  clientId: string;
  redirectUri: string;
  responseType?: string;
  scope?: string;
  state?: string | null;
  codeChallenge: string;
  codeChallengeMethod?: string;
  resource?: string;
  decision: 'approve' | 'deny';
  grantedScopes?: string[];
  projectAccessMode?: 'all' | 'selected';
  projectIds?: string[];
}

export interface AuthorizationDecisionResponse {
  redirectTo: string;
  connectionId?: string | null;
  scopes?: string[];
  resource?: string | null;
}

export interface Connection {
  id: string;
  clientId: string;
  clientName: string;
  resource: string;
  scopes: ScopeInfo[];
  projectAccessMode: 'all' | 'selected';
  projectIds: string[];
  createdAt?: string | null;
  lastUsedAt?: string | null;
}

export interface ConnectionListResponse {
  connections: Connection[];
  revokeUrl: string;
}

export const oauthApi = {
  getAuthorizationRequest: (params: Record<string, string | undefined>) =>
    http.get<AuthorizationRequestDetails>('/oauth/authorization-request', params),

  decide: (payload: AuthorizationDecisionRequest) =>
    http.post<AuthorizationDecisionResponse>('/oauth/authorization-decision', payload),

  listConnections: () => http.get<ConnectionListResponse>('/oauth/connections'),

  revokeConnection: (connectionId: string) =>
    http.delete<{ status: string; connectionId: string }>(
      `/oauth/connections/${encodeURIComponent(connectionId)}`,
    ),
};
