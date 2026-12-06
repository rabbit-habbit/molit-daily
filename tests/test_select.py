"""선정 규칙: 핵심주제 우선 + 조회수 압도 항목 한 자리 보장.

2026-12-05에 11,503회 "앞으로 10년, 대한민국 철도지도"(분야 도로철도)가
2,468회 주택토지 항목에 밀려 잘렸다. 핵심주제는 조회수와 무관하게 먼저
들어가는 규칙이 그대로 동작한 결과였지만, 4.7배 격차는 독자가 납득할
만한 것이 아니다.

여기서 고정하는 것:
1. 마지막 핵심 자리의 3배를 넘는 일반 항목은 한 자리를 보장받는다
2. 보장은 **한 자리뿐이다** - 여러 개를 올리면 핵심주제 우선이 무너진다
3. 3배에 못 미치면 올리지 않는다 (핵심주제 우선이 기본이다)

pytest 없이도 돌아간다:  .venv/bin/python tests/test_select.py
"""

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.select_rules import OVERWHELM_RATIO, _is_core, _promote_overwhelming


@dataclass
class Row:
    post_id: str
    title: str
    field_name: str
    views: int
    date: str = "2026-12-01"


def _sorted(rows):
    """실제 코드와 같은 1차 정렬 (핵심 우선, 조회수 내림차순)."""
    return sorted(rows, key=lambda r: (not _is_core(r), -r.views))


def _final(rows, max_items=5):
    """선정 결과 제목 목록 (보장 반영 후 상한까지)."""
    cands = _sorted(rows)
    promoted = _promote_overwhelming(cands, max_items)
    pid = promoted.post_id if promoted else None
    if promoted is not None:
        cands.sort(key=lambda r: (not (_is_core(r) or r.post_id == pid), -r.views))
    return [r.title for r in cands[:max_items]]


# 2026-12-05 실제 후보 (state/last_report.json 두 판에서 가져옴)
REAL_1205 = [
    Row("a", "‘26년 10월 주택통계", "주택토지", 3564),
    Row("b", "‘26.6월말 기준 외국인 주택·토지 보유통계", "주택토지", 2845),
    Row("c", "청년 주거밀집지 허위·과장 부동산 광고 227건 적발", "주택토지", 2788),
    Row("d", "‘집값 띄우기’ 등 허위거래 막는다 미등기 아파트 1,518건 전수 조사", "주택토지", 2521),
    Row("e", "「은퇴자마을법」 하위법령 제정안 입법예고", "주택토지", 2468),
    Row("rail", "앞으로 10년, 대한민국 철도지도 어떻게 달라질까?", "도로철도", 11503),
    Row("g", "12월 17일부터 소규모 주거용건축물 양성화 시행", "건설", 3291),
    Row("h", "12월부터 13~18세 청소년도 모두의카드 이용 가능", "교통물류", 3254),
    Row("i", "‘26년 광역버스 준공영제 5개, 민영제 1개 노선 신설", "교통물류", 2281),
    Row("j", "「광주 자율주행 실증도시」 1호 차량", "모빌리티자동차", 2130),
]


def test_기본값은_3배():
    assert OVERWHELM_RATIO == 3.0


def test_1205_철도지도가_들어가고_1번_자리다():
    out = _final(REAL_1205)
    assert out[0] == "앞으로 10년, 대한민국 철도지도 어떻게 달라질까?", out
    assert len(out) == 5
    # 가장 약한 핵심주제(2,468회)가 밀려난다
    assert "「은퇴자마을법」 하위법령 제정안 입법예고" not in out, out


def test_1205_보장은_한_자리뿐이다():
    """3,291·3,254도 2,468보다 크지만 3배가 아니라 안 올라온다."""
    out = _final(REAL_1205)
    assert "12월 17일부터 소규모 주거용건축물 양성화 시행" not in out, out
    assert "12월부터 13~18세 청소년도 모두의카드 이용 가능" not in out, out
    # 철도지도 외 네 자리는 핵심주제가 조회수 순으로 채운다
    assert out[1:] == [
        "‘26년 10월 주택통계",
        "‘26.6월말 기준 외국인 주택·토지 보유통계",
        "청년 주거밀집지 허위·과장 부동산 광고 227건 적발",
        "‘집값 띄우기’ 등 허위거래 막는다 미등기 아파트 1,518건 전수 조사",
    ], out[1:]


def test_3배에_못_미치면_안_올린다():
    rows = [Row(str(i), f"주택 공급 {i}", "주택토지", 3000 - i) for i in range(6)]
    rows.append(Row("x", "철도 노선 확충", "도로철도", 2995 * 3 - 1))  # 2.99배
    assert _promote_overwhelming(_sorted(rows), 5) is None


def test_정확히_3배면_올린다():
    rows = [Row(str(i), f"주택 공급 {i}", "주택토지", 3000) for i in range(5)]
    rows.append(Row("x", "철도 노선 확충", "도로철도", 9000))  # 3.0배
    p = _promote_overwhelming(_sorted(rows), 5)
    assert p is not None and p.post_id == "x"


def test_여러_개가_3배를_넘어도_1위_하나만():
    rows = [Row(str(i), f"주택 공급 {i}", "주택토지", 2000) for i in range(5)]
    rows.append(Row("x", "철도 노선", "도로철도", 20000))
    rows.append(Row("y", "공항 확장", "항공", 9000))
    p = _promote_overwhelming(_sorted(rows), 5)
    assert p is not None and p.post_id == "x"
    out = _final(rows)
    assert out[0] == "철도 노선" and "공항 확장" not in out, out


def test_핵심주제가_자리를_못_채우면_보장이_필요없다():
    """일반 항목이 어차피 들어가므로 올릴 것이 없다."""
    rows = [Row(str(i), f"주택 공급 {i}", "주택토지", 3000) for i in range(3)]
    rows.append(Row("x", "철도 노선", "도로철도", 30000))
    rows.append(Row("y", "공항 확장", "항공", 2100))
    rows.append(Row("z", "리콜", "모빌리티자동차", 2050))
    assert _promote_overwhelming(_sorted(rows), 5) is None
    assert "철도 노선" in _final(rows)


def test_후보가_상한_이하면_아무것도_안_한다():
    rows = [Row(str(i), f"주택 공급 {i}", "주택토지", 3000) for i in range(2)]
    rows.append(Row("x", "철도 노선", "도로철도", 30000))
    assert _promote_overwhelming(_sorted(rows), 5) is None


def test_조회수가_0이어도_터지지_않는다():
    rows = [Row(str(i), f"주택 공급 {i}", "주택토지", 0) for i in range(6)]
    rows.append(Row("x", "철도 노선", "도로철도", 10))
    assert _promote_overwhelming(_sorted(rows), 5) is None


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except AssertionError as e:
                fails += 1
                print(f"  FAIL {name}: {e}")
    print(f"\n{'통과' if not fails else f'{fails}건 실패'}")
    sys.exit(1 if fails else 0)
