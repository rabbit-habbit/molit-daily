"""publ.biz 관리자 콘솔 그룹 채팅방에 주간 국토부 정책 브리핑 링크 자동 게시.

Playwright 기반 브라우저 자동화 (publ은 공식 API 없음).

환경변수:
  PUBL_EMAIL     — 로그인 이메일 (필수)
  PUBL_PASSWORD  — 로그인 비밀번호 (필수)
  PUBL_ROOM_URL  — 게시할 그룹 채팅방 URL (선택, 기본값 아래 상수)
  PUBL_HEADLESS  — 'false' 하면 브라우저 창 표시 (디버깅용, 기본 true)

CLI:
  python pipeline/notify_publ.py --message "🐰 오늘 브리핑 → https://..."
  python pipeline/notify_publ.py --today   # date 기반 자동 메시지 생성
  python pipeline/notify_publ.py --date 2026-08-22
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=True)
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
SESSION_PATH = ROOT / ".publ_session.json"  # 로그인 세션 저장 (.gitignore)

LOGIN_URL = "https://console.publ.biz/"
DEFAULT_ROOM_URL = (
    "https://console.publ.biz/channels/L2NoYW5uZWxzLzIzMDY0"
    "/p-apps/D00003/chat/group/basic/rooms/bbe171db-83d3-42b1-8cc2-041d5dc0e395"
)
KST = timezone(timedelta(hours=9))
WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


def _kst_today_str() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


try:
    from pipeline.signed_link import check_url as signed_link_check
    from pipeline.signed_link import signed_brief_url
except ImportError:  # 스크립트 직접 실행 시 (python pipeline/notify_publ.py)
    from signed_link import check_url as signed_link_check
    from signed_link import signed_brief_url


def _message_for(date: datetime) -> str:
    """발행일 기반 그룹톡 메시지 (M/D 명시 · 서명 만료 링크)."""
    date_short = f"{date.month}/{date.day}"
    date_iso = date.strftime("%Y-%m-%d")
    url = signed_brief_url("m", date_iso)
    return (
        f"💚 [{date_short} 정책 브리핑] 이번 한 주의 국토부 주요 내용들 "
        f"(어떤 정책들이 나오고 있을까?)\n"
        f"→ {url}"
    )


def _today_message() -> str:
    return _message_for(datetime.now(KST))


def _perform_login(page, email: str, password: str) -> None:
    """publ 로그인. 이메일·비밀번호 form 자동 감지."""
    logger.info("로그인 페이지 이동: %s", LOGIN_URL)
    page.goto(LOGIN_URL, wait_until="networkidle")

    # 이메일 필드 (readonly·autofill 방지용 fake 필드 제외)
    email_input = page.locator(
        'input[type="email"]:not([readonly]), '
        'input[name="email"]:not([readonly]):not([name="removeEmail"]), '
        'input[autocomplete="username"]:not([readonly]), '
        'input[placeholder*="이메일"]:not([readonly]), '
        'input[placeholder*="아이디"]:not([readonly])'
    ).first
    email_input.wait_for(state="visible", timeout=15_000)
    email_input.click()
    page.wait_for_timeout(200)
    email_input.fill(email)
    page.wait_for_timeout(400)

    # publ이 2단계 로그인이면 여기서 "다음" 버튼을 눌러야 password 필드가 뜸
    next_btn = page.locator(
        'button:has-text("다음"), button:has-text("계속"), button:has-text("Next")'
    ).first
    if next_btn.count() > 0 and next_btn.is_visible():
        next_btn.click()
        page.wait_for_timeout(1_500)

    # 비밀번호 필드 (readonly·autofill 방지 fake 필드 제외 · name=removePassword 배제)
    pw_input = page.locator(
        'input[type="password"]:not([readonly]):not([name="removePassword"]):not([tabindex="-1"])'
    ).first
    pw_input.wait_for(state="visible", timeout=15_000)
    pw_input.click()
    page.wait_for_timeout(200)
    pw_input.fill(password)
    page.wait_for_timeout(300)

    # 로그인 버튼: type=submit 우선, "로그인" 텍스트 fallback
    submit_btn = page.locator('button[type="submit"]:visible').first
    if submit_btn.count() == 0:
        submit_btn = page.get_by_role("button", name="로그인").first
    submit_btn.click()

    # 로그인 후 URL 전환 대기 (console 대시보드로 이동)
    page.wait_for_load_state("networkidle", timeout=20_000)
    page.wait_for_timeout(1_500)
    if "login" in page.url.lower():
        raise RuntimeError(f"로그인 실패로 보임 · 현재 URL: {page.url}")
    logger.info("로그인 성공 → %s", page.url)


def _sent_mark() -> str:
    """발송 흔적 표식 문자열.

    워크플로의 중복 검사가 런 로그에서 이 문자열을 찾는다. 통째로 적어두면
    검사 스크립트 쪽에서도 같은 문제가 생기므로(런 로그에 스크립트가 그대로
    찍힌다) 양쪽 모두 글자를 끊어서 다룬다. 바꿀 때는 publ-post.yml의
    MARK 패턴도 같이 바꿀 것.
    """
    return "GROUPTALK" + "_SENT_MARK"


def _verify_links(message: str) -> None:
    """보낼 메시지 안의 서명 링크를 실제로 열어보고, 안 열리면 **안 보낸다.**

    2026-12-14에 로컬 .env의 LINK_SIGN_KEY가 실제 키와 달라서 서명이 틀린
    링크가 그룹톡으로 나갔다. 구독자가 누르자 "링크가 올바르지 않아요"(403)가
    떴다. publ 그룹 채팅은 보낸 메시지를 지울 수도 고칠 수도 없다. 그래서
    **안 보내고 멈추는 쪽이 싸다.** 못 보낸 것은 나중에 보낼 수 있지만,
    잘못 보낸 것은 영영 남는다.

    단, 네트워크가 안 되는 것(코드 0)은 서명이 틀린 것과 다르다. 그때는
    경고만 남기고 보낸다. 워커가 잠깐 안 뜬다고 그날 치를 통째로 거를
    수는 없다.
    """
    urls = re.findall(r"https://molit-proxy[^\s\"'<>]+", message)
    for url in urls:
        code, why = signed_link_check(url)
        if code == 200:
            logger.info("링크 확인: HTTP 200")
            continue
        if code == 0:
            logger.warning("링크를 확인하지 못했다 (%s) - 그래도 보낸다", why)
            continue
        raise RuntimeError(
            f"링크가 열리지 않아 보내지 않습니다: HTTP {code} ({why})\n  {url}\n"
            "  LINK_SIGN_KEY가 실제 키와 다를 수 있습니다. "
            "GitHub Actions가 만든 링크를 쓰세요."
        )


# publ이 콘솔에 공지 팝업을 띄우면 그 투명 레이어가 채팅 입력창 위를 덮는다.
# 2026-12-14 10:07에 "새 publ 콘솔이 열렸어요" 팝업이 떠서 그날 그룹톡이
# 통째로 안 나갔다. 입력창은 찾았는데 클릭이 30초 동안 막히다 죽었다
# (DesktopBasicModal ... intercepts pointer events). 아티클 게시는 그룹톡이
# 성공해야 돌게 돼 있어서 같이 멈췄고, 유료 구독자가 그날 치를 못 받았다.
#
# 닫기 버튼은 **허용 목록**으로만 누른다. 금지 목록으로 하면 publ이 새로
# 만든 버튼("새 콘솔로 가기" 같은 것)을 눌러 엉뚱한 데로 가버린다. 모르는
# 버튼은 안 누르는 쪽이 맞다.
_OVERLAY_CLOSE = ("닫기", "지금 콘솔 계속 쓰기", "계속 쓰기", "확인", "나중에")



def _dismiss_overlays(page) -> None:
    """화면을 덮은 공지 팝업을 치운다. 못 치워도 멈추지 않는다.

    ★ 여기서 난 예외로 발행을 막지 않는다. 이건 거드는 장치고, 못 치우면
      뒤의 강제 클릭이 받아낸다. 품질 장치가 발행을 막는 것은 어떤 품질
      문제보다 비싸다 (_revise_step에 적어둔 것과 같은 이유다).
    """
    try:
        _dismiss_overlays_inner(page)
    except Exception as exc:
        logger.warning("팝업 정리 중 무시한 오류: %s", str(exc).split("\n")[0])


def _dismiss_overlays_inner(page) -> None:
    # 팝업이 떠 있는지는 DOM으로 직접 본다. Playwright의 :visible 로 거르면
    # publ의 모달 껍데기가 안 잡혀 "팝업 없음"으로 끝난다 (첫 판이 그랬다).
    has_overlay = """() => Array.from(document.querySelectorAll(
        '[id*="Modal"],[class*="modal"],[class*="Modal"],[role="dialog"]'))
        .some(e => e.offsetParent !== null && e.getClientRects().length)"""
    for _ in range(3):
        if not page.evaluate(has_overlay):
            return
        clicked = False
        for label in _OVERLAY_CLOSE:
            # ★ publ의 팝업 버튼은 <button>이 아니라 그냥 <div>다. 태그로 찾으면
            #   못 찾는다. 글자가 **정확히** 같은 요소만 누른다. 부분 일치로
            #   하면 그 글자를 품은 바깥 상자까지 걸려 엉뚱한 데를 누른다.
            btn = page.get_by_text(label, exact=True).last
            try:
                if btn.count() and btn.is_visible():
                    logger.warning("공지 팝업을 닫는다: %s", label)
                    btn.click(timeout=5_000)
                    page.wait_for_timeout(1_200)
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            logger.warning("팝업이 떠 있는데 아는 닫기 버튼이 없다 - 강제 클릭에 맡긴다")
            return


def _send_message(page, room_url: str, message: str) -> None:
    logger.info("채팅방 이동: %s", room_url)
    page.goto(room_url, wait_until="networkidle")
    page.wait_for_timeout(1_500)  # 채팅 UI 로딩

    # 메시지 입력창: publ UI가 한/영 오갈 수 있어 다국어 placeholder 커버
    # (한글: "메시지를 입력해 주세요." · 영문: "Enter chat")
    input_box = page.locator(
        'textarea[placeholder*="메시지"], input[placeholder*="메시지"], '
        'textarea[placeholder*="Enter chat"], textarea[placeholder="Enter chat"], '
        'textarea[placeholder*="Type a message"], textarea[placeholder*="chat"], '
        '[contenteditable="true"]'
    ).first
    input_box.wait_for(state="visible", timeout=15_000)
    _dismiss_overlays(page)
    try:
        input_box.click(timeout=10_000)
    except Exception as exc:
        # 팝업을 못 치웠을 때의 마지막 수단. 여기서 포기하면 그날 치가 안 나간다.
        logger.warning("입력창 클릭이 막혔다 - 강제로 누른다: %s", str(exc).split("\n")[0])
        input_box.click(force=True, timeout=10_000)
    input_box.fill(message)
    page.wait_for_timeout(300)

    # 전송: Enter 시도 → 실패 시 전송 버튼 클릭
    try:
        input_box.press("Enter")
        page.wait_for_timeout(2_000)
    except Exception:
        pass

    # ★ 발송 흔적 표식. 다음 런의 중복 검사(.github/workflows/publ-post.yml의
    #   "이번 호 이미 보냈는지 확인")가 런 로그에서 이 줄을 찾는다.
    #
    #   Enter를 누른 뒤로는 메시지가 **이미 나갔을 수 있다.** 그래서 뒤에서
    #   무엇이 실패하든 표식을 먼저 남긴다. 2026-12-04에는 단계 결론만 보고
    #   판정했는데, 메시지가 나간 **직후에** 죽은 런은 결론이 failure라
    #   다음 런이 또 보낼 수 있었다.
    #
    #   표식의 뜻은 "보냈다"가 아니라 "보냈을 수 있다"다. Enter도 버튼도
    #   안 먹은 날에는 거짓으로 남고, 그날 발송이 하루 밀린다. 그건
    #   force=true로 복구된다. 두 번 보내는 쪽은 복구가 안 된다.
    print(_sent_mark(), flush=True)

    # Enter가 안 먹으면 (일부 에디터는 Enter=줄바꿈) 버튼 클릭
    # 이미 전송됐으면 input이 비어있을 것
    remaining = input_box.input_value() if hasattr(input_box, "input_value") else ""
    if remaining and message in remaining:
        logger.info("Enter로 전송 안 됨 · 전송 버튼 클릭 시도")
        send_btn = page.locator(
            'button[aria-label*="전송"], button[aria-label*="Send"], button[type="submit"]'
        ).first
        if send_btn.count() > 0:
            send_btn.click()
            page.wait_for_timeout(2_000)

    logger.info("메시지 전송 완료")


def post_daily(
    message: str,
    room_url: str | None = None,
    headless: bool = True,
    use_session: bool = True,
) -> None:
    """publ 채팅방에 메시지 게시.

    - 세션 파일 있으면 로그인 skip → 방으로 바로 이동
    - 세션 만료·오류 시 재로그인
    """
    from playwright.sync_api import sync_playwright  # 지연 import (설치 안 된 환경 배려)

    email = os.environ.get("PUBL_EMAIL")
    password = os.environ.get("PUBL_PASSWORD")
    if not email or not password:
        raise RuntimeError("PUBL_EMAIL / PUBL_PASSWORD 환경변수가 필요합니다.")

    room_url = room_url or os.environ.get("PUBL_ROOM_URL", DEFAULT_ROOM_URL)

    # ★ 브라우저를 열기 전에 막는다. 한 번 보내면 못 지운다.
    _verify_links(message)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        session_available = use_session and SESSION_PATH.exists()
        # publ은 브라우저 로케일에 따라 UI 언어를 바꿈 → 한글로 고정
        context_kwargs = {
            "viewport": {"width": 1280, "height": 900},
            "locale": "ko-KR",
            "extra_http_headers": {"Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5"},
        }
        if session_available:
            context_kwargs["storage_state"] = str(SESSION_PATH)
        context = browser.new_context(**context_kwargs)
        page = context.new_page()

        try:
            if session_available:
                logger.info("세션 파일 로드: %s", SESSION_PATH.name)
                page.goto(room_url, wait_until="networkidle")
                page.wait_for_timeout(1_500)
                # 세션 만료 감지: 로그인 페이지로 리다이렉트됐으면 재로그인
                if "login" in page.url.lower() or "console.publ.biz" not in page.url:
                    logger.warning("세션 만료 · 재로그인")
                    _perform_login(page, email, password)
                    page.goto(room_url, wait_until="networkidle")
                    page.wait_for_timeout(1_500)
            else:
                _perform_login(page, email, password)

            _send_message(page, room_url, message)

            # 세션 저장 (다음 실행에서 로그인 skip)
            context.storage_state(path=str(SESSION_PATH))
            logger.info("세션 저장: %s", SESSION_PATH.name)
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--message", help="게시할 텍스트")
    parser.add_argument("--today", action="store_true", help="오늘 날짜 기반 자동 메시지")
    parser.add_argument("--date", help="YYYY-MM-DD (해당 발행일 메시지)")
    parser.add_argument("--room-url", help="publ 방 URL override")
    parser.add_argument("--no-session", action="store_true", help="세션 파일 무시 · 매번 재로그인")
    parser.add_argument("--headed", action="store_true", help="브라우저 창 표시 (디버깅)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.date:
        message = _message_for(datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=KST))
    elif args.today:
        message = _today_message()
    elif args.message:
        message = args.message
    else:
        parser.error("--message · --today · --date 중 하나 필요")

    logger.info("메시지:\n%s\n", message)
    headless = not args.headed
    if os.environ.get("PUBL_HEADLESS", "").lower() == "false":
        headless = False

    post_daily(
        message=message,
        room_url=args.room_url,
        headless=headless,
        use_session=not args.no_session,
    )
    print("✅ publ 게시 완료")
