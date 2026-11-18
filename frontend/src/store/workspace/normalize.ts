import i18n from '@/i18n';
import type { ChoiceGroup, Finding, NodeStatus, RequirementSpace } from '@/core/schema';
import { getVisibleIssueStages } from './snapshot';

export const getConfirmationStatus = (value: unknown): NodeStatus => {
  return value === 'confirmed' || value === 'needs_confirmation' || value === 'ai_assumption'
    ? value
    : 'ai_assumption';
};

export const addActorNodes = (nodes: Record<string, any>, actors: any[]) => {
  actors.forEach(a => {
    const id = a.actorId.toString();
    nodes[id] = {
      ...a,
      id,
      title: a.actorName,
      description: a.actorDescription,
      status: getConfirmationStatus(a.confirmationStatus),
      scopeStatus: 'in_scope'
    };
  });
};

export const addFeatureNodes = (nodes: Record<string, any>, features: any[]) => {
  features.forEach(f => {
    const id = f.featureId.toString();
    nodes[id] = {
      ...f,
      id,
      title: f.featureName,
      description: f.featureDescription,
      status: getConfirmationStatus(f.confirmationStatus),
      scopeStatus: f.scope?.scopeStatus || 'in_scope'
    };
    (f.scenarios || []).forEach((s: any) => {
      const id = s.scenarioId.toString();
      nodes[id] = {
        ...s,
        id,
        title: s.scenarioName,
        description: s.scenarioContent,
        status: getConfirmationStatus(s.confirmationStatus),
        scopeStatus: 'in_scope'
      };
      (s.acceptanceCriteria || []).forEach((ac: any) => {
        const criterionId = ac.criterionId.toString();
        nodes[criterionId] = {
          ...ac,
          id: criterionId,
          title: i18n.t('confirmationWorkspace.nodeKindLabels.acceptance_criterion'),
          description: ac.criterionContent,
          status: getConfirmationStatus(ac.confirmationStatus),
          scopeStatus: 'in_scope'
        };
      });
    });
  });
};

export const addBusinessObjectNodes = (
  nodes: Record<string, any>,
  businessObjects: any[]
) => {
  businessObjects.forEach(b => {
    const id = b.businessObjectId.toString();
    nodes[id] = {
      ...b,
      id,
      title: b.businessObjectName,
      description: b.businessObjectDescription,
      status: getConfirmationStatus(b.confirmationStatus),
      scopeStatus: 'in_scope'
    };
    (b.businessObjectAttributes || []).forEach((attr: any) => {
      const id = attr.businessObjectAttributeId.toString();
      nodes[id] = {
        ...attr,
        id,
        title: attr.businessObjectAttributeName,
        description: attr.businessObjectAttributeDescription,
        status: 'confirmed',
        scopeStatus: 'in_scope'
      };
    });
  });
};

export const addFlowNodes = (nodes: Record<string, any>, flows: any[]) => {
  flows.forEach(flow => {
    const id = flow.flowId.toString();
    nodes[id] = {
      ...flow,
      id,
      title: flow.flowName,
      description: flow.flowDescription,
      status: getConfirmationStatus(flow.confirmationStatus),
      scopeStatus: 'in_scope'
    };
    (flow.flowSteps || []).forEach((step: any) => {
      const stepId = step.stepId.toString();
      nodes[stepId] = {
        ...step,
        id: stepId,
        title: step.stepName,
        description: step.stepDescription,
        status: 'confirmed',
        scopeStatus: 'in_scope'
      };
    });
  });
};

export const addScreenNodes = (
  nodes: Record<string, any>,
  businessObjects: any[]
) => {
  businessObjects.forEach(bo => {
    const screenId = `screen_${bo.businessObjectId}`;
    nodes[screenId] = {
      kind: 'screen',
      id: screenId,
      title: `${bo.businessObjectName} ${i18n.t('rightPanel.coreFeatureNode')}`,
      description: `${i18n.t('store.bo.boardDesc')}`,
      status: 'confirmed',
      scopeStatus: 'in_scope'
    };
  });
};

export const buildSyntheticLinks = (
  actors: any[],
  businessObjects: any[],
  flows: any[]
) => {
  const links: any[] = [];
  actors.forEach(actor => {
    businessObjects.forEach(bo => {
      const screenId = `screen_${bo.businessObjectId}`;
      links.push({
        id: `link_accessible_${screenId}_${actor.actorId}`,
        sourceId: screenId,
        targetId: actor.actorId.toString(),
        type: 'accessible_by'
      });
    });
  });
  flows.forEach(flow => {
    (flow.flowSteps || []).forEach((step: any) => {
      const objectIds = [...new Set([
        ...(step.inputBusinessObjectIds || []),
        ...(step.outputBusinessObjectIds || [])
      ])];
      objectIds.forEach(objectId => {
        const screenId = `screen_${objectId}`;
        links.push({
          id: `link_triggers_${screenId}_${step.stepId}`,
          sourceId: screenId,
          targetId: step.stepId.toString(),
          type: 'triggers'
        });
      });
    });
  });
  return links;
};

export const normalizeRequirementSpace = (
  space: RequirementSpace | null,
  issueFindings?: Finding[] | null,
  backendChoiceGroups?: Record<string, ChoiceGroup>,
  backendFindingsLoaded?: boolean
): RequirementSpace | null => {
  if (!space) return null;

  // 1. Ensure arrays exist
  const actors = space.actors || [];
  const features = space.features || [];
  const businessObjects = space.businessObjects || [];
  const flows = space.flows || [];
  const perceptionSlot = space.perceptionSlot || null;
  const visibleIssueStages = new Set(getVisibleIssueStages(space.unlockedStages));

  // 2. Prepare nodes dictionary
  const nodes: Record<string, any> = {};
  addActorNodes(nodes, actors);
  addFeatureNodes(nodes, features);
  addBusinessObjectNodes(nodes, businessObjects);
  addFlowNodes(nodes, flows);

  // 3. Synthesized Screens as nodes for layout compatibility
  addScreenNodes(nodes, businessObjects);

  // 4. Synthesized Links
  const linksList = buildSyntheticLinks(actors, businessObjects, flows);

  const dedupedLinksList = Array.from(
    new Map(linksList.map((link) => [link.id, link])).values()
  );

  // 5. Detect and index issues
  const issuesList = backendFindingsLoaded && issueFindings
    ? issueFindings.filter((finding) => finding.type === 'issue' && visibleIssueStages.has(finding.stage as any))
    : [];
  const issuesRecord: Record<string, any> = {};
  issuesList.forEach((finding) => {
    issuesRecord[finding.findingId] = finding;
  });

  // 6. Slots (Perception Slot)
  const slotsRecord: Record<string, any> = {};
  if (perceptionSlot) {
    slotsRecord[perceptionSlot.id] = {
      ...perceptionSlot,
      id: perceptionSlot.id,
      title: perceptionSlot.perceptionKind,
      description: perceptionSlot.perceptionDescription,
      status: 'empty'
    };
  }

  const choiceGroupsRecord = backendChoiceGroups || space.choiceGroups || {};

  return {
    ...space,
    actors,
    features,
    businessObjects,
    flows,
    perceptionSlot,
    nodes,
    links: dedupedLinksList,
    issues: issuesRecord,
    slots: slotsRecord,
    choiceGroups: choiceGroupsRecord,
    findings: issuesList,
  } as any;
};
