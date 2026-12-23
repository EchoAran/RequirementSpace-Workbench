// @vitest-environment happy-dom
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import React from 'react';
import { OAuthConsent } from '../pages/OAuthConsent';
import { Connections } from '../pages/Connections';
import { oauthApi, AuthorizationRequestDetails, Connection } from '../lib/oauthApi';

vi.mock('../lib/oauthApi', () => ({
  oauthApi: {
    getAuthorizationRequest: vi.fn(),
    decide: vi.fn(),
    listConnections: vi.fn(),
    revokeConnection: vi.fn(),
  },
}));

const details: AuthorizationRequestDetails = {
  clientId: 'rs_client',
  clientName: 'Codex Test',
  redirectUri: 'http://127.0.0.1:8765/callback',
  redirectHost: '127.0.0.1:8765',
  requestedScopes: [
    {
      scope: 'projects:read',
      title: '读取项目',
      description: '读取项目详情',
    },
    {
      scope: 'requirements:write',
      title: '编辑需求',
      description: '写入需求对象',
    },
  ],
  resource: 'http://127.0.0.1:8000/api',
  state: 'state-1',
  issuer: 'http://127.0.0.1:8000',
  projects: [
    { projectId: 'project-a', name: '项目 A' },
    { projectId: 'project-b', name: '项目 B' },
  ],
  allowProjectCreation: true,
};

const connection: Connection = {
  id: 'conn_1',
  clientId: 'rs_client',
  clientName: 'Codex Test',
  resource: 'http://127.0.0.1:8000/api',
  scopes: [{ scope: 'projects:read', title: '读取项目', description: '读取项目详情' }],
  projectAccessMode: 'selected',
  projectIds: ['project-a'],
  createdAt: '2026-12-02T10:00:00+08:00',
  lastUsedAt: '2026-12-02T11:00:00+08:00',
};

function renderConsent() {
  return render(
    <MemoryRouter
      initialEntries={[
        '/oauth/consent?client_id=rs_client&redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Fcallback&response_type=code&scope=projects%3Aread+requirements%3Awrite&state=state-1&code_challenge=abc&code_challenge_method=S256&resource=http%3A%2F%2F127.0.0.1%3A8000%2Fapi',
      ]}
    >
      <OAuthConsent />
    </MemoryRouter>,
  );
}

describe('OAuthConsent', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(oauthApi.getAuthorizationRequest).mockResolvedValue(details);
  });

  it('shows client, scopes and project restriction options', async () => {
    renderConsent();
    await waitFor(() => expect(screen.getByText('Codex Test')).toBeDefined());
    expect(screen.getByText('读取项目')).toBeDefined();
    expect(screen.getByText('编辑需求')).toBeDefined();
    expect(screen.getByText('仅指定项目')).toBeDefined();
    expect(screen.getByText(/本次请求包含创建项目权限/)).toBeDefined();
  });

  it('submits narrowed scopes and selected projects', async () => {
    const assign = vi.fn();
    vi.spyOn(window.location, 'assign').mockImplementation(assign);
    vi.mocked(oauthApi.decide).mockResolvedValue({
      redirectTo: 'http://127.0.0.1:8765/callback?code=abc&state=state-1',
    });
    renderConsent();
    await waitFor(() => expect(screen.getByText('Codex Test')).toBeDefined());

    const checkboxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
    // 取消第二项 scope。
    fireEvent.click(checkboxes[1]);

    fireEvent.click(screen.getByText('仅指定项目'));
    fireEvent.click(screen.getByText('项目 A'));
    fireEvent.click(screen.getByText('允许连接'));

    await waitFor(() => expect(oauthApi.decide).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(oauthApi.decide).mock.calls[0][0];
    expect(payload.decision).toBe('approve');
    expect(payload.grantedScopes).toEqual(['projects:read']);
    expect(payload.projectAccessMode).toBe('selected');
    expect(payload.projectIds).toEqual(['project-a']);
    expect(assign).toHaveBeenCalledWith(
      'http://127.0.0.1:8765/callback?code=abc&state=state-1',
    );
  });

  it('shows invalid state without request details', async () => {
    vi.mocked(oauthApi.getAuthorizationRequest).mockRejectedValue(
      new Error('invalid_request'),
    );
    render(
      <MemoryRouter initialEntries={['/oauth/consent?client_id=rs_client']}>
        <OAuthConsent />
      </MemoryRouter>,
    );
    await waitFor(() =>
      expect(screen.getByText('无法处理授权请求')).toBeDefined(),
    );
  });
});

describe('Connections', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('lists delegated connections and revokes one', async () => {
    vi.mocked(oauthApi.listConnections).mockResolvedValue({
      connections: [connection],
      revokeUrl: '/api/oauth/connections',
    });
    vi.mocked(oauthApi.revokeConnection).mockResolvedValue({
      status: 'revoked',
      connectionId: connection.id,
    });
    (window as any).confirm = vi.fn(() => true);

    render(
      <MemoryRouter initialEntries={['/connections']}>
        <Connections />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('Codex Test')).toBeDefined());
    expect(screen.getByText('读取项目')).toBeDefined();
    expect(screen.getByText(/指定项目/)).toBeDefined();

    fireEvent.click(screen.getByText('撤销连接'));
    await waitFor(() =>
      expect(oauthApi.revokeConnection).toHaveBeenCalledWith('conn_1'),
    );
    await waitFor(() => expect(screen.getByText('还没有委托连接。')).toBeDefined());
  });

  it('shows empty state when no connections exist', async () => {
    vi.mocked(oauthApi.listConnections).mockResolvedValue({
      connections: [],
      revokeUrl: '/api/oauth/connections',
    });
    render(
      <MemoryRouter initialEntries={['/connections']}>
        <Connections />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByText('还没有委托连接。')).toBeDefined());
    expect(screen.getByText(/当你在 Agent 客户端完成授权后/)).toBeDefined();
  });
});
