"""Derived stage activity from the current requirement model.

Stage activity answers whether the current workspace already contains real
requirement work for a stage. It is intentionally separate from stage unlock,
content completeness, gate findings, and preview readiness.
"""

from dataclasses import dataclass

from sqlalchemy import func, select

from backend.core.stage_gates.scope_statuses import SCOPE_DECISION_STATUSES
from backend.database.model import (
    ActorModel,
    BusinessObjectModel,
    DomainRuleModel,
    FeatureModel,
    FeatureRelationModel,
    FlowModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
)

from .loader import StageProgressData

SCOPE_START_KANO_STATUSES = frozenset({"generated", "skipped"})


@dataclass(frozen=True)
class StageContentPresence:
    what: bool
    how: bool
    scope: bool

    @property
    def has_any(self) -> bool:
        return self.what or self.how or self.scope


@dataclass(frozen=True)
class WorkspaceContentSignals:
    content: StageContentPresence
    has_actors: bool
    has_features: bool
    has_flows: bool
    has_leaf_features: bool
    has_scope_pending: bool
    is_scope_ready: bool

    @property
    def has_modeling_backbone(self) -> bool:
        return self.has_actors and self.has_features and self.has_flows


def what_content_present(
    *, actors: bool = False, features: bool = False,
    scenarios: bool = False, acceptance_criteria: bool = False,
) -> bool:
    return bool(actors or features or scenarios or acceptance_criteria)


def how_content_present(
    *, domain_rules: bool = False, business_objects: bool = False,
    flows: bool = False,
) -> bool:
    return bool(domain_rules or business_objects or flows)


def scope_content_present(
    *, scoped_features: bool = False, kano_status: str | None = None,
) -> bool:
    return bool(scoped_features or kano_status in SCOPE_START_KANO_STATUSES)


def what_has_content(data: StageProgressData) -> bool:
    """Any formal actor, feature, scenario, or acceptance criterion counts."""
    return what_content_present(
        actors=bool(data.what.actor_ids),
        features=bool(data.what.feature_ids),
        scenarios=bool(data.what.scenario_ids),
        acceptance_criteria=bool(data.what.acceptance_scenario_ids),
    )


def how_has_content(data: StageProgressData) -> bool:
    """Any formal rule, business object, or flow counts; confirmation is not required."""
    return how_content_present(
        domain_rules=data.how.has_domain_rules,
        business_objects=bool(data.how.business_object_ids),
        flows=bool(data.how.flow_ids),
    )


def scope_has_content(data: StageProgressData) -> bool:
    """Formal scope decisions or an applied/skipped Kano result count.

    Pending/default feature rows, unaccepted candidates, and decisions from
    another workspace are deliberately not part of this data.
    """
    return scope_content_present(
        scoped_features=bool(data.scoped_feature_ids),
        kano_status=data.kano_status,
    )


def stage_has_content(stage: str, data: StageProgressData) -> bool:
    if stage == "what":
        return what_has_content(data)
    if stage == "how":
        return how_has_content(data)
    if stage == "scope":
        return scope_has_content(data)
    return False


async def load_workspace_content_signals(session, workspaces: dict[int, tuple[int, str]]) -> dict[int, WorkspaceContentSignals]:
    """Bulk-load content/backbone/scope signals for project workspaces.

    One query per content category (not per project) keeps project lists free
    of N+1 stage lookups while preserving the same activity predicates used by
    StageProgress. ``workspaces`` maps workspace_id -> (project_id, kano_status).
    """
    if not workspaces:
        return {}
    workspace_ids = list(workspaces)
    project_ids = sorted({project_id for project_id, _ in workspaces.values()})
    expected_pairs = {
        workspace_id: (project_id, workspace_id)
        for workspace_id, (project_id, _kano_status) in workspaces.items()
    }

    async def pairs(model):
        stmt = (
            select(model.workspace_id, model.project_id)
            .where(
                model.workspace_id.in_(workspace_ids),
                model.project_id.in_(project_ids),
            )
            .distinct()
        )
        return {
            (project_id, workspace_id)
            for workspace_id, project_id in (await session.execute(stmt)).all()
        }

    actor_pairs = (await pairs(ActorModel)) & set(expected_pairs.values())
    business_object_pairs = (await pairs(BusinessObjectModel)) & set(expected_pairs.values())
    domain_rule_pairs = (await pairs(DomainRuleModel)) & set(expected_pairs.values())
    flow_pairs = (await pairs(FlowModel)) & set(expected_pairs.values())

    feature_rows = (
        await session.execute(
            select(FeatureModel.id, FeatureModel.workspace_id, FeatureModel.project_id)
            .where(
                FeatureModel.workspace_id.in_(workspace_ids),
                FeatureModel.project_id.in_(project_ids),
            )
        )
    ).all()
    feature_workspace: dict[int, int] = {}
    feature_ids_by_workspace: dict[int, set[int]] = {}
    valid_feature_ids: list[int] = []
    for feature_id, workspace_id, project_id in feature_rows:
        if expected_pairs.get(workspace_id) == (project_id, workspace_id):
            feature_workspace[feature_id] = workspace_id
            feature_ids_by_workspace.setdefault(workspace_id, set()).add(feature_id)
            valid_feature_ids.append(feature_id)
    parent_ids = set()
    if valid_feature_ids:
        parent_ids = set(
            (
                await session.execute(
                    select(FeatureRelationModel.parent_feature_id).where(
                        FeatureRelationModel.parent_feature_id.in_(valid_feature_ids),
                        FeatureRelationModel.child_feature_id.in_(valid_feature_ids),
                    )
                )
            ).scalars().all()
        )
    leaf_ids_by_workspace: dict[int, set[int]] = {}
    for feature_id, workspace_id in feature_workspace.items():
        if feature_id not in parent_ids:
            leaf_ids_by_workspace.setdefault(workspace_id, set()).add(feature_id)

    scenario_workspace: dict[int, int] = {}
    scenario_ids_by_workspace: dict[int, set[int]] = {}
    for scenario_id, workspace_id, project_id in (
        await session.execute(
            select(ScenarioModel.id, ScenarioModel.workspace_id, ScenarioModel.project_id)
            .where(
                ScenarioModel.workspace_id.in_(workspace_ids),
                ScenarioModel.project_id.in_(project_ids),
            )
        )
    ).all():
        if expected_pairs.get(workspace_id) == (project_id, workspace_id):
            scenario_workspace[scenario_id] = workspace_id
            scenario_ids_by_workspace.setdefault(workspace_id, set()).add(scenario_id)
    acceptance_workspaces: set[int] = set()
    for scenario_id, workspace_id in (
        await session.execute(
            select(ScenarioAcceptanceCriterionModel.scenario_id, ScenarioAcceptanceCriterionModel.workspace_id)
            .where(ScenarioAcceptanceCriterionModel.workspace_id.in_(workspace_ids))
        )
    ).all():
        if scenario_workspace.get(scenario_id) == workspace_id:
            acceptance_workspaces.add(workspace_id)

    scope_rows = (
        await session.execute(
            select(ScopeModel.feature_id)
            .join(FeatureModel, FeatureModel.id == ScopeModel.feature_id)
            .where(
                ScopeModel.workspace_id.in_(workspace_ids),
                FeatureModel.workspace_id.in_(workspace_ids),
                FeatureModel.project_id.in_(project_ids),
                func.lower(ScopeModel.status).in_(tuple(SCOPE_DECISION_STATUSES)),
            )
        )
    ).scalars().all()
    valid_scoped_feature_ids = set(scope_rows)
    scoped_workspaces = {
        feature_workspace[feature_id]
        for feature_id in valid_scoped_feature_ids
        if feature_id in feature_workspace
    }

    signals: dict[int, WorkspaceContentSignals] = {}
    for workspace_id, (project_id, kano_status) in workspaces.items():
        pair = (project_id, workspace_id)
        feature_ids_for_workspace = feature_ids_by_workspace.get(workspace_id, set())
        leaf_ids = leaf_ids_by_workspace.get(workspace_id, set())
        scoped_for_workspace = valid_scoped_feature_ids & feature_ids_for_workspace
        signals[workspace_id] = WorkspaceContentSignals(
            content=StageContentPresence(
                what=what_content_present(
                    actors=pair in actor_pairs,
                    features=bool(feature_ids_for_workspace),
                    scenarios=workspace_id in scenario_ids_by_workspace,
                    acceptance_criteria=workspace_id in acceptance_workspaces,
                ),
                how=how_content_present(
                    domain_rules=pair in domain_rule_pairs,
                    business_objects=pair in business_object_pairs,
                    flows=pair in flow_pairs,
                ),
                scope=scope_content_present(
                    scoped_features=workspace_id in scoped_workspaces,
                    kano_status=kano_status,
                ),
            ),
            has_actors=pair in actor_pairs,
            has_features=bool(feature_ids_for_workspace),
            has_flows=pair in flow_pairs,
            has_leaf_features=bool(leaf_ids),
            has_scope_pending=bool(leaf_ids) and any(
                feature_id not in scoped_for_workspace for feature_id in leaf_ids
            ),
            is_scope_ready=bool(leaf_ids) and all(
                feature_id in scoped_for_workspace for feature_id in leaf_ids
            ),
        )
    return signals


def workspace_content_signals_from_loaded(project, kano_status: str | None) -> WorkspaceContentSignals:
    """Build the same signals from already workspace-scoped ORM relationships."""
    features = list(getattr(project, "features", None) or [])
    feature_ids = {feature.id for feature in features}
    parent_ids = {
        relation.parent_feature_id
        for feature in features
        for relation in (getattr(feature, "child_relations", None) or [])
        if relation.child_feature_id in feature_ids
    }
    leaf_ids = {
        feature.id for feature in features if feature.id not in parent_ids
    }
    scoped_ids = {
        feature.id
        for feature in features
        if feature.scope is not None
        and str(feature.scope.status or "").strip().lower() in SCOPE_DECISION_STATUSES
    }
    actors = list(getattr(project, "actors", None) or [])
    scenarios = list(getattr(project, "scenarios", None) or [])
    if not scenarios:
        scenarios = [
            scenario for feature in features for scenario in (feature.scenarios or [])
        ]
    acceptance_present = any(
        bool(getattr(scenario, "acceptance_criteria", None)) for scenario in scenarios
    )
    business_objects = list(getattr(project, "business_objects", None) or [])
    flows = list(getattr(project, "flows", None) or [])
    domain_rules = list(getattr(project, "domain_rules", None) or [])
    return WorkspaceContentSignals(
        content=StageContentPresence(
            what=what_content_present(
                actors=bool(actors),
                features=bool(features),
                scenarios=bool(scenarios),
                acceptance_criteria=acceptance_present,
            ),
            how=how_content_present(
                domain_rules=bool(domain_rules),
                business_objects=bool(business_objects),
                flows=bool(flows),
            ),
            scope=scope_content_present(
                scoped_features=bool(scoped_ids),
                kano_status=kano_status,
            ),
        ),
        has_actors=bool(actors),
        has_features=bool(features),
        has_flows=bool(flows),
        has_leaf_features=bool(leaf_ids),
        has_scope_pending=bool(leaf_ids) and any(
            feature_id not in scoped_ids for feature_id in leaf_ids
        ),
        is_scope_ready=bool(leaf_ids) and all(
            feature_id in scoped_ids for feature_id in leaf_ids
        ),
    )
