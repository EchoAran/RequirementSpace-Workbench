import { describe, expect, it, vi } from 'vitest';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import { screen } from '@testing-library/react';
import { renderWithEffects as render } from './renderWithEffects';
import i18n from '@/i18n';
import { LeftNav } from '@/components/layout/LeftNav';
import { useWorkspaceStore } from '@/store/useWorkspaceStore';
import {
  getPreviewReadiness,
  getStageAnalysisMessage,
  getStageStatusLabel,
} from '@/core/stageProgressText';

vi.mock('@/lib/api', () => ({
  workspaceApi: {
    getLatestPrototypePreview: vi.fn().mockResolvedValue({ status: 'idle' }),
  },
}));

describe('stage progress presentation follows backend authority', () => {
  it('shows locked stages with real content without changing the locked status code', async () => {
    await i18n.changeLanguage('zh-CN');
    const label = getStageStatusLabel(
      { statusCode: 'locked', hasContent: true, statusLabel: 'stageProgress.status.locked' },
      i18n.t,
    );
    expect(label).toBe('已锁定，已有内容');
    expect(getStageStatusLabel({ statusCode: 'locked', hasContent: false }, i18n.t)).toBe('尚未解锁');
  });

  it('uses backend preview fields instead of object counts or stage content completeness', () => {
    const passedWhatOnly = getPreviewReadiness({
      previewReady: false,
      previewUnreadyStages: ['how', 'scope'],
      stages: [
        { stage: 'what', statusCode: 'ready_to_advance', contentComplete: true, unlocked: true },
        { stage: 'how', statusCode: 'in_progress', contentComplete: true, unlocked: true },
        { stage: 'scope', statusCode: 'in_progress', contentComplete: false, unlocked: true },
      ],
    });
    expect(passedWhatOnly.ready).toBe(false);
    expect(passedWhatOnly.stageReady('what')).toBe(true);
    expect(passedWhatOnly.stageReady('how')).toBe(false);
    expect(passedWhatOnly.stageReady('scope')).toBe(false);

    const ready = getPreviewReadiness({
      previewReady: true,
      previewUnreadyStages: [],
      stages: [],
    });
    expect(ready.ready).toBe(true);
    expect(ready.stageReady('what')).toBe(true);
    expect(ready.stageReady('how')).toBe(true);
    expect(ready.stageReady('scope')).toBe(true);
  });

  it('does not infer preview readiness when the authoritative field is absent', () => {
    const missing = getPreviewReadiness(null);
    expect(missing.ready).toBe(false);
    expect(missing.unreadyStages).toEqual(['what', 'how', 'scope']);
    expect(missing.stageReady('what')).toBe(false);
  });

  it('renders running and failed analysis status explicitly', async () => {
    await i18n.changeLanguage('zh-CN');
    expect(getStageAnalysisMessage({
      analysisStatus: { status: 'failed', message: 'stageProgress.analysis.kano_failed' },
    }, i18n.t)).toBe('Kano 分析失败，请重试或重置后重新生成。');
    expect(getStageAnalysisMessage({
      analysisStatus: { status: 'running', message: 'stageProgress.analysis.kano_generating' },
    }, i18n.t)).toBe('Kano 分析正在生成，请稍候。');
    expect(getStageAnalysisMessage({
      analysisStatus: { status: 'idle' },
    }, i18n.t)).toBe('');
  });
});

describe('LeftNav stage presentation uses backend stage progress', () => {
  it('does not derive preview completion from object counts', async () => {
    await i18n.changeLanguage('zh-CN');
    const completeLookingIR = {
      projectId: 'project-1',
      actors: [{ actorId: 1 }],
      features: [{ featureId: 1, scope: { scopeStatus: 'current' } }],
      flows: [{ flowId: 1 }],
      businessObjects: [{ businessObjectId: 1 }],
    };
    useWorkspaceStore.setState({
      ir: completeLookingIR as any,
      branchRef: 'task-1',
      findingsByView: { issues: [], next_action: [], gate: [], health: [] } as any,
      stageProgress: {
        previewReady: false,
        previewUnreadyStages: ['how', 'scope'],
        stages: [
          { stage: 'what', unlocked: true, statusCode: 'ready', statusLabel: 'stageProgress.status.ready', failedChecks: [], blockingFindings: [] },
          { stage: 'how', unlocked: true, statusCode: 'in_progress', statusLabel: 'stageProgress.status.in_progress', failedChecks: [], blockingFindings: [] },
          { stage: 'scope', unlocked: true, statusCode: 'in_progress', statusLabel: 'stageProgress.status.in_progress', failedChecks: [], blockingFindings: [] },
        ],
      } as any,
    });
    await render(React.createElement(MemoryRouter, null, React.createElement(LeftNav)));
    expect(screen.getByText('影子预览')).toBeTruthy();
    expect(screen.queryByText('方案预览')).toBeNull();
  });

  it('shows locked-with-content label from backend hasContent', async () => {
    await i18n.changeLanguage('zh-CN');
    useWorkspaceStore.setState({
      ir: { projectId: 'project-1', actors: [], features: [], flows: [], businessObjects: [] } as any,
      branchRef: 'task-1',
      findingsByView: { issues: [], next_action: [], gate: [], health: [] } as any,
      stageProgress: {
        previewReady: false,
        previewUnreadyStages: ['what', 'how', 'scope'],
        stages: [
          { stage: 'what', unlocked: true, statusCode: 'unlocked_not_started', hasContent: false, statusLabel: 'stageProgress.status.unlocked_not_started', failedChecks: [], blockingFindings: [] },
          { stage: 'how', unlocked: true, statusCode: 'unlocked_not_started', hasContent: false, statusLabel: 'stageProgress.status.unlocked_not_started', failedChecks: [], blockingFindings: [] },
          { stage: 'scope', unlocked: false, statusCode: 'locked', hasContent: true, statusLabel: 'stageProgress.status.locked_with_content', failedChecks: [], blockingFindings: [] },
        ],
      } as any,
    });
    await render(React.createElement(MemoryRouter, null, React.createElement(LeftNav)));
    expect(screen.getByText('已锁定，已有内容')).toBeTruthy();
  });
});
