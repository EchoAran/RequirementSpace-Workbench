import type { ChoiceGroup } from '@/core/schema';

export const mapChoiceGroupResponse = (cg: any): ChoiceGroup => {
  return {
    id: cg.id.toString(),
    slotId: cg.slotId ? String(cg.slotId) : '',
    status: cg.status as any,
    selectionMode: cg.selectionMode as any,
    sourceType: cg.sourceType,
    issueCode: cg.issueCode,
    issueId: cg.issueId,
    generationType: cg.generationType,
    target: cg.target,
    candidateCount: cg.candidateCount,
    successCount: cg.successCount,
    failureCount: cg.failureCount,
    statusDetail: cg.statusDetail,
    choices: cg.choices.map((c: any) => ({
      id: c.id.toString(),
      choiceGroupId: String(c.choiceGroupId),
      title: c.title,
      rationale: c.rationale,
      status: c.status as any,
      patch: c.patch,
      impactPreview: c.impactPreview,
      payload: c.payload,
      draftType: c.draftType,
      applyMode: c.applyMode,
      preview: c.preview,
      comparisonSummary: c.comparisonSummary,
      score: c.score,
      error: c.error,
      strategyId: c.strategyId,
      strategyLabel: c.strategyLabel,
    }))
  };
};

export const resolutionType = (res: any): string | undefined => res.resolutionType;
export const mapResolutionDraftType = (draftType?: string): 'project' | 'actor' | 'feature' | 'flow' | 'scenario' | 'ac' | 'scope' => {
  if (draftType === 'scenario_generation' || draftType === 'scenario') return 'scenario';
  if (draftType === 'acceptance_criteria_generation' || draftType === 'acceptance_criteria' || draftType === 'ac') return 'ac';
  if (draftType === 'scope_generation' || draftType === 'scope') return 'scope';
  if (draftType === 'actor_generation' || draftType === 'actor') return 'actor';
  if (draftType === 'feature_generation' || draftType === 'feature') return 'feature';
  if (draftType === 'flow_generation' || draftType === 'flow') return 'flow';
  if (draftType === 'project_generation' || draftType === 'project') return 'project';
  return 'actor';
};

export const isSlotFillingDraft = (draft: any | null | undefined) => (
  draft?.perceptionJobId !== undefined
);

export const generationTypeLabelMap: Record<string, string> = {
  actor: 'confirmationWorkspace.nodeKindLabels.actor',
  feature: 'confirmationWorkspace.nodeKindLabels.feature',
  flow: 'confirmationWorkspace.nodeKindLabels.flow',
  rule: 'confirmationWorkspace.nodeKindLabels.domain_rule',
  domain_rule: 'confirmationWorkspace.nodeKindLabels.domain_rule',
  scenario: 'confirmationWorkspace.nodeKindLabels.scenario',
  acceptance_criteria: 'confirmationWorkspace.nodeKindLabels.acceptance_criterion',
  scope: 'confirmationWorkspace.nodeKindLabels.scope',
  project_creation: 'store.project.draft',
};

export const getGenerationTypeLabel = (generationType?: string) => (
  generationTypeLabelMap[generationType || ''] || generationType || 'choiceGroupPreview.candidateFallback'
);

export const normalizeConflictTarget = (target?: any) => {
  if (!target || typeof target !== 'object') return null;
  const entries = Object.entries(target)
    .filter(([, value]) => value !== undefined && value !== null)
    .map(([key, value]): [string, string | string[]] => {
      if (Array.isArray(value)) {
        return [key, [...value].map(item => String(item)).sort()];
      }
      return [key, String(value)];
    })
    .sort(([a], [b]) => a.localeCompare(b));

  return JSON.stringify(Object.fromEntries(entries));
};

export const isGenerationTargetMatch = (existingTarget?: any, requestedTarget?: any) => {
  if (!requestedTarget) return true;
  return normalizeConflictTarget(existingTarget) === normalizeConflictTarget(requestedTarget);
};

export const findConflictingChoiceGroup = (
  choiceGroups: Record<string, ChoiceGroup>,
  generationType: string,
  target?: any,
) => {
  return Object.values(choiceGroups).find((group) => {
    if (!group) return false;
    if (group.status !== 'open' && group.status !== 'stale') return false;
    if ((group.generationType || '') !== generationType) return false;
    return isGenerationTargetMatch(group.target, target);
  }) || null;
};

export const GENERATION_CONFLICT_PENDING_ERROR = 'generation_choice_conflict_pending';

export const buildInitialChoiceProgress = (candidateCount?: number, candidateLabels: string[] = []) => {
  const totalCandidates = candidateCount || 2;
  return {
    totalCandidates,
    candidateLabels,
    completedCandidates: 0,
    candidateStatuses: Object.fromEntries(
      Array.from({ length: totalCandidates }, (_, index) => [index, 'pending'])
    ) as Record<number, 'pending' | 'generating' | 'complete' | 'failed'>,
  };
};
