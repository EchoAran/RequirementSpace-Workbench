from __future__ import annotations

import asyncio

from backend.api.modules.requirements_core.public import ScopeGenerationService
from backend.integration.skill_backed_services.kano_scope_adapter import KanoScopeAdapter
from backend.integration.skill_backed_services.llm_json_client import SyncSkillBackedLLMJsonClient
from backend.integration.skill_backed_services.skill_imports import import_skill_module


class BackendLLMKanoSkill:
    def __init__(self, kano_skill):
        self._kano_skill = kano_skill
        self._sync_llm_json_client = SyncSkillBackedLLMJsonClient()
        self._kano_skill._ask_json = self._sync_llm_json_client.ask_json

    def analyze(self, requirement_text, feature_tree):
        return self._kano_skill.analyze(requirement_text, feature_tree)


class SkillBackedScopeGenerationService(ScopeGenerationService):
    def __init__(self):
        super().__init__()
        kano_core = import_skill_module("kano-skill", "kano_skill.core")
        self._kano_skill = BackendLLMKanoSkill(kano_core.KanoSkill())
        self._adapter = KanoScopeAdapter()

    async def _generate_preview(
        self,
        generation_input,
        user_feedback: str | None,
    ) -> tuple[dict, dict]:
        """纯生成核心：只消费已物化的输入，不访问数据库、不保存草稿。"""
        requirement_text = generation_input.user_requirements
        if user_feedback:
            requirement_text = (
                f"{generation_input.user_requirements}\n\nUser feedback for regeneration:\n{user_feedback}"
            )

        feature_tree = self._adapter.build_kano_feature_tree(
            generation_input.leaf_feature_nodes
        )
        raw = await asyncio.to_thread(
            self._kano_skill.analyze,
            requirement_text,
            feature_tree,
        )

        scopes = self._adapter.to_current_scopes(
            kano_result=raw,
            leaf_features=generation_input.leaf_feature_nodes,
        )
        scopes = self._normalize_generated_scopes(
            raw={"scopes": scopes},
            leaf_feature_nodes=generation_input.leaf_feature_nodes,
        )

        draft_payload = {
            "project_id": generation_input.project_id,
            "scopes": scopes,
            "raw_kano": raw,
        }

        response_payload = self._build_response_payload(
            project_id=generation_input.project_id,
            draft_payload=draft_payload,
            feature_nodes=generation_input.leaf_feature_nodes,
        )

        return draft_payload, response_payload
