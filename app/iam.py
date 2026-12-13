"""S2-IAM 身份、角色与数据范围的接口桩。

真实实现接入后，替换 `HeaderIAMStub`（对接点见 README）。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

ROLE_AUDITOR = "auditor"


@dataclass(frozen=True)
class UserContext:
    user_id: str
    org_id: str
    site_id: str
    roles: frozenset[str] = field(default_factory=frozenset)


class IAMClient:
    """身份与主管关系查询接口。"""

    def get_user(self, user_id: str) -> UserContext | None:  # pragma: no cover - 桩
        raise NotImplementedError

    def supervisors_of(self, user_id: str) -> set[str]:  # pragma: no cover - 桩
        raise NotImplementedError


class HeaderIAMStub(IAMClient):
    """从请求头与环境变量取身份的接口桩。

    - X-User-Id / X-Org-Id / X-Site-Id / X-User-Roles（逗号分隔）
    - 主管关系来自环境变量 SAI_IAM_SUPERVISOR_MAP（JSON：{user_id: [主管 id...]}）
    """

    def __init__(self, headers) -> None:
        self._headers = headers

    def get_user(self, user_id: str) -> UserContext | None:
        if not user_id:
            return None
        roles = frozenset(r.strip() for r in self._headers.get("X-User-Roles", "").split(",") if r.strip())
        return UserContext(
            user_id=user_id,
            org_id=self._headers.get("X-Org-Id", ""),
            site_id=self._headers.get("X-Site-Id", ""),
            roles=roles,
        )

    def supervisors_of(self, user_id: str) -> set[str]:
        raw = os.environ.get("SAI_IAM_SUPERVISOR_MAP", "")
        if not raw:
            return set()
        data = json.loads(raw)
        return {str(v) for v in data.get(user_id, [])}


class StaticIAMStub(IAMClient):
    """测试用内存实现。"""

    def __init__(self, users: dict[str, UserContext], supervisors: dict[str, set[str]] | None = None) -> None:
        self._users = users
        self._supervisors = supervisors or {}

    def get_user(self, user_id: str) -> UserContext | None:
        return self._users.get(user_id)

    def supervisors_of(self, user_id: str) -> set[str]:
        return set(self._supervisors.get(user_id, set()))


def can_download(user: UserContext, *, recording, iam: IAMClient) -> bool:
    """仅上传人、其主管与审计角色可下载，且必须在同一 org 数据范围内。"""
    if user.org_id != recording.org_id:
        return False
    uploader = getattr(recording, "uploader_id", None) or recording.created_by
    if user.user_id == uploader:
        return True
    if user.user_id in iam.supervisors_of(uploader):
        return True
    supervisor_id = getattr(recording, "supervisor_id", None)
    if supervisor_id and user.user_id == supervisor_id:
        return True
    return ROLE_AUDITOR in user.roles
