"""화면을 덮은 공지 팝업 치우기.

2026-12-14 10:07, publ이 "새 publ 콘솔이 열렸어요" 팝업을 띄웠다. 그 레이어가
채팅 입력창 위를 덮어 클릭이 30초 막히다 죽었고, 그룹톡이 통째로 안 나갔다.
아티클 게시는 그룹톡 성공을 받아 돌게 돼 있어서 같이 멈췄다. 유료 구독자가
그날 치를 못 받았다. 대표님 카톡만 성공해서 10:15 점검은 "정상"이라고 했다.

첫 판은 모달 상자를 Playwright의 :visible로 찾고 그 안에서 button/a를 눌렀다.
둘 다 틀렸다. publ의 모달 껍데기는 :visible에 안 걸리고, 닫기 버튼은
<button>이 아니라 그냥 <div>다. 실제 화면으로 확인하고서야 알았다.

닫기 버튼은 허용 목록으로만, 글자가 정확히 같은 것만 누른다. 그 팝업에는
"새 콘솔로 가기"가 같이 있었는데 누르면 다른 화면으로 가버린다.
"""
import pipeline.notify_publ as np


class FakeText:
    def __init__(self, label, page):
        self.label, self.page = label, page

    @property
    def last(self): return self
    def count(self): return 1 if self.label in self.page.labels else 0
    def is_visible(self): return self.label in self.page.labels

    def click(self, **kw):
        self.page.clicks.append(self.label)
        self.page.overlay = False      # 눌렀으니 팝업이 사라진다


class FakePage:
    """publ 콘솔 흉내. 팝업 버튼은 <div>라서 태그로는 안 잡힌다."""

    def __init__(self, labels, overlay=True):
        self.labels, self.overlay, self.clicks = labels, overlay, []

    def evaluate(self, script): return self.overlay
    def get_by_text(self, label, exact=False): return FakeText(label, self)
    def wait_for_timeout(self, ms): pass
    def locator(self, sel): raise AssertionError("태그로 찾으면 안 된다 - div다")


def test_아는_닫기_버튼을_누른다():
    page = FakePage(["지금 콘솔 계속 쓰기", "새 콘솔로 가기"])
    np._dismiss_overlays(page)
    assert page.clicks == ["지금 콘솔 계속 쓰기"]
    assert page.overlay is False


def test_모르는_버튼은_안_누른다():
    """12/14 팝업의 '새 콘솔로 가기'가 이 자리다. 누르면 화면이 바뀐다."""
    page = FakePage(["새 콘솔로 가기", "자세히 보기"])
    np._dismiss_overlays(page)
    assert page.clicks == []


def test_팝업이_없으면_아무것도_안_한다():
    page = FakePage(["닫기"], overlay=False)
    np._dismiss_overlays(page)
    assert page.clicks == []


def test_터져도_발행을_막지_않는다():
    """거드는 장치다. 여기서 난 예외로 그날 치를 못 보내면 안 된다."""
    class Boom:
        def evaluate(self, s): raise RuntimeError("publ이 또 바뀌었다")
    np._dismiss_overlays(Boom())   # 예외가 밖으로 나오면 실패


def test_닫기_목록은_허용_목록이다():
    """금지 목록으로 하면 publ이 새로 만든 버튼을 누르게 된다."""
    assert "새 콘솔로 가기" not in np._OVERLAY_CLOSE
    assert "지금 콘솔 계속 쓰기" in np._OVERLAY_CLOSE


def test_입력창_클릭이_막히면_강제로_누른다():
    """팝업을 못 치운 날의 마지막 수단. 12/14에는 이게 없어서 죽었다."""
    import inspect
    src = inspect.getsource(np._send_message)
    assert "_dismiss_overlays(page)" in src
    assert "force=True" in src


def test_아티클_쪽도_같이_치운다():
    """그룹톡만 고치면 아티클이 같은 팝업에 걸린다. 같은 콘솔이다."""
    import inspect
    from pipeline import notify_publ_article as na
    assert "_dismiss_overlays" in inspect.getsource(na)


def test_아티클은_스크립트로도_돌아간다():
    """워크플로는 python pipeline/notify_publ_article.py 로 돈다.
    패키지 import만 써서 12/14 재시도가 ModuleNotFoundError로 죽었다."""
    import io
    src = io.open("pipeline/notify_publ_article.py", encoding="utf-8").read()
    assert "from notify_publ import _dismiss_overlays" in src
