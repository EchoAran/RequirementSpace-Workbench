import type { TFunction } from 'i18next';

export function getStageStatusLabel(item: any, t: TFunction): string {
  if (item?.statusCode === 'locked' && item?.hasContent) {
    const lockedWithContent = t('stageProgress.status.locked_with_content');
    if (lockedWithContent !== 'stageProgress.status.locked_with_content') return lockedWithContent;
  }
  const key = `stageProgress.status.${item?.statusCode || 'in_progress'}`;
  const value = t(key);
  return value === key ? item?.statusLabel || '' : value;
}

export function getPreviewReadiness(stageProgress: any): {
  ready: boolean;
  unreadyStages: Array<'what' | 'how' | 'scope'>;
  stageReady: (stage: 'what' | 'how' | 'scope') => boolean;
} {
  const unreadyStages = Array.isArray(stageProgress?.previewUnreadyStages)
    ? stageProgress.previewUnreadyStages
    : Array.isArray(stageProgress?.preview_unready_stages)
      ? stageProgress.preview_unready_stages
      : ['what', 'how', 'scope'];
  const ready = stageProgress?.previewReady === true
    || stageProgress?.preview_ready === true;
  return {
    ready,
    unreadyStages,
    stageReady: (stage) => !unreadyStages.includes(stage),
  };
}

export function getStageCheckMessage(check: any, t: TFunction): string {
  if (!check) return '';
  const key = `stageProgress.checks.${check.code}`;
  const value = t(key);
  return value === key ? check.message || '' : value;
}

export function getStageNextActionLabel(action: any, t: TFunction): string {
  if (!action) return '';
  const kind = action.kind === 'stage_transition' ? 'request_transition' : action.kind || 'none';
  const key = `stageProgress.actions.${kind}`;
  const value = t(key);
  return value === key ? action.label || '' : value;
}

export function getStageAnalysisMessage(item: any, t: TFunction): string {
  const analysis = item?.analysisStatus;
  if (!analysis || !['running', 'failed'].includes(analysis.status)) return '';
  const key = analysis.message || `stageProgress.analysis.${analysis.status}`;
  const value = t(key);
  return value === key ? t(`stageProgress.analysis.${analysis.status}`) : value;
}
