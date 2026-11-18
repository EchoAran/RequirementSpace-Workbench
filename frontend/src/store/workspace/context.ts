export type WorkspacePage = '/what' | '/flow' | '/scope' | '/preview' | '/overview' | '/knowledge' | '/repo';

export type PendingGenerationConflict =
  | {
      action: 'generateActors';
      generationType: 'actor';
      existingGroupId: string;
      existingGroupLabel: string;
    }
  | {
      action: 'generateFeatures';
      generationType: 'feature';
      existingGroupId: string;
      existingGroupLabel: string;
    }
  | {
      action: 'generateFlows';
      generationType: 'flow';
      existingGroupId: string;
      existingGroupLabel: string;
    }
  | {
      action: 'generateRules';
      generationType: 'rule';
      existingGroupId: string;
      existingGroupLabel: string;
    }
  | {
      action: 'generateScope';
      generationType: 'scope';
      existingGroupId: string;
      existingGroupLabel: string;
    }
  | {
      action: 'generateScenarios';
      generationType: 'scenario';
      existingGroupId: string;
      existingGroupLabel: string;
      featureIds?: number[] | number;
    }
  | {
      action: 'generateAcceptanceCriteria';
      generationType: 'acceptance_criteria';
      existingGroupId: string;
      existingGroupLabel: string;
      scenarioIds?: number[];
    }
  | {
      action: 'refineFlow';
      generationType: 'flow_refinement';
      existingGroupId: string;
      existingGroupLabel: string;
      flowId?: number;
      focusStepId?: number;
      userFeedback?: string;
    };
