"""아티클 중복 생성 차단 (publ-article 수동 재실행 경로).

2026-12-04에 같은 제목의 아티클이 두 개 올라갔다. 퍼블은 제목이 같아도
덮어쓰지 않고 새 글을 만들기 때문에, 워크플로가 두 번 걸리면 글도 두 개가
된다. `_create_article`은 그때도 `before_count`를 세고 있었지만 성공 판정에만
썼고 거절에는 쓰지 않았다. **세어놓고 안 쓴 것이 문제였다.**

여기서 고정하는 것은 두 가지다.
1. 같은 제목 글이 있으면 만들지 않는다 (AlreadyPosted)
2. 셀 수 없으면 만들지 않는다 (RuntimeError) - 안전 방향이 "안 만드는 쪽"
그리고 --force는 둘 다 건너뛴다.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pipeline.notify_publ_article import (
    AlreadyPosted,
    _count_articles_by_title,
    _create_article,
    _default_title,
)

KST = timezone(timedelta(hours=9))


class PastGate(Exception):
    """게이트를 통과해 실제 생성 단계로 들어갔다는 표시."""


class _Locator:
    def __init__(self, count):
        self._count = count

    def count(self):
        if self._count is None:
            raise RuntimeError("목록을 읽지 못했다")
        return self._count


class FakePage:
    """게이트 판정에 필요한 만큼만 흉내낸 page.

    locator()는 PastGate를 올린다. 게이트가 막았다면 여기까지 오지 않으므로,
    PastGate가 뜨는 것 자체가 "검사를 통과했다"는 증거가 된다.
    """

    url = "https://console.publ.biz/.../posts"

    def __init__(self, count, content_countable=True):
        self._count = count
        self._content_countable = content_countable
        self.goto_calls = 0

    def goto(self, url, **kw):
        self.goto_calls += 1

    def wait_for_timeout(self, ms):
        pass

    def get_by_text(self, text, **kw):
        return _Locator(self._count)

    def content(self):
        if not self._content_countable:
            raise RuntimeError("content()도 실패")
        return "제목" * 0  # 아무 것도 안 들어 있는 문서

    def locator(self, *a, **kw):
        raise PastGate()

    def wait_for_load_state(self, *a, **kw):
        pass


def _call(page, force=False):
    return _create_article(
        page, "💚 12/19 한 주의 정책 브리핑", "<p>본문</p>",
        Path("thumb.png"), Path("cover.png"), force=force,
    )


# ---------- 막아야 하는 경우 ----------

@pytest.mark.parametrize("existing", [1, 2, 5])
def test_같은_제목이_있으면_만들지_않는다(existing):
    page = FakePage(count=existing)
    with pytest.raises(AlreadyPosted) as e:
        _call(page)
    assert "이미" in str(e.value)
    # 복구 길을 메시지가 알려줘야 한다
    assert "--link-only" in str(e.value)
    assert "--force" in str(e.value)


def test_셀_수_없으면_만들지_않는다():
    # get_by_text도 실패하고 content()도 실패 → _count_articles_by_title이 -1
    page = FakePage(count=None, content_countable=False)
    assert _count_articles_by_title(page, "아무 제목") == -1

    page = FakePage(count=None, content_countable=False)
    with pytest.raises(RuntimeError) as e:
        _call(page)
    msg = str(e.value)
    assert "중복 검사를 못 했습니다" in msg
    assert "--force" in msg
    # AlreadyPosted가 아니다 - 이건 "모른다"이고 빨갛게 죽어야 한다
    assert not isinstance(e.value, AlreadyPosted)


# ---------- 통과해야 하는 경우 ----------

def test_없으면_만든다():
    page = FakePage(count=0)
    with pytest.raises(PastGate):
        _call(page)


@pytest.mark.parametrize("existing", [1, 3, None])
def test_force는_검사를_건너뛴다(existing):
    page = FakePage(count=existing, content_countable=False)
    with pytest.raises(PastGate):
        _call(page, force=True)


def test_dry_run은_검사하지_않는다():
    """dry-run은 생성 버튼을 누르기 전에 돌아간다 - 중복이 날 수 없다.

    이미 발행된 날의 렌더를 확인하려는 것을 막으면 디버깅 도구가 못 쓰게 된다.
    """
    page = FakePage(count=3)
    with pytest.raises(PastGate):
        _create_article(
            page, "💚 12/19 한 주의 정책 브리핑", "<p>본문</p>",
            Path("thumb.png"), Path("cover.png"), dry_run=True,
        )


# ---------- 세는 쪽 ----------

def test_get_by_text가_실패하면_content로_센다():
    page = FakePage(count=None, content_countable=True)
    # content()가 비어 있으므로 0
    assert _count_articles_by_title(page, "💚 12/19 한 주의 정책 브리핑") == 0


def test_제목은_날짜마다_달라서_부분일치로_섞이지_않는다():
    """제목이 겹치면 1일 글이 11일 글을 가리거나 그 반대가 된다.

    세는 쪽이 exact=False라서, 한 날의 제목이 다른 날 제목의 부분문자열이면
    엉뚱한 날 때문에 발행이 막힌다.
    """
    titles = [
        _default_title(datetime(2026, 12, d, tzinfo=KST))
        for d in range(1, 29)
    ]
    assert len(set(titles)) == len(titles)
    for a in titles:
        for b in titles:
            if a is not b:
                assert a not in b, f"{a!r}가 {b!r} 안에 들어 있다"
