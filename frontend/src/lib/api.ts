import {
  RequirementSpace,
  WorkspaceListItem,
  ProjectCreationDraft,
  ProjectProvisionResponse,
  ProjectCreationDiscardResponse,
  ProjectCreationChoiceGroup,
  ProjectMember,
  KnowledgeWorkspace,
  KnowledgeDocument,
  Finding,
  DomainRule,
  RuleLink,
  RuleOrigin,
  RuleLinkPurpose,
} from '@/core/schema';
import {
  BranchSummary,
  CommitDetail,
  CommitCreateRequest,
  CommitListResponse,
  DiffResult,
  EntityDiffResult,
  MergeRequestCreateRequest,
  MergeRequestDetail,
  MergeRequestListResponse,
  MergeReviewRequest,
  MergeReviewResponse,
  MergeCommentCreateRequest,
  MergeCommentResponse,
  MergePreviewResponse,
  MergeRequestPayload,
  MergeResponse,
} from '@/core/versionControl';
import { http, primeRequestModelRevision } from './http';

export const workspaceApi = {
  healthCheck: async () => {
    return http.get<{ status: string; message: string }>('/health');
  },
  list: async (): Promise<WorkspaceListItem[]> => {
    return http.get<WorkspaceListItem[]>('/projects');
  },
  getById: async (id: string | number, branch?: string): Promise<RequirementSpace> => {
    return http.get<RequirementSpace>(`/projects/${id}`, { branch });
  },
  delete: async (id: string | number): Promise<void> => {
    await http.delete<{ project_id: string; message: string }>(`/projects/${id}`);
  },
  deletePerceptionSlot: async (projectId: string): Promise<any> => {
    return http.delete<any>(`/projects/${projectId}/perception-slot`);
  },
  updateProject: async (projectId: string, payload: { name: string; description: string }): Promise<any> => {
    return http.put<any>(`/projects/${projectId}`, payload);
  },
  stageTransition: async (
    projectId: string,
    payload: { action: 'enter_how' | 'enter_scope' | 'enter_preview'; force?: boolean }
  ): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/stage-transition`, payload);
  },
  getStageProgress: async (projectId: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/stage-progress`);
  },
  /** 聚合工作区初始水合数据（单次往返获取详情、多视图Findings、未决抉择组与Stage进度）。 */
  getWorkspaceHydration: async (
    projectId: string | number,
    branch?: string | null,
  ): Promise<{
    projectId: string;
    projectDetail?: RequirementSpace;
    backendFindings: Finding[];
    findingsByView: {
      issues: Finding[];
      nextAction: Finding[];
      gate: Finding[];
      health: Finding[];
    };
    choiceGroups: any[];
    stageProgress?: any;
    modelRevision: number;
    headCommitPublicId?: string | null;
    activityCursor: string;
  }> => {
    return http.get<any>(`/projects/${projectId}/hydrate`, { branch: branch ?? undefined });
  },
  /** 更新任意节点的确认状态（`ai_assumption` / `needs_confirmation` / `confirmed`）。 */
  updateNodeConfirmationStatus: async (
    projectId: string,
    nodeKind: string,
    nodeId: number,
    confirmationStatus: string,
  ): Promise<void> => {
    await http.patch(`/projects/${projectId}/node-status`, {
      node_kind: nodeKind,
      node_id: nodeId,
      confirmation_status: confirmationStatus,
    });
  },
  /** 批量更新一组节点的确认状态。 */
  batchUpdateNodeConfirmationStatus: async (
    projectId: string,
    nodes: Array<{ node_kind: string; node_id: number; confirmation_status?: string }>,
    confirmationStatus: string,
  ): Promise<any> => {
    return http.patch<any>(`/projects/${projectId}/node-status/batch`, {
      nodes: nodes.map((node) => ({
        ...node,
        confirmation_status: node.confirmation_status || confirmationStatus,
      })),
      confirmation_status: confirmationStatus,
    });
  },
  createBlankProject: async (payload: { name: string; initial_intent: string; description?: string; initial_branch_name?: string; knowledge_refs?: string[] }): Promise<ProjectProvisionResponse> => {
    return http.post<ProjectProvisionResponse>('/blank_projects', payload);
  },
  createProjectCreationDraft: async (payload: { user_requirements: string; project_name?: string; project_description?: string; knowledge_workspace_id?: string }): Promise<ProjectCreationDraft> => {
    return http.post<ProjectCreationDraft>('/project_creation_drafts', payload);
  },
  regenerateProjectCreationDraft: async (draftId: string, feedback?: string): Promise<ProjectCreationDraft> => {
    return http.post<ProjectCreationDraft>(`/project_creation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  confirmProjectCreationDraft: async (draftId: string): Promise<ProjectProvisionResponse> => {
    return http.post<ProjectProvisionResponse>(`/project_creation_drafts/${draftId}/confirm`);
  },
  discardProjectCreationDraft: async (draftId: string): Promise<ProjectCreationDiscardResponse> => {
    return http.delete<ProjectCreationDiscardResponse>(`/project_creation_drafts/${draftId}`);
  },
  createActor: async (projectId: string, payload: { name: string; description: string }) => {
    return http.post<any>(`/projects/${projectId}/actors`, payload);
  },
  updateActor: async (
    projectId: string,
    actorId: number,
    payload: { name?: string; description?: string; last_seen_updated_at?: string },
    branch?: string,
    modelRevision?: number | null,
  ) => {
    return http.putWithRevision<any>(`/projects/${projectId}/actors/${actorId}`, payload, {
      params: branch ? { branch } : undefined,
      revisionTarget: {
        project: projectId,
        branch,
        ...(modelRevision !== undefined ? { revision: modelRevision } : {}),
      },
    });
  },
  deleteActor: async (projectId: string, actorId: number) => {
    return http.delete<any>(`/projects/${projectId}/actors/${actorId}`);
  },
  createFeature: async (projectId: string, payload: { name: string; description: string; parent_id: number | null }) => {
    return http.post<any>(`/projects/${projectId}/features`, payload);
  },
  updateFeature: async (
    projectId: string,
    featureId: number,
    payload: {
      name?: string;
      description?: string;
      actor_ids?: number[];
      last_seen_updated_at?: string;
    },
    branch?: string,
    modelRevision?: number | null,
  ) => {
    return http.putWithRevision<any>(`/projects/${projectId}/features/${featureId}`, payload, {
      params: branch ? { branch } : undefined,
      revisionTarget: {
        project: projectId,
        branch,
        ...(modelRevision !== undefined ? { revision: modelRevision } : {}),
      },
    });
  },
  deleteFeature: async (projectId: string, featureId: number) => {
    return http.delete<any>(`/projects/${projectId}/features/${featureId}`);
  },
  createScenario: async (projectId: string, payload: { feature_id: number; actor_id: number; name: string; content: string }) => {
    return http.post<any>(`/projects/${projectId}/scenarios`, payload);
  },
  updateScenario: async (projectId: string, scenarioId: number, payload: { name?: string; content?: string; last_seen_updated_at?: string }) => {
    return http.put<any>(`/projects/${projectId}/scenarios/${scenarioId}`, payload);
  },
  deleteScenario: async (projectId: string, scenarioId: number) => {
    return http.delete<any>(`/projects/${projectId}/scenarios/${scenarioId}`);
  },
  createAcceptanceCriterion: async (
    projectId: string,
    scenarioId: number,
    payload: { content: string; position?: number },
    branch?: string,
    modelRevision?: number | null,
  ) => {
    return http.postWithRevision<any>(
      `/projects/${projectId}/scenarios/${scenarioId}/acceptance_criteria`,
      payload,
      {
        params: branch ? { branch } : undefined,
        revisionTarget: {
          project: projectId,
          branch,
          ...(modelRevision !== undefined ? { revision: modelRevision } : {}),
        },
      },
    );
  },
  updateAcceptanceCriterion: async (
    projectId: string,
    scenarioId: number,
    acId: number,
    payload: { content: string; last_seen_updated_at?: string },
    branch?: string,
    modelRevision?: number | null,
  ) => {
    return http.putWithRevision<any>(
      `/projects/${projectId}/scenarios/${scenarioId}/acceptance_criteria/${acId}`,
      payload,
      {
        params: branch ? { branch } : undefined,
        revisionTarget: {
          project: projectId,
          branch,
          ...(modelRevision !== undefined ? { revision: modelRevision } : {}),
        },
      },
    );
  },
  deleteAcceptanceCriterion: async (projectId: string, scenarioId: number, acId: number) => {
    return http.delete<any>(`/projects/${projectId}/scenarios/${scenarioId}/acceptance_criteria/${acId}`);
  },
  createBusinessObject: async (projectId: string, payload: { name: string; description: string }) => {
    return http.post<any>(`/projects/${projectId}/business_objects`, payload);
  },
  updateBusinessObject: async (projectId: string, boId: number, payload: { name?: string; description?: string; last_seen_updated_at?: string }) => {
    return http.put<any>(`/projects/${projectId}/business_objects/${boId}`, payload);
  },
  deleteBusinessObject: async (projectId: string, boId: number) => {
    return http.delete<any>(`/projects/${projectId}/business_objects/${boId}`);
  },
  createBusinessObjectAttribute: async (projectId: string, boId: number, payload: { name: string; description: string; data_type: string; example: string }) => {
    return http.post<any>(`/projects/${projectId}/business_objects/${boId}/attributes`, payload);
  },
  updateBusinessObjectAttribute: async (projectId: string, boId: number, attrId: number, payload: { name?: string; description?: string; data_type?: string; example?: string; last_seen_updated_at?: string }) => {
    return http.put<any>(`/projects/${projectId}/business_objects/${boId}/attributes/${attrId}`, payload);
  },
  deleteBusinessObjectAttribute: async (projectId: string, boId: number, attrId: number) => {
    return http.delete<any>(`/projects/${projectId}/business_objects/${boId}/attributes/${attrId}`);
  },
  createFlow: async (projectId: string, payload: { name: string; description: string; feature_ids?: number[] }) => {
    return http.post<any>(`/projects/${projectId}/flows`, payload);
  },
  updateFlow: async (projectId: string, flowId: number, payload: { name?: string; description?: string; feature_ids?: number[]; last_seen_updated_at?: string }) => {
    return http.put<any>(`/projects/${projectId}/flows/${flowId}`, payload);
  },
  deleteFlow: async (projectId: string, flowId: number) => {
    return http.delete<any>(`/projects/${projectId}/flows/${flowId}`);
  },
  getFlowPaths: async (projectId: string, flowId: number, branch?: string) => {
    return http.get<any>(`/projects/${projectId}/flows/${flowId}/paths`, {
      params: branch ? { branch } : undefined,
    });
  },
  getFlowObjectUsage: async (projectId: string, flowId: number, branch?: string) => {
    return http.get<any>(`/projects/${projectId}/flows/${flowId}/object-usage`, {
      params: branch ? { branch } : undefined,
    });
  },
  createFlowStep: async (projectId: string, flowId: number, payload: { name: string; description: string; step_type: string; actor_ids?: number[]; input_business_object_ids?: number[]; output_business_object_ids?: number[] }) => {
    return http.post<any>(`/projects/${projectId}/flows/${flowId}/steps`, payload);
  },
  updateFlowStep: async (projectId: string, flowId: number, stepId: number, payload: { name?: string; description?: string; step_type?: string; actor_ids?: number[]; input_business_object_ids?: number[]; output_business_object_ids?: number[]; last_seen_updated_at?: string }) => {
    return http.put<any>(`/projects/${projectId}/flows/${flowId}/steps/${stepId}`, payload);
  },
  deleteFlowStep: async (projectId: string, flowId: number, stepId: number) => {
    return http.delete<any>(`/projects/${projectId}/flows/${flowId}/steps/${stepId}`);
  },
  reorderFlowSteps: async (projectId: string, flowId: number, stepIds: number[]) => {
    return http.put<any>(`/projects/${projectId}/flows/${flowId}/steps/reorder`, { step_ids: stepIds });
  },
  createFlowTransition: async (
    projectId: string,
    flowId: number,
    payload: {
      source_step_id: number;
      target_step_id: number;
      condition_text?: string;
      label?: string;
      is_default?: boolean;
      position?: number;
      semantic_tags?: string[];
      rule_ids?: number[];
      origin?: string;
      confirmation_status?: string;
      last_seen_updated_at?: string;
    }
  ) => {
    return http.post<any>(`/projects/${projectId}/flows/${flowId}/transitions`, payload);
  },
  listFlowTransitions: async (projectId: string, flowId: number) => {
    return http.get<any>(`/projects/${projectId}/flows/${flowId}/transitions`);
  },
  getFlowTransition: async (projectId: string, flowId: number, transitionId: number) => {
    return http.get<any>(`/projects/${projectId}/flows/${flowId}/transitions/${transitionId}`);
  },
  updateFlowTransition: async (
    projectId: string,
    flowId: number,
    transitionId: number,
    payload: {
      label?: string;
      condition_text?: string;
      is_default?: boolean;
      position?: number;
      semantic_tags?: string[];
      rule_ids?: number[];
      confirmation_status?: string;
      last_seen_updated_at?: string;
    }
  ) => {
    return http.put<any>(`/projects/${projectId}/flows/${flowId}/transitions/${transitionId}`, payload);
  },
  deleteFlowTransition: async (projectId: string, flowId: number, transitionId: number) => {
    return http.delete<any>(`/projects/${projectId}/flows/${flowId}/transitions/${transitionId}`);
  },
  updateScope: async (projectId: string, featureId: number, payload: { status: string; reason: string; positive_summary?: string | null; negative_summary?: string | null; last_seen_updated_at?: string }) => {
    return http.put<any>(`/projects/${projectId}/features/${featureId}/scope`, payload);
  },
  createActorGenerationDraft: async (projectId: string): Promise<any> => {
    return http.post<any>('/actor_generation_drafts', { project_id: projectId });
  },
  confirmActorGenerationDraft: async (draftId: string): Promise<any> => {
    return http.post<any>(`/actor_generation_drafts/${draftId}/confirm`);
  },
  createFeatureGenerationDraft: async (projectId: string): Promise<any> => {
    return http.post<any>('/feature_generation_drafts', { project_id: projectId });
  },
  confirmFeatureGenerationDraft: async (draftId: string): Promise<any> => {
    return http.post<any>(`/feature_generation_drafts/${draftId}/confirm`);
  },
  createFlowGenerationDraft: async (projectId: string): Promise<any> => {
    return http.post<any>('/flow_generation_drafts', { project_id: projectId });
  },
  confirmFlowGenerationDraft: async (draftId: string): Promise<any> => {
    return http.post<any>(`/flow_generation_drafts/${draftId}/confirm`);
  },
  createScenarioGenerationDraft: async (projectId: string, featureId?: number): Promise<any> => {
    if (featureId !== undefined && featureId !== null) {
      return http.post<any>('/scenario_generation_drafts/single', {
        project_id: projectId,
        feature_id: featureId,
      });
    }
    return http.post<any>('/scenario_generation_drafts/full', {
      project_id: projectId,
    });
  },
  confirmScenarioGenerationDraft: async (draftId: string, payload: { generate_acceptance_criteria: boolean }): Promise<any> => {
    return http.post<any>(`/scenario_generation_drafts/${draftId}/confirm`, payload);
  },
  createAcceptanceCriteriaGenerationDraft: async (projectId: string, scenarioIds?: number[]): Promise<any> => {
    if (!scenarioIds || scenarioIds.length === 0) {
      return http.post<any>('/acceptance_criteria_generation_drafts/full', {
        project_id: projectId,
      });
    }
    if (scenarioIds.length === 1) {
      return http.post<any>('/acceptance_criteria_generation_drafts/single', {
        project_id: projectId,
        scenario_id: scenarioIds[0],
      });
    }
    return http.post<any>('/acceptance_criteria_generation_drafts/batch', {
      project_id: projectId,
      scenario_ids: scenarioIds,
    });
  },
  confirmAcceptanceCriteriaGenerationDraft: async (draftId: string): Promise<any> => {
    return http.post<any>(`/acceptance_criteria_generation_drafts/${draftId}/confirm`);
  },
  createScopeGenerationDraft: async (projectId: string): Promise<any> => {
    return http.post<any>('/scope_generation_drafts', { project_id: projectId });
  },
  confirmScopeGenerationDraft: async (draftId: string): Promise<any> => {
    return http.post<any>(`/scope_generation_drafts/${draftId}/confirm`);
  },
  discardDraft: async (draftId: string, draftType?: string | null): Promise<any> => {
    const paths: Record<string, string> = {
      project: `/project_creation_drafts/${draftId}`,
      actor: `/actor_generation_drafts/${draftId}`,
      feature: `/feature_generation_drafts/${draftId}`,
      flow: `/flow_generation_drafts/${draftId}`,
      scenario: `/scenario_generation_drafts/${draftId}`,
      ac: `/acceptance_criteria_generation_drafts/${draftId}`,
      scope: `/scope_generation_drafts/${draftId}`,
    };
    return http.delete<any>(paths[draftType || 'actor'] || paths.actor);
  },
  regenerateActorGenerationDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/actor_generation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  regenerateFeatureGenerationDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/feature_generation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  regenerateFlowGenerationDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/flow_generation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  regenerateScenarioGenerationDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/scenario_generation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  regenerateAcceptanceCriteriaGenerationDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/acceptance_criteria_generation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  regenerateScopeGenerationDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/scope_generation_drafts/${draftId}/regenerate`, { user_feedback: feedback });
  },
  exportMarkdown: async (projectId: string): Promise<string> => {
    return http.get<string>(`/projects/${projectId}/export/markdown`);
  },
  exportJson: async (projectId: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/export/json`);
  },
  exportSplSyntax: async (projectId: string): Promise<string> => {
    return http.get<string>(`/projects/${projectId}/export/spl/syntax`);
  },
  exportSplSemantic: async (projectId: string): Promise<string> => {
    return http.get<string>(`/projects/${projectId}/export/spl/semantic`, undefined, {
      timeout: 120000,
    });
  },
  refineUserRequirements: async (projectId: string, feedback: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/user-requirements/refine`, {
      user_feedback: feedback
    });
  },
  impactPreview: async (projectId: string, featureId?: number, nextStatus?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/impact-preview`, {
      feature_id: featureId,
      next_status: nextStatus,
    });
  },
  generatePrototypePreview: async (projectId: string, forceRegenerate = true, branch?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/prototype-preview`, {
      force_regenerate: forceRegenerate,
    }, { params: { branch } });
  },
  getLatestPrototypePreview: async (projectId: string, branch?: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/prototype-preview/latest`, { branch });
  },
  listAuditLogs: async (projectId: string): Promise<any[]> => {
    return http.get<any[]>(`/projects/${projectId}/audit-logs`);
  },
  listFindings: async (projectId: string, params: { stage?: string; view?: string; action?: string; branch?: string }): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/findings`, params);
  },
  updateFindingStatus: async (projectId: string, findingId: string, status: string): Promise<any> => {
    return http.put<any>(`/projects/${projectId}/findings/status`, {
      finding_id: findingId,
      status,
    });
  },
  resolveIssue: async (projectId: string, payload: { issue_id?: string; issue_code: string; stage?: string; target: any | null; metadata?: any }): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/issue_repairs/resolve`, payload);
  },
  getNextSuggestion: async (projectId: string, stage: string, branch?: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/next-suggestion`, { stage, branch });
  },
  rediagnoseNextSuggestion: async (projectId: string, stage: string, branch?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/next-suggestion/rediagnose${branch ? `?branch=${encodeURIComponent(branch)}` : ''}`, { stage });
  },
  getRediagnoseStatus: async (projectId: string, stage: string, branch?: string, executionRef?: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/next-suggestion/rediagnose/status`, { stage, branch, execution_ref: executionRef });
  },
  createSlotFillingDraft: async (projectId: string, perceptionJobId: number, fillerKind: string): Promise<any> => {
    const kind = fillerKind === 'ac' || fillerKind === 'acceptanceCriteria' || fillerKind === 'acceptance_criterion'
      ? 'acceptance_criteria'
      : fillerKind;
    return http.post<any>(`/perception_slot_filling_drafts/${kind}`, {
      project_id: projectId,
      perception_job_id: perceptionJobId,
    });
  },
  confirmSlotFillingDraft: async (draftId: string, projectId: string, draftBranch: string): Promise<any> => {
    // 确认写入草稿工作区：查询参数与修订缓存都绑定草稿分支。
    return http.post<any>(`/perception_slot_filling_drafts/${draftId}/confirm`, undefined, {
      params: { branch: draftBranch },
      revisionTarget: { project: projectId, branch: draftBranch },
    });
  },
  discardSlotFillingDraft: async (draftId: string): Promise<any> => {
    return http.delete<any>(`/perception_slot_filling_drafts/${draftId}`);
  },
  regenerateSlotFillingDraft: async (draftId: string, feedback?: string): Promise<any> => {
    return http.post<any>(`/perception_slot_filling_drafts/${draftId}/regenerate`, {
      user_feedback: feedback,
    });
  },
  createGenerationChoiceGroup: async (payload: {
    project_id: string;
    generation_type: string;
    target?: any;
    candidate_count?: number;
    user_feedback?: string | null;
  }, branch?: string): Promise<any> => {
    return http.post<any>('/generation_choice_groups', payload, { params: { branch } });
  },

  discardChoiceGroup: async (projectId: string, groupId: number, branch?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/choice_groups/${groupId}/discard`, undefined, { params: { branch } });
  },

  listChoiceGroups: async (projectId: string, status?: string, branch?: string): Promise<any[]> => {
    return http.get<any[]>(`/projects/${projectId}/choice_groups`, { status, branch });
  },
  acceptChoice: async (
    projectId: string,
    choiceId: number,
    force = false,
    expectedWorkspaceVersion?: string | number | null,
    branch?: string
  ): Promise<any> => {
    const payload: { force: boolean; expected_workspace_version?: string | number | null } = { force };
    if (expectedWorkspaceVersion !== undefined) {
      payload.expected_workspace_version = expectedWorkspaceVersion;
    }
    return http.post<any>(`/projects/${projectId}/choices/${choiceId}/accept`, payload, { params: { branch } });
  },
  rejectChoice: async (projectId: string, choiceId: number, branch?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/choices/${choiceId}/reject`, undefined, { params: { branch } });
  },
  previewChoice: async (projectId: string, choiceId: number, branch?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/choices/${choiceId}/preview`, undefined, { params: { branch } });
  },
  regenerateChoiceGroup: async (projectId: string, groupId: number, feedback?: string): Promise<any> => {
    const query = feedback ? `?feedback=${encodeURIComponent(feedback)}` : '';
    return http.post<any>(`/projects/${projectId}/choice_groups/${groupId}/regenerate${query}`);
  },
  regenerateChoice: async (projectId: string, choiceId: number, feedback?: string): Promise<any> => {
    const query = feedback ? `?feedback=${encodeURIComponent(feedback)}` : '';
    return http.post<any>(`/projects/${projectId}/choices/${choiceId}/regenerate${query}`);
  },
  skipKano: async (projectId: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/scope/skip_kano`);
  },
  resetKano: async (projectId: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/scope/reset_kano`);
  },
  getActiveShadowDraft: async (projectId: string, branch?: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/preview-shadow-drafts/active`, {
      params: branch ? { branch } : undefined,
    });
  },
  prepareShadowDraft: async (projectId: string, branch?: string): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/preview-shadow-drafts`, undefined, {
      params: branch ? { branch } : undefined,
    });
  },
  getShadowDraft: async (projectId: string, draftId: string, branch?: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/preview-shadow-drafts/${draftId}`, {
      params: branch ? { branch } : undefined,
    });
  },
  discardShadowDraft: async (projectId: string, draftId: string, branch?: string): Promise<any> => {
    return http.delete<any>(`/projects/${projectId}/preview-shadow-drafts/${draftId}`, {
      params: branch ? { branch } : undefined,
    });
  },
  commitShadowDraft: async (projectId: string, draftId: string, draftBranch: string): Promise<any> => {
    // 提交写入草稿自身工作区：修订与响应缓存绑定草稿分支。
    return http.post<any>(`/projects/${projectId}/preview-shadow-drafts/${draftId}/commit`, undefined, {
      revisionTarget: { project: projectId, branch: draftBranch },
    });
  },
  regenerateShadowDraft: async (projectId: string, draftId: string, feedback?: string, branch?: string): Promise<any> => {
    return http.post<any>(
      `/projects/${projectId}/preview-shadow-drafts/${draftId}/regenerate`,
      { user_feedback: feedback },
      { params: branch ? { branch } : undefined },
    );
  },
  createAIAddSession: async (payload: {
    project_id: string;
    target_type: string;
    anchor?: Record<string, any>;
  }): Promise<any> => {
    return http.post<any>('/ai_add_sessions', payload);
  },
  getAIAddSession: async (sessionId: number): Promise<any> => {
    return http.get<any>(`/ai_add_sessions/${sessionId}`);
  },
  getAIAddSessionMessages: async (sessionId: number): Promise<any> => {
    return http.get<any>(`/ai_add_sessions/${sessionId}/messages`);
  },
  sendAIAddSessionMessage: async (sessionId: number, content: string): Promise<any> => {
    return http.post<any>(`/ai_add_sessions/${sessionId}/messages`, { content });
  },
  generateAIAddObjectDraft: async (sessionId: number): Promise<any> => {
    return http.post<any>(`/ai_add_sessions/${sessionId}/generate_draft`);
  },
  confirmAIAddObjectDraft: async (draftId: string): Promise<any> => {
    return http.post<any>(`/ai_object_generation_drafts/${draftId}/confirm`);
  },
  discardAIAddObjectDraft: async (draftId: string): Promise<any> => {
    return http.delete<any>(`/ai_object_generation_drafts/${draftId}`);
  },

  // AI Edit session helper
  createAIEditSession: async (projectId: string, targetId: number, targetType: string): Promise<any> => {
    return http.post<any>('/ai_add_sessions', {
      project_id: projectId,
      target_type: `edit_${targetType}`,
      anchor: { target_id: targetId, target_type: targetType },
    });
  },

  // Project Interview
  interviewChat: async (messages: { role: string; content: string }[]): Promise<any> => {
    return http.post<any>('/project_interview/chat', { messages });
  },
  completeInterview: async (name: string, description: string, userRequirements: string): Promise<any> => {
    return http.post<any>('/project_interview/complete', {
      name,
      description,
      user_requirements: userRequirements,
    });
  },

  // AI Explain (Q&A)
  explainAI: async (projectId: string, scope: any, question: string): Promise<any> => {
    return http.post<any>('/ai/explain', {
      project_id: projectId,
      scope,
      question,
    });
  },

  // Issue Repair Drafts (P2)
  confirmRepairDraft: async (projectId, draftId) => {
    return http.post(`/projects/${projectId}/issue_repair_drafts/${draftId}/confirm`);
  },
  discardRepairDraft: async (projectId, draftId) => {
    return http.post(`/projects/${projectId}/issue_repair_drafts/${draftId}/discard`);
  },
  regenerateRepairDraft: async (projectId, draftId) => {
    return http.post(`/projects/${projectId}/issue_repair_drafts/${draftId}/regenerate`);
  },

  createProjectCreationChoiceGroup: async (payload: {
    user_requirements: string;
    candidate_count?: number;
    user_feedback?: string;
    knowledge_workspace_id?: string;
  }): Promise<ProjectCreationChoiceGroup> => {
    return http.post<ProjectCreationChoiceGroup>('/project_creation_choice_groups', payload);
  },

  getProjectCreationChoiceGroup: async (groupId: string): Promise<ProjectCreationChoiceGroup> => {
    return http.get<ProjectCreationChoiceGroup>(`/project_creation_choice_groups/${groupId}`);
  },

  listOpenProjectCreationChoiceGroups: async (): Promise<ProjectCreationChoiceGroup[]> => {
    return http.get<ProjectCreationChoiceGroup[]>('/project_creation_choice_groups', { status: 'open' });
  },

  acceptProjectCreationChoice: async (groupId: string, choiceId: string): Promise<ProjectProvisionResponse> => {
    return http.post<ProjectProvisionResponse>(
      `/project_creation_choice_groups/${groupId}/choices/${choiceId}/accept`
    );
  },

  discardProjectCreationChoiceGroup: async (groupId: string): Promise<{ message: string; group_id: string }> => {
    return http.post<{ message: string; group_id: string }>(
      `/project_creation_choice_groups/${groupId}/discard`
    );
  },

  deferProjectCreationChoiceGroup: async (groupId: string): Promise<ProjectProvisionResponse> => {
    return http.post<ProjectProvisionResponse>(
      `/project_creation_choice_groups/${groupId}/defer`
    );
  },

  listProjectMembers: async (projectId: string): Promise<ProjectMember[]> => {
    return http.get<ProjectMember[]>(`/projects/${projectId}/members`);
  },

  addProjectMember: async (projectId: string, email: string, role: string): Promise<ProjectMember> => {
    return http.post<ProjectMember>(`/projects/${projectId}/members`, { email, role });
  },

  updateProjectMember: async (projectId: string, memberId: number, role: string, status: string): Promise<ProjectMember> => {
    return http.patch<ProjectMember>(`/projects/${projectId}/members/${memberId}`, { role, status });
  },

  removeProjectMember: async (projectId: string, memberId: number): Promise<void> => {
    await http.delete(`/projects/${projectId}/members/${memberId}`);
  },

  createConfirmationTask: async (
    projectId: string,
    payload: {
      nodeKind: string;
      nodeId: number;
      assignedToUserId: number;
      title?: string;
      description?: string;
      priority?: string;
      dueAt?: string;
    }
  ): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/tasks/confirm-node`, payload);
  },

  listProjectTasks: async (
    projectId: string,
    params?: {
      status?: string;
      taskType?: string;
      assignedToUserId?: number;
      createdByUserId?: number;
      targetType?: string;
      targetId?: string;
      branch?: string;
    }
  ): Promise<any[]> => {
    return http.get<any[]>(`/projects/${projectId}/tasks`, params);
  },

  listMyTasks: async (
    params?: {
      role?: string;
      status?: string;
      taskType?: string;
      projectId?: string;
      limit?: number;
      offset?: number;
    }
  ): Promise<any[]> => {
    return http.get<any[]>('/me/tasks', params);
  },

  decideTask: async (
    projectId: string,
    taskId: number | string,
    payload: {
      decision: string;
      decisionNote?: string;
    },
    target?: {
      branch?: string | null;
      revision?: number | null;
    }
  ): Promise<any> => {
    // 任务可能属于其它项目工作区：提交带任务读取时解析出的真实分支与修订。
    return http.patch<any>(`/projects/${projectId}/tasks/${taskId}/decision`, payload, {
      revisionTarget: target
        ? {
            project: projectId,
            branch: target.branch ?? undefined,
            // 读取时没有解析出修订就不带修订，不能用查看分支的缓存顶替。
            revision: target.revision ?? null,
          }
        : undefined,
    });
  },

  cancelTask: async (
    projectId: string,
    taskId: number
  ): Promise<any> => {
    return http.patch<any>(`/projects/${projectId}/tasks/${taskId}/cancel`);
  },

  createBatchConfirmTask: async (
    projectId: string,
    payload: {
      targets: Array<{ nodeKind: string; nodeId: number }>;
      assignedToUserId: number;
      title?: string;
      description?: string;
      priority?: string;
      dueAt?: string;
    }
  ): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/tasks/confirm-nodes`, payload);
  },

  getProjectConfirmationSummary: async (
    projectId: string,
    params?: { branch?: string }
  ): Promise<any> => {
    return http.get<any>(
      `/projects/${projectId}/confirmation-summary`,
      params
    );
  },

  listNotifications: async (): Promise<any[]> => {
    return http.get<any[]>('/me/notifications');
  },

  markNotificationsRead: async (notificationIds?: number[]): Promise<any> => {
    return http.put<any>('/me/notifications/read', { notificationIds });
  },

  getProjectLLMConfig: async (projectId: string): Promise<any> => {
    return http.get<any>(`/projects/${projectId}/llm-config`);
  },

  updateProjectLLMConfig: async (
    projectId: string,
    payload: { api_url: string; api_key: string; model_name: string }
  ): Promise<any> => {
    // Convert to snake_case payload for backend
    return http.put<any>(`/projects/${projectId}/llm-config`, payload);
  },

  deleteProjectLLMConfig: async (projectId: string): Promise<any> => {
    return http.delete<any>(`/projects/${projectId}/llm-config`);
  },

  testProjectLLMConfig: async (
    projectId: string,
    payload: { api_url: string; api_key: string; model_name: string }
  ): Promise<any> => {
    return http.post<any>(`/projects/${projectId}/llm-config/test`, payload);
  },

  getProjectConfiguration: async (projectId: string): Promise<any> => {
    const config = await http.get<any>(`/projects/${projectId}/configuration`);
    if (config) {
      config.contentLocale = config.content_locale;
    }
    return config;
  },

  updateProjectConfiguration: async (projectId: string, payload: { content_locale: string | null }): Promise<any> => {
    const config = await http.put<any>(`/projects/${projectId}/configuration`, payload);
    if (config) {
      config.contentLocale = config.content_locale;
    }
    return config;
  },

  updateProjectGenerationStrategies: async (projectId: string, payload: any): Promise<any> => {
    return http.put<any>(`/projects/${projectId}/configuration/generation-strategies`, payload);
  },

  deleteProjectGenerationStrategies: async (projectId: string): Promise<any> => {
    return http.delete<any>(`/projects/${projectId}/configuration/generation-strategies`);
  },

  updateProjectKnowledgeConfig: async (projectId: string, payload: { enabled: boolean }): Promise<any> => {
    return http.put<any>(`/projects/${projectId}/configuration/knowledge`, payload);
  },

  // Knowledge Workspace management
  createKnowledgeWorkspace: async (): Promise<KnowledgeWorkspace> => {
    return http.post<KnowledgeWorkspace>('/knowledge_workspaces');
  },
  listWorkspaceDocuments: async (workspaceId: string): Promise<KnowledgeDocument[]> => {
    return http.get<KnowledgeDocument[]>(`/knowledge_workspaces/${workspaceId}/documents`);
  },
  uploadWorkspaceDocument: async (workspaceId: string, file: File): Promise<KnowledgeDocument> => {
    const formData = new FormData();
    formData.append('file', file);
    return http.post<KnowledgeDocument>(`/knowledge_workspaces/${workspaceId}/documents`, formData);
  },
  deleteWorkspaceDocument: async (workspaceId: string, documentId: string): Promise<void> => {
    await http.delete(`/knowledge_workspaces/${workspaceId}/documents/${documentId}`);
  },
  retryWorkspaceDocument: async (workspaceId: string, documentId: string): Promise<KnowledgeDocument> => {
    return http.post<KnowledgeDocument>(`/knowledge_workspaces/${workspaceId}/documents/${documentId}/retry`);
  },

  // Project-level Knowledge management
  listProjectDocuments: async (projectId: string): Promise<KnowledgeDocument[]> => {
    return http.get<KnowledgeDocument[]>(`/projects/${projectId}/knowledge/documents`);
  },
  uploadProjectDocument: async (projectId: string, file: File): Promise<KnowledgeDocument> => {
    const formData = new FormData();
    formData.append('file', file);
    return http.post<KnowledgeDocument>(`/projects/${projectId}/knowledge/documents`, formData);
  },
  deleteProjectDocument: async (projectId: string, documentId: string): Promise<void> => {
    await http.delete(`/projects/${projectId}/knowledge/documents/${documentId}`);
  },
  retryProjectDocument: async (projectId: string, documentId: string): Promise<KnowledgeDocument> => {
    return http.post<KnowledgeDocument>(`/projects/${projectId}/knowledge/documents/${documentId}/retry`);
  },
  patchProjectDocument: async (projectId: string, documentId: string, payload: { ai_enabled: boolean }): Promise<KnowledgeDocument> => {
    return http.patch<KnowledgeDocument>(`/projects/${projectId}/knowledge/documents/${documentId}`, payload);
  },
  getKnowledgeConfig: async (): Promise<{ enabled: boolean }> => {
    return http.get<{ enabled: boolean }>('/knowledge/config');
  },

  // ============ Version Control ============
  listBranches: async (projectId: string): Promise<BranchSummary[]> => {
    return http.get<BranchSummary[]>(`/projects/${projectId}/branches`);
  },
  createBranch: async (
    projectId: string,
    payload: { name: string; description?: string; source_commit_public_id?: string; source_branch_public_id?: string }
  ): Promise<BranchSummary> => {
    return http.post<BranchSummary>(`/projects/${projectId}/branches`, payload);
  },
  getBranchDetail: async (projectId: string, branchRef: string): Promise<BranchSummary> => {
    return http.get<BranchSummary>(`/projects/${projectId}/branches/${branchRef}`);
  },
  transferBranchResponsibility: async (
    projectId: string,
    branchRef: string,
    responsibleUserId: number
  ): Promise<BranchSummary> => {
    return http.patch<BranchSummary>(`/projects/${projectId}/branches/${branchRef}/responsible`, {
      responsible_user_id: responsibleUserId,
    });
  },
  listCommits: async (
    projectId: string,
    params?: { branch?: string; all?: boolean; limit?: number; offset?: number }
  ): Promise<CommitListResponse> => {
    // http.get 的第二参数即查询参数记录，直接透传。
    return http.get<CommitListResponse>(`/projects/${projectId}/commits`, params);
  },
  createCommit: async (
    projectId: string,
    payload: CommitCreateRequest
  ): Promise<CommitDetail> => {
    return http.post<CommitDetail>(`/projects/${projectId}/commits`, payload);
  },
  getCommitDetail: async (projectId: string, commitRef: string): Promise<CommitDetail> => {
    return http.get<CommitDetail>(`/projects/${projectId}/commits/${commitRef}`);
  },
  revertCommit: async (
    projectId: string,
    commitRef: string,
    payload?: { branch_ref?: string; message?: string }
  ): Promise<CommitDetail> => {
    return http.post<CommitDetail>(`/projects/${projectId}/commits/${commitRef}/revert`, payload);
  },
  getSemanticDiff: async (
    projectId: string,
    params?: {
      base_ref?: string;
      target_ref?: string;
      branch?: string;
      entity_type?: string;
      change_type?: string;
      limit?: number;
      offset?: number;
    }
  ): Promise<DiffResult> => {
    return http.get<DiffResult>(`/projects/${projectId}/diff`, params);
  },
  getEntityDiff: async (
    projectId: string,
    entityUuid: string,
    params?: { base_ref?: string; target_ref?: string; branch?: string }
  ): Promise<EntityDiffResult> => {
    return http.get<EntityDiffResult>(`/projects/${projectId}/diff/entities/${entityUuid}`, params);
  },

  // ============ Merge Requests ============
  previewMergeRequest: async (
    projectId: string,
    payload: { source_branch_public_id: string; target_branch_public_id: string }
  ): Promise<{ merge_base_public_id?: string | null; source_head_public_id?: string | null; target_head_public_id?: string | null; diff_summary: { total_added: number; total_removed: number; total_modified: number } }> => {
    return http.post(`/projects/${projectId}/merge-requests/preview`, payload);
  },
  createMergeRequest: async (projectId: string, payload: MergeRequestCreateRequest): Promise<MergeRequestDetail> => {
    return http.post<MergeRequestDetail>(`/projects/${projectId}/merge-requests`, payload);
  },
  listMergeRequests: async (
    projectId: string,
    params?: { status?: string; limit?: number; offset?: number }
  ): Promise<MergeRequestListResponse> => {
    return http.get<MergeRequestListResponse>(`/projects/${projectId}/merge-requests`, params);
  },
  getMergeRequestDetail: async (projectId: string, mrRef: string): Promise<MergeRequestDetail> => {
    return http.get<MergeRequestDetail>(`/projects/${projectId}/merge-requests/${mrRef}`);
  },
  addMergeRequestComment: async (
    projectId: string,
    mrRef: string,
    payload: MergeCommentCreateRequest
  ): Promise<MergeCommentResponse> => {
    return http.post<MergeCommentResponse>(`/projects/${projectId}/merge-requests/${mrRef}/comments`, payload);
  },
  reviewMergeRequest: async (
    projectId: string,
    mrRef: string,
    payload: MergeReviewRequest
  ): Promise<MergeReviewResponse> => {
    return http.post<MergeReviewResponse>(`/projects/${projectId}/merge-requests/${mrRef}/review`, payload);
  },
  closeMergeRequest: async (projectId: string, mrRef: string): Promise<{ status: string; mr_public_id: string; new_status: string }> => {
    return http.post<{ status: string; mr_public_id: string; new_status: string }>(`/projects/${projectId}/merge-requests/${mrRef}/close`);
  },
  resolveMrComment: async (projectId: string, mrRef: string, commentId: number): Promise<MergeCommentResponse> => {
    return http.post<MergeCommentResponse>(`/projects/${projectId}/merge-requests/${mrRef}/comments/${commentId}/resolve`);
  },
  reopenMrComment: async (projectId: string, mrRef: string, commentId: number): Promise<MergeCommentResponse> => {
    return http.post<MergeCommentResponse>(`/projects/${projectId}/merge-requests/${mrRef}/comments/${commentId}/reopen`);
  },
  getMergePreview: async (
    projectId: string,
    mrRef: string,
    targetBranch?: string,
  ): Promise<MergePreviewResponse> => {
    const preview = await http.get<MergePreviewResponse>(
      `/projects/${projectId}/merge-requests/${mrRef}/merge-preview`,
    );
    // 合入写目标分支：预览返回的目标工作区修订就是合入前置版本。目标从未水合时
    // 也从这里取得依据，不用当前查看分支的修订代替。两个合入入口共用本路径。
    if (targetBranch && typeof preview?.target_model_revision === 'number') {
      primeRequestModelRevision(projectId, targetBranch, preview.target_model_revision);
    }
    return preview;
  },
  performMerge: async (
    projectId: string,
    mrRef: string,
    payload: MergeRequestPayload,
    targetBranch: string,
    targetModelRevision?: number | null,
  ): Promise<MergeResponse> => {
    // 合入写入 MR 目标分支：前置版本用本次预览同时给出的目标修订随请求显式携带，
    // 不从按分支共享的缓存取值。目标在预览后已推进时服务端返回 409，客户端不重试。
    return http.post<MergeResponse>(
      `/projects/${projectId}/merge-requests/${mrRef}/merge`,
      payload,
      {
        revisionTarget: {
          project: projectId,
          branch: targetBranch,
          // 预览没有给出目标修订时显式不带修订，由服务端拒绝，不用缓存代替。
          revision: targetModelRevision ?? null,
        },
      },
    );
  },
};

export const domainRuleApi = {
  list: async (
    projectId: string,
    params?: { branch?: string | null; confirmation_status?: string; origin?: string }
  ): Promise<{ rules: DomainRule[]; total: number }> => {
    const query = new URLSearchParams();
    if (params?.branch) query.append('branch', params.branch);
    if (params?.confirmation_status) query.append('confirmation_status', params.confirmation_status);
    if (params?.origin) query.append('origin', params.origin);
    const queryString = query.toString() ? `?${query.toString()}` : '';
    return http.get<{ rules: DomainRule[]; total: number }>(`/projects/${projectId}/rules${queryString}`);
  },

  get: async (projectId: string, ruleId: number, branch?: string | null): Promise<DomainRule> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    return http.get<DomainRule>(`/projects/${projectId}/rules/${ruleId}${query}`);
  },

  create: async (
    projectId: string,
    payload: {
      title: string;
      statement: string;
      origin?: RuleOrigin;
      confirmationStatus?: string;
      parentRuleId?: number | null;
    },
    branch?: string | null
  ): Promise<DomainRule> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    return http.post<DomainRule>(`/projects/${projectId}/rules${query}`, payload);
  },

  update: async (
    projectId: string,
    ruleId: number,
    payload: {
      title?: string;
      statement?: string;
      origin?: RuleOrigin;
      confirmationStatus?: string;
      parentRuleId?: number | null;
      lastSeenUpdatedAt?: string;
    },
    branch?: string | null
  ): Promise<DomainRule> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    return http.put<DomainRule>(`/projects/${projectId}/rules/${ruleId}${query}`, payload);
  },

  delete: async (projectId: string, ruleId: number, branch?: string | null): Promise<void> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    await http.delete(`/projects/${projectId}/rules/${ruleId}${query}`);
  },

  replaceTargetRules: async (
    projectId: string,
    payload: { targetKind: 'flow' | 'flow_step' | 'flow_transition'; targetLogicalUuid: string; ruleIds: number[] },
    branch?: string | null
  ): Promise<void> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    await http.put(`/projects/${projectId}/rules/associations${query}`, payload);
  },

  createLink: async (
    projectId: string,
    ruleId: number,
    payload: {
      targetKind: string;
      targetLogicalUuid: string;
      linkPurpose?: RuleLinkPurpose;
      contextText?: string;
    },
    branch?: string | null
  ): Promise<RuleLink> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    return http.post<RuleLink>(`/projects/${projectId}/rules/${ruleId}/links${query}`, payload);
  },

  deleteLink: async (
    projectId: string,
    ruleId: number,
    linkId: number,
    branch?: string | null
  ): Promise<void> => {
    const query = branch ? `?branch=${encodeURIComponent(branch)}` : '';
    await http.delete(`/projects/${projectId}/rules/${ruleId}/links/${linkId}${query}`);
  },

};
