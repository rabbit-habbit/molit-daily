"""보도자료 선정 규칙 (순수 판정 로직만).

run.py에서 떼어냈다. run.py를 import하면 anthropic·playwright·premailer까지
끌려와 테스트가 느려서(OneDrive에 있는 venv라 더 느리다) 판정 규칙만 여기
모아 가볍게 import할 수 있게 했다. 동작은 바뀌지 않는다.
"""

from __future__ import annotations

import os
import re

# 핵심 관심 주제 - max_items 초과로 잘라낼 때 이 주제가 조회수와 무관하게 우선.
# (독자가 브리핑을 구독하는 이유: 대출·부동산·공급)
CORE_TOPIC_RE = re.compile(
    r"주택|부동산|공급|청약|분양|전세|임대|대출|보증|기금|택지|재건축|재개발"
    r"|정비사업|미분양|디딤돌|버팀목|공시가"
)

# 조회수가 압도적인 일반 주제에 한 자리를 내줄 때의 배수.
# 마지막 자리를 차지한 핵심주제 항목의 이 배수를 넘으면 한 자리 보장.
OVERWHELM_RATIO = float(os.environ.get("OVERWHELM_RATIO", "3"))


def _is_core(row) -> bool:
    return bool(CORE_TOPIC_RE.search(row.title) or row.field_name == "주택토지")


def _promote_overwhelming(candidates: list, max_items: int):
    """조회수가 압도적인 일반 주제 하나를 핵심주제로 올린다.

    핵심주제는 조회수와 무관하게 먼저 들어간다(_is_core). 그 규칙 때문에
    2026-12-05에 11,503회 "앞으로 10년, 대한민국 철도지도"(분야 도로철도)가
    2,468회 주택토지 항목에 밀려 잘렸다. 규칙대로 동작한 것이지만, 4.7배
    격차는 독자가 납득할 만한 것이 아니다.

    마지막 자리를 차지한 핵심주제 항목의 OVERWHELM_RATIO배를 넘는 일반
    항목이 있으면 그중 조회수 1위 **하나만** 올린다. 여러 개를 올리면
    핵심주제 우선이 무너진다 - 내주는 자리는 하나다.

    candidates는 (핵심 우선, 조회수 내림차순)으로 이미 정렬돼 있어야 한다.
    올릴 것이 없으면 None.
    """
    if len(candidates) <= max_items:
        return None  # 다 들어가므로 다툴 자리가 없다
    core = [r for r in candidates if _is_core(r)]
    if len(core) < max_items:
        return None  # 핵심주제가 자리를 못 채웠다 - 일반도 어차피 들어간다
    cutoff = core[max_items - 1].views  # 마지막 자리를 차지한 핵심 항목
    if cutoff <= 0:
        return None
    outsiders = [
        r
        for r in candidates
        if not _is_core(r) and r.views >= cutoff * OVERWHELM_RATIO
    ]
    if not outsiders:
        return None
    return max(outsiders, key=lambda r: r.views)
