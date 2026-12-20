"""보내기 전에 링크를 열어본다.

2026-12-14, 로컬 .env의 LINK_SIGN_KEY가 실제 키(GitHub Secret·Cloudflare
워커)와 달랐다. 그걸 모르고 로컬에서 서명 링크를 만들어 그룹톡으로 보냈고,
구독자가 누르자 "링크가 올바르지 않아요"(403)가 떴다.

**publ 그룹 채팅은 보낸 메시지를 지울 수도 고칠 수도 없다.** 콘솔에 삭제
UI 자체가 없다(그날 화면으로 확인). 그래서 잘못 보내면 수습이 안 된다.
보내기 전에 한 번 열어보면 끝날 일이었다.

안 보내고 멈추는 쪽이 싸다. 못 보낸 것은 나중에 보낼 수 있지만, 잘못
보낸 것은 영영 남는다.
"""
import pytest

import pipeline.notify_publ as np

GOOD = "🐰 브리핑\n→ https://molit-proxy.rabbit-habbit.workers.dev/brief/k/2026-12-14?e=1&s=aa"


def _fake(code, why="x"):
    return lambda url, **kw: (code, why)


def test_열리면_보낸다(monkeypatch):
    monkeypatch.setattr(np, "signed_link_check", _fake(200, "정상"))
    np._verify_links(GOOD)          # 예외가 나면 실패


def test_서명이_틀리면_안_보낸다(monkeypatch):
    """12/14에 난 일. 403이면 멈춘다."""
    monkeypatch.setattr(np, "signed_link_check", _fake(403, "서명이 맞지 않거나 만료됐다"))
    with pytest.raises(RuntimeError) as e:
        np._verify_links(GOOD)
    assert "403" in str(e.value)
    assert "LINK_SIGN_KEY" in str(e.value)


def test_네트워크_문제면_그래도_보낸다(monkeypatch):
    """워커가 잠깐 안 뜬다고 그날 치를 통째로 거를 수는 없다.
    서명이 틀린 것(4xx)과 응답을 못 받은 것(0)은 다르다."""
    monkeypatch.setattr(np, "signed_link_check", _fake(0, "timed out"))
    np._verify_links(GOOD)


def test_링크가_없으면_그냥_지나간다(monkeypatch):
    monkeypatch.setattr(np, "signed_link_check", _fake(403))
    np._verify_links("링크 없는 공지입니다")


def test_브라우저를_열기_전에_막는다():
    """보내고 나서 알아차리면 늦다. 지울 수 없는 메시지다."""
    import inspect
    src = inspect.getsource(np.post_to_group) if hasattr(np, "post_to_group") else None
    if src is None:
        import io
        src = io.open("pipeline/notify_publ.py", encoding="utf-8").read()
    i_guard = src.index("_verify_links(message)")
    i_browser = src.index("sync_playwright()")
    assert i_guard < i_browser, "링크 확인이 브라우저 실행보다 뒤에 있다"


def test_워커는_파이썬_기본_UA를_막는다():
    """UA를 안 바꾸면 멀쩡한 링크도 403으로 보여 매일 발송이 멈춘다."""
    import inspect
    from pipeline import signed_link as sl
    assert "Mozilla" in inspect.getsource(sl)
