"""유료 브리핑 서명 만료 링크 생성 (Cloudflare Worker /brief 게이트와 쌍).

앱 코드: k = 경제 share-inline · m = 국토부 공개 인라인 · e = 국토부 이메일 전용(얼리버드 카드).
유효기간 기본 5일 (LINK_TTL_DAYS env로 조정, 점진 축소 예정 - 최종 목표 1일).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
import urllib.error
import urllib.request

WORKER_BASE = "https://molit-proxy.rabbit-habbit.workers.dev"


def signed_brief_url(app: str, date_iso: str) -> str:
    key = os.environ.get("LINK_SIGN_KEY", "")
    if not key:
        raise RuntimeError("LINK_SIGN_KEY 환경변수가 필요합니다 (서명 링크 생성용).")
    ttl_days = float(os.environ.get("LINK_TTL_DAYS", "5"))
    exp = int(time.time() + ttl_days * 86400)
    sig = hmac.new(key.encode(), f"{app}/{date_iso}/{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{WORKER_BASE}/brief/{app}/{date_iso}?e={exp}&s={sig}"


logger = logging.getLogger(__name__)

# 워커는 파이썬 기본 User-Agent(Python-urllib/..)를 403으로 막는다. 평범한
# UA로 보낸다. 대표님 정보는 아무것도 싣지 않는다.
_UA = "Mozilla/5.0 (link check)"


def check_url(url: str, tries: int = 3) -> tuple[int, str]:
    """만든 링크를 실제로 열어본다. (상태코드, 사유)를 돌려준다.

    0은 "응답을 못 받았다"는 뜻이다. 서명이 틀린 것과 네트워크가 끊긴 것은
    다르게 다뤄야 한다. 403은 확실한 사고고, 0은 알 수 없는 상태다.

    2026-12-14에 로컬 .env의 LINK_SIGN_KEY가 실제 키와 달라서, 서명이 틀린
    링크가 그룹톡으로 나갔다. 구독자가 누르자 "링크가 올바르지 않아요"가
    떴다. publ 그룹 채팅은 보낸 메시지를 지울 수도 고칠 수도 없어서 수습이
    안 됐다. 보내기 전에 한 번 열어보면 끝날 일이었다.
    """
    last = "응답 없음"
    for _ in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, "정상"
        except urllib.error.HTTPError as e:
            return e.code, "서명이 맞지 않거나 만료됐다" if e.code in (401, 403) else "열리지 않는다"
        except Exception as exc:  # 네트워크 문제
            last = str(exc)[:80]
    return 0, last
