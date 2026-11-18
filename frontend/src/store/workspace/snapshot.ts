import { workspaceApi } from '@/lib/api';
import type { Finding, RequirementSpace } from '@/core/schema';
import type { WorkspaceState } from '../useWorkspaceStore';

export const getVisibleIssueStages = (unlockedStages?: string[]): Array<'what' | 'how' | 'scope'> => {
  const unlocked = new Set(unlockedStages || []);
  const stages: Array<'what' | 'how' | 'scope'> = ['what'];

  if (unlocked.has('what')) {
    stages.push('how');
  }
  if (unlocked.has('how')) {
    stages.push('scope');
  }

  return stages;
};

export const loadBackendFindingsAndViews = async (
  projectId: string,
  branch?: string,
): Promise<{
  backendFindings: Finding[];
  findingsByView: {
    issues: Finding[];
    next_action: Finding[];
    gate: Finding[];
    health: Finding[];
  };
}> => {
  try {
    const [issuesRes, nextRes, gateRes, healthRes] = await Promise.all([
      workspaceApi.listFindings(projectId, { view: 'issues', stage: 'all', branch }),
      workspaceApi.listFindings(projectId, { view: 'next_action', stage: 'all', branch }),
      workspaceApi.listFindings(projectId, { view: 'gate', stage: 'all', branch }),
      workspaceApi.listFindings(projectId, { view: 'health', stage: 'all', branch })
    ]);

    const findings_issues = issuesRes?.findings || [];
    const findings_next = nextRes?.findings || [];
    const findings_gate = gateRes?.findings || [];
    const findings_health = healthRes?.findings || [];

    const allFindings = [...findings_issues, ...findings_next, ...findings_gate, ...findings_health];

    return {
      backendFindings: allFindings,
      findingsByView: {
        issues: findings_issues,
        next_action: findings_next,
        gate: findings_gate,
        health: findings_health
      }
    };
  } catch (err) {
    console.error('Failed to load findings in loadBackendFindingsAndViews:', err);
    return {
      backendFindings: [],
      findingsByView: { issues: [], next_action: [], gate: [], health: [] }
    };
  }
};

export const buildSelectedScopeObject = (feature: any) => {
  if (!feature) return null;
  return {
    kind: 'scope' as const,
    id: feature.featureId?.toString?.() || null,
    featureId: feature.featureId,
    featureName: feature.featureName || '',
    featureDescription: feature.featureDescription || '',
    parentId: feature.parentId ?? null,
    scopeId: feature.scope?.scopeId,
    title: feature.featureName || '',
    description: feature.featureDescription || '',
    status: feature.scope?.confirmationStatus,
    confirmationStatus: feature.scope?.confirmationStatus,
    scopeStatus: feature.scope?.scopeStatus,
    scope: feature.scope || null,
  };
};

export const findSelectedObjectInIr = (
  ir: RequirementSpace | null,
  selectedId: string | number | null,
  previousSelectedObject?: any | null,
): any => {
  if (!ir || !selectedId) return null;
  const numId = typeof selectedId === 'string' ? parseInt(selectedId, 10) : selectedId;

  if (previousSelectedObject?.kind === 'scope') {
    const scopeFeature = ir.features?.find(
      (feature: any) =>
        feature.scope?.scopeId === numId ||
        feature.featureId === previousSelectedObject.featureId,
    );
    if (scopeFeature) {
      return buildSelectedScopeObject(scopeFeature);
    }
  }

  // Search Slots
  if (ir.slots && ir.slots[selectedId.toString()]) {
    return ir.slots[selectedId.toString()];
  }

  // Search Actor
  const actor = ir.actors?.find(a => a.actorId === numId);
  if (actor) return actor;

  // Search Features
  const feature = ir.features?.find(f => f.featureId === numId);
  if (feature) return feature;

  // Search Scenario/AC inside features
  for (const feat of ir.features || []) {
    const scenario = feat.scenarios?.find(s => s.scenarioId === numId);
    if (scenario) return scenario;
    for (const s of feat.scenarios || []) {
      const ac = s.acceptanceCriteria?.find(a => a.criterionId === numId);
      if (ac) return ac;
    }
  }

  // Search Business Objects
  const bo = ir.businessObjects?.find(b => b.businessObjectId === numId);
  if (bo) return bo;
  for (const b of ir.businessObjects || []) {
    const attr = b.businessObjectAttributes?.find(a => a.businessObjectAttributeId === numId);
    if (attr) return attr;
  }

  // Search Flows & steps
  const flow = ir.flows?.find(f => f.flowId === numId);
  if (flow) return flow;
  for (const f of ir.flows || []) {
    const step = f.flowSteps?.find(s => s.stepId === numId);
    if (step) return step;
  }

  const matchedIssue = (ir.findings || []).find((finding) => finding.findingId === selectedId);
  if (matchedIssue) return matchedIssue;

  return null;
};

export const withWorkspaceId = (state: WorkspaceState): string => {
  if (!state.ir?.projectId) {
    throw new Error('store.errors.loadWorkspaceFailed');
  }
  return state.ir.projectId;
};

export const getGateFindingContextHash = (finding: any): string => {
  if (!finding || !finding.metadata) return '';

  if (finding.metadata.missing_pairs) {
    const pairs = [...finding.metadata.missing_pairs];
    pairs.sort((a: any, b: any) => {
      const keyA = `${a.feature_id}:${a.actor_id}`;
      const keyB = `${b.feature_id}:${b.actor_id}`;
      return keyA.localeCompare(keyB);
    });
    return JSON.stringify(pairs);
  }

  if (finding.metadata.missing_features) {
    const features = [...finding.metadata.missing_features];
    features.sort((a: any, b: any) => (a.feature_id || 0) - (b.feature_id || 0));
    return JSON.stringify(features);
  }

  return '';
};

export const loadSnoozedGatesFromSession = (): Record<string, string> => {
  if (typeof window === 'undefined') return {};
  try {
    const data = sessionStorage.getItem('rs_workbench_snoozed_gates');
    return data ? JSON.parse(data) : {};
  } catch {
    return {};
  }
};

export function buildAggregateTarget(finding: Finding): any {
  const meta = finding.metadata || {};
  if (finding.code === 'FEATURE_ACTOR_PAIR_WITHOUT_SCENARIO') {
    const pairs = meta.missing_pairs || [];
    if (pairs.length > 0) {
      return {
        target_type: 'feature_actor_pair',
        target_id: `${pairs[0].feature_id}:${pairs[0].actor_id}`,
      };
    }
  }
  if (finding.code === 'LEAF_FEATURE_WITHOUT_SCOPE') {
    const features = meta.missing_features || [];
    if (features.length > 0) {
      return { target_type: 'feature', target_id: features[0].feature_id };
    }
  }
  return finding.target || null;
}

export const resolveProcessorActionPage = (route: string) => {
  if (
    route.endsWith('/what') ||
    route === 'what' ||
    route.endsWith('/projects/what')
  ) return '/what';
  if (
    route.endsWith('/how') ||
    route.endsWith('/flow') ||
    route.includes('/how/') ||
    route.includes('/flow/') ||
    route.includes('/rules') ||
    route === 'how' ||
    route === 'flow' ||
    route.endsWith('/projects/how') ||
    route.endsWith('/projects/flow')
  ) return '/flow';
  if (
    route.endsWith('/scope') ||
    route === 'scope' ||
    route.endsWith('/projects/scope')
  ) return '/scope';
  if (
    route.endsWith('/preview') ||
    route === 'preview' ||
    route.endsWith('/projects/preview')
  ) return '/preview';
  return null;
};

export const findProcessorPanelTarget = (
  panel: string,
  payload: any,
  ir: RequirementSpace | null
) => {
  if (!ir) return null;
  if (panel === 'domain_rule' || panel === 'rule' || panel === 'rule_source_link' || panel === 'rule_apply_link') {
    const id = (payload.rule_id || payload.target_id || payload.ruleId || payload.targetId)?.toString();
    const rule = (ir as any).domainRules?.find(
      (item: any) => item.id?.toString() === id || item.ruleId?.toString() === id || item.logicalUuid === id
    );
    return rule ? { ...rule, kind: 'domain_rule' } : null;
  }
  if (panel === 'flow_transition_panel' || panel === 'flow_transition') {
    const flowId = (payload.flow_id || payload.flowId)?.toString();
    const transId = (payload.transition_id || payload.target_id || payload.transitionId || payload.targetId)?.toString();
    const flow = ir.flows?.find(
      (item: any) => item.flowId.toString() === flowId
    );
    return flow ? { ...flow, targetTransitionId: transId, kind: 'flow' } : null;
  }
  if (panel === 'feature' || panel === 'scope') {
    const id = (
      payload.feature_id ||
      payload.featureId ||
      payload.scopeId ||
      payload.scope_id
    )?.toString();
    const feature = ir.features?.find(
      (item: any) => item.featureId.toString() === id
    );
    return feature ? {
      ...feature,
      kind: panel === 'scope' ? 'scope' : 'feature'
    } : null;
  }
  if (panel === 'actor') {
    const id = (payload.actor_id || payload.actorId)?.toString();
    const actor = ir.actors?.find(
      (item: any) => item.actorId.toString() === id
    );
    return actor ? { ...actor, kind: 'actor' } : null;
  }
  if (panel === 'scenario') {
    const id = (payload.scenario_id || payload.scenarioId)?.toString();
    let scenario: any = null;
    ir.features?.forEach((feature: any) => {
      const match = feature.scenarios?.find(
        (item: any) => item.scenarioId.toString() === id
      );
      if (match) scenario = match;
    });
    return scenario ? { ...scenario, kind: 'scenario' } : null;
  }
  if (panel === 'flow' || panel === 'flow_editor') {
    const id = (payload.flow_id || payload.flowId)?.toString();
    const flow = ir.flows?.find(
      (item: any) => item.flowId.toString() === id
    );
    return flow ? { ...flow, kind: 'flow' } : null;
  }
  if (panel === 'business_object') {
    const id = (
      payload.business_object_id ||
      payload.businessObjectId
    )?.toString();
    const businessObject = ir.businessObjects?.find(
      (item: any) => item.businessObjectId.toString() === id
    );
    return businessObject
      ? { ...businessObject, kind: 'business_object' }
      : null;
  }
  return null;
};
