"""국토부 위클리 브리핑 오케스트레이터 (매주 토요일 아침 실행).

흐름:
  1) 보도자료 목록 스캔 (최근 SCAN_PAGES 페이지, 조회수 포함)
  2) 조회수 임계값(VIEW_THRESHOLD)을 넘었고 아직 보고 안 한 게시물 선별
     - [장관동정] 등 의전성 게시물은 EXCLUDE_TITLE_RE로 제외
  3) 각 게시물: 상세 조회 → PDF 다운로드 → Claude 요약
  4) HTML 렌더 (index / latest / archive) + state/reported.json 갱신
  5) (--push) git commit + push
  6) 카카오톡 알림 (신규 건이 있을 때만)

멱등성: state/reported.json에 기록된 게시물은 다시 보고하지 않으므로
같은 날 여러 번 실행돼도 (Actions 백업 cron) 중복 보고·중복 비용이 없다.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import time
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline import export_inline, molit_client, notify_email, notify_kakao, render_report, signed_link  # noqa: E402
from pipeline import summarize as sm  # noqa: E402
from pipeline.select_rules import (  # noqa: E402
    CORE_TOPIC_RE,
    _is_core,
    _promote_overwhelming,
)

load_dotenv(override=True)
logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
WEEKDAYS_KR = ["월", "화", "수", "목", "금", "토", "일"]

STATE_PATH = ROOT / "state" / "reported.json"
PAGES_BASE = "https://rabbit-habbit.github.io/molit-daily"

# 기본값 — .env 또는 환경변수로 조정
# (참고: 2026-07 기준 최근 6주 최고 조회수는 ~5,200회. 10,000으로 올리면
#  거의 걸리는 게 없으니 VIEW_THRESHOLD로 조정할 것)
DEFAULT_THRESHOLD = int(os.environ.get("VIEW_THRESHOLD", "3000"))
DEFAULT_PAGES = int(os.environ.get("SCAN_PAGES", "12"))
DEFAULT_MAX_ITEMS = int(os.environ.get("MAX_ITEMS_PER_RUN", "5"))
# 등록 후 이 일수를 넘긴 글은 조회수가 기준을 넘어도 싣지 않음 ("이번 주" 컨셉 유지)
DEFAULT_MAX_AGE_DAYS = int(os.environ.get("MAX_AGE_DAYS", "14"))
# 신선한 글 완화 기준: 조회수는 1~2주에 걸쳐 쌓여서, 3,000 기준만 쓰면 좋은 글이
# 다음 주 토요일에야 잡힌다 (2026-07-25 실측: 7/14 보도가 7/25에 보고됨).
# 등록 FRESH_DAYS일 이내 글은 FRESH_THRESHOLD만 넘으면 바로 싣는다.
FRESH_DAYS = int(os.environ.get("FRESH_DAYS", "7"))
FRESH_THRESHOLD = int(os.environ.get("FRESH_THRESHOLD", "2000"))
# 의전성 게시물 제외 (조회수가 높아도 정책 실속 없음). 빈 문자열이면 필터 없음.
# 발행 최소 건수: 기준 통과가 이보다 적으면, 기준 미달이어도 조회수 상위
# 후보를 채워 넣는다 (2026-08-22 대표 결정 - 1건짜리 브리핑 방지).
MIN_ITEMS = int(os.environ.get("MIN_ITEMS", "2"))

EXCLUDE_TITLE_RE = os.environ.get(
    "EXCLUDE_TITLE_RE", r"^\[(장관|차관|위원장)?동정\]|^\[인사\]"
)
# 선정 규칙(핵심주제·조회수 압도 보장)은 pipeline/select_rules.py에 있다.
# 테스트에서 run.py를 import하면 anthropic·playwright까지 끌려와 느리다.


def _kst_now() -> datetime:
    return datetime.now(KST)


def _date_kr(dt: datetime) -> str:
    return f"{dt.year}년 {dt.month}월 {dt.day}일 {WEEKDAYS_KR[dt.weekday()]}요일"


# ── state ───────────────────────────────────────────────────────────


EDITORIAL_PATH = ROOT / "state" / "editorial.json"


def load_editorial(date_str: str) -> dict:
    """그날 발행분에 한해 대표가 지정한 강제 포함·제외 목록.

    형식: {"YYYY-MM-DD": {"include": [{"post_id": "...", "field_name": "주택토지"}],
                          "exclude": ["post_id", ...]}}
    선별 기준(VIEW_THRESHOLD 등)은 건드리지 않고 그 날짜 한 번만 적용된다.
    """
    if not EDITORIAL_PATH.exists():
        return {}
    try:
        return json.loads(EDITORIAL_PATH.read_text(encoding="utf-8")).get(date_str, {})
    except json.JSONDecodeError:
        logger.warning("editorial.json 손상 - 편집 지정 무시")
        return {}


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("state 파일 손상 — 새로 시작")
    return {"reported": {}}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ── git ─────────────────────────────────────────────────────────────


def _git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def _git_commit_push(date_str: str, *, dry_run: bool) -> bool:
    targets = ["docs/", "state/", "exports/"]
    status = _git(["status", "--porcelain", *targets]).stdout.strip()
    if not status:
        logger.info("git: 변경사항 없음 — skip")
        return False
    if dry_run:
        logger.info("git (dry-run) 변경 파일:\n%s", status)
        return False
    _git(["add", *targets])
    r = _git(["commit", "-m", f"chore: MOLIT brief {date_str}"])
    if r.returncode != 0:
        logger.error("git commit 실패: %s", r.stderr)
        return False
    push = _git(["push"])
    if push.returncode != 0:
        logger.error("git push 실패: %s", push.stderr)
        return False
    logger.info("✅ git push 완료")
    return True


# ── 메인 ────────────────────────────────────────────────────────────


def run(
    *,
    threshold: int = DEFAULT_THRESHOLD,
    pages: int = DEFAULT_PAGES,
    max_items: int = DEFAULT_MAX_ITEMS,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    weekly_guard: bool = False,
    send_email: bool = False,
    push: bool = False,
    dry_run_push: bool = False,
    notify: bool = True,
    save_intermediate: bool = True,
) -> dict | None:
    now = _kst_now()
    date_str = now.strftime("%Y-%m-%d")
    min_date = (now - timedelta(days=max_age_days)).strftime("%Y-%m-%d")
    logger.info(
        "=== 국토부 위클리 브리핑 (%s, 기준 %s회, 최근 %d일: %s~) ===",
        date_str, f"{threshold:,}", max_age_days, min_date,
    )
    out_dir = ROOT / "out"
    out_dir.mkdir(exist_ok=True)

    # Actions와 로컬이 번갈아 커밋해도 어긋나지 않도록 실행 전 동기화
    if push:
        pull = _git(["pull", "--rebase", "--autostash"])
        if pull.returncode != 0:
            logger.warning("git pull 실패 (계속 진행): %s", pull.stderr.strip())

    state = load_state()
    reported: dict = state.setdefault("reported", {})

    # 주간 가드: 최근 5일 내 발행했으면 skip (일/월 백업 스케줄이 중복 발행 안 하도록)
    if weekly_guard and state.get("last_published"):
        last_pub = datetime.fromisoformat(state["last_published"])
        if (now - last_pub).days < 5:
            logger.info(
                "이번 주(%s) 이미 발행됨 — 백업 실행 skip", last_pub.strftime("%m/%d")
            )
            return None

    # 1) 목록 스캔 (min_date보다 오래된 페이지에서 조기 종료)
    logger.info("[1/4] 보도자료 목록 스캔 중...")
    session = molit_client.make_session()
    # 이른 아침 WAF·점검으로 목록이 일시적으로 비어 오는 경우가 있어
    # (2026-11-14 08:37 실측) 빈 결과는 90초 간격으로 2회 더 재시도한다.
    rows = []
    for attempt in range(3):
        rows = molit_client.scan_pages(session, pages, min_date=min_date)
        if rows:
            break
        if attempt < 2:
            logger.warning("  목록이 비어 있음 - 90초 후 재시도 (%d/3)", attempt + 1)
            time.sleep(90)
            session = molit_client.make_session()  # WAF 쿠키 재발급
    if not rows:
        raise RuntimeError("목록을 하나도 읽지 못했습니다 (3회 모두 빈 응답 - 사이트 구조 변경/차단 의심)")
    max_views = max(r.views for r in rows)
    logger.info("  ✓ %d건 스캔 (최고 조회수 %s회)", len(rows), f"{max_views:,}")

    # 2) 선별: 임계값 초과 + 미보고 + 의전성 게시물 제외
    #    등록 FRESH_DAYS일 이내 신선한 글은 FRESH_THRESHOLD(완화 기준) 적용
    exclude_re = re.compile(EXCLUDE_TITLE_RE) if EXCLUDE_TITLE_RE else None
    fresh_min_date = (now - timedelta(days=FRESH_DAYS)).strftime("%Y-%m-%d")
    candidates = [
        r
        for r in rows
        if r.views >= (FRESH_THRESHOLD if r.date >= fresh_min_date else threshold)
        and r.date >= min_date
        and r.post_id not in reported
        and not (exclude_re and exclude_re.search(r.title))
    ]
    # 대출·부동산·공급 주제 우선, 그 안에서 조회수 내림차순
    candidates.sort(key=lambda r: (not _is_core(r), -r.views))

    # ★ 조회수 압도 항목 한 자리 보장 (2026-12-06 추가). 자세한 이유는
    #   _promote_overwhelming의 설명 참고.
    promoted = _promote_overwhelming(candidates, max_items)
    promoted_id = promoted.post_id if promoted is not None else None
    if promoted is not None:
        _cutoff = [r for r in candidates if _is_core(r)][max_items - 1].views
        logger.info(
            "  조회수 압도로 한 자리 보장: %s회 '%s' (%s) - 마지막 핵심 자리 %s회의 %.1f배",
            f"{promoted.views:,}",
            promoted.title[:40],
            promoted.field_name,
            f"{_cutoff:,}",
            promoted.views / _cutoff,
        )
        candidates.sort(
            key=lambda r: (not (_is_core(r) or r.post_id == promoted_id), -r.views)
        )

    # ★ 편집 지정 (state/editorial.json, 날짜 한정). 목록에 안 뜨는 "[참고]"
    #   자료나 기준 미달이라도 대표가 꼭 싣겠다고 한 글은 앞자리를 먼저 차지한다.
    editorial = load_editorial(date_str)
    excluded_ids = set(editorial.get("exclude", []))
    pinned_ids: set[str] = set()
    if excluded_ids:
        for r in candidates:
            if r.post_id in excluded_ids:
                logger.info("  - 편집 제외: %s", r.title)
        candidates = [r for r in candidates if r.post_id not in excluded_ids]
    forced = []
    for spec in editorial.get("include", []):
        pid = str(spec["post_id"])
        if pid in reported:
            logger.info("  편집 포함 %s: 이미 보고됨 - 건너뜀", pid)
            continue
        row = next((r for r in rows if r.post_id == pid), None)
        if row is None:
            row = molit_client.fetch_row(session, pid, spec.get("field_name", ""))
        if row is None:
            logger.error("  편집 포함 %s: 상세 페이지를 읽지 못함 - 빠짐", pid)
            continue
        if not row.field_name and spec.get("field_name"):
            row.field_name = spec["field_name"]
        logger.info("  + 편집 포함: %s (조회 %s회)", row.title, f"{row.views:,}")
        forced.append(row)
        pinned_ids.add(pid)
    if forced:
        candidates = forced + [r for r in candidates if r.post_id not in pinned_ids]

    skipped = len(candidates) - max_items if len(candidates) > max_items else 0
    candidates = candidates[:max_items]
    logger.info(
        "[2/4] 신규 화제 보도자료 %d건 선별%s",
        len(candidates),
        f" (백로그 {skipped}건은 다음 실행에)" if skipped > 0 else "",
    )
    if candidates and len(candidates) < MIN_ITEMS:
        prev_today = 0
        prev_path = ROOT / "out" / "report_data.json"
        if prev_path.exists():
            try:
                _prev = json.loads(prev_path.read_text(encoding="utf-8"))
                if _prev.get("date") == date_str:
                    prev_today = len(_prev.get("items", []))
            except (json.JSONDecodeError, KeyError):
                pass
        need = MIN_ITEMS - len(candidates) - prev_today
        if need > 0:
            picked = {r.post_id for r in candidates}
            pool = [
                r
                for r in rows
                if r.date >= min_date
                and r.post_id not in reported
                and r.post_id not in picked
                and r.post_id not in excluded_ids
                and not (exclude_re and exclude_re.search(r.title))
            ]
            pool.sort(key=lambda r: (not _is_core(r), -r.views))
            backfill = pool[:need]
            for r in backfill:
                logger.info("  + 최소 %d건 채우기: %s (조회 %s회, 기준 미달 포함)", MIN_ITEMS, r.title, f"{r.views:,}")
            candidates += backfill

    if not candidates:
        logger.info("  신규 없음 — 보고서 생성 skip. 다음 실행에서 다시 확인합니다.")
        state["last_run"] = now.isoformat()
        save_state(state)
        if push or dry_run_push:
            _git_commit_push(date_str, dry_run=dry_run_push)
        return None

    # 3) 상세 + PDF + 요약
    items = []
    for i, row in enumerate(candidates, 1):
        logger.info("[3/4] (%d/%d) %s", i, len(candidates), row.title)
        detail = molit_client.fetch_detail(session, row.post_id)
        pdf_att = detail.pdf_attachment
        pdf_bytes = None
        if pdf_att:
            pdf_bytes = molit_client.download_pdf(session, pdf_att["url"])
            logger.info(
                "  PDF: %s (%s)",
                pdf_att["name"],
                f"{len(pdf_bytes)/1e6:.1f}MB" if pdf_bytes else "다운로드 실패",
            )
        try:
            summary = sm.summarize_post(
                title=row.title,
                field_name=row.field_name,
                department=detail.department,
                date=row.date,
                views=row.views,
                pdf_bytes=pdf_bytes,
                body_text=detail.body_text,
            )
        except Exception as exc:
            logger.error("  요약 실패 — 이 건은 다음 실행에서 재시도: %s", exc)
            continue
        meta = summary.pop("_meta", {})
        logger.info(
            "  ✓ 요약 완료 (in=%s, out=%s tokens)",
            meta.get("input_tokens"), meta.get("output_tokens"),
        )
        items.append(
            {
                "post_id": row.post_id,
                "title": row.title,
                "field_name": row.field_name,
                "department": detail.department,
                "date": row.date,
                "views": row.views,
                "url": row.url,
                "pdf_url": pdf_att["url"] if pdf_att else None,
                "summary": summary,
            }
        )

    if not items:
        logger.warning("요약에 성공한 건이 없음 — 종료 (state 미변경, 다음 실행에서 재시도)")
        return None

    # 같은 날 이미 발행한 항목이 있으면 합쳐서 렌더 (재시도·추가 실행 시 덮어쓰기 방지)
    prev_path = out_dir / "report_data.json"
    if prev_path.exists():
        try:
            prev = json.loads(prev_path.read_text(encoding="utf-8"))
            if prev.get("date") == date_str:
                new_ids = {it["post_id"] for it in items}
                carried = [
                    it for it in prev.get("items", []) if it["post_id"] not in new_ids
                ]
                if carried:
                    logger.info("  기존 오늘자 %d건과 병합", len(carried))
                    items = carried + items
        except (json.JSONDecodeError, KeyError):
            pass
    # 지면 배열. 보장으로 올라온 항목도 핵심으로 본다 - 안 그러면 11,503회가
    # 2,468회 뒤에 깔린다.
    items.sort(
        key=lambda it: (
            it["post_id"] not in pinned_ids,
            not (
                CORE_TOPIC_RE.search(it["title"])
                or it["field_name"] == "주택토지"
                or it["post_id"] == promoted_id
            ),
            -it["views"],
        )
    )

    # 4) 렌더 + state 갱신
    logger.info("[4/4] HTML 렌더 + state 갱신...")
    report_data = {
        "date": date_str,
        "date_kr": _date_kr(now),
        "threshold": threshold,
        "scan": {"pages": pages, "posts_scanned": len(rows)},
        "items": items,
        "promo_url": os.environ.get("PROMO_URL", ""),  # 데일리 브리핑 오픈 알림 폼
        "generated_at": now.strftime("%Y-%m-%d %H:%M KST"),
    }
    if save_intermediate:
        (out_dir / "report_data.json").write_text(
            json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    # 뉴스레터 워크플로(별도 실행)가 읽을 수 있게 커밋되는 위치에도 저장
    (ROOT / "state" / "last_report.json").write_text(
        json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    html = render_report.render(report_data)
    paths = render_report.save(html, date_str)
    for label, p in paths.items():
        logger.info("  ✓ %s: %s", label, p.relative_to(ROOT))

    # 이메일 유입 전용 버전 (얼리버드 카드 포함) - 공개 링크와 분리
    mail_html = render_report.render(
        {**report_data, "promo_landing": notify_email.PROMO_LANDING_URL}
    )
    mail_dir = render_report.DOCS_DIR / "mail"
    mail_dir.mkdir(parents=True, exist_ok=True)
    (mail_dir / f"{date_str}.html").write_text(mail_html, encoding="utf-8")
    logger.info("  ✓ mail: docs/mail/%s.html", date_str)

    # 블로그 포스팅용 인라인 스타일 버전 (복사·붙여넣기 대응, 커밋됨)
    exp_dir = ROOT / "exports"
    exp_dir.mkdir(exist_ok=True)
    (exp_dir / f"briefing-{date_str}-inline.html").write_text(
        export_inline.render_inline(report_data), encoding="utf-8"
    )
    logger.info("  ✓ inline: exports/briefing-%s-inline.html", date_str)

    for it in items:
        reported[it["post_id"]] = {
            "title": it["title"],
            "date": it["date"],
            "views_at_report": it["views"],
            "reported_on": date_str,
        }
    state["last_run"] = now.isoformat()
    state["last_published"] = now.isoformat()
    save_state(state)

    # 5) git
    if push or dry_run_push:
        logger.info("[git] 커밋·푸시...")
        _git_commit_push(date_str, dry_run=dry_run_push)

    # 6) 카카오 알림 (서명 만료 링크 - 공개 Pages는 2026-08-19 폐쇄)
    if notify:
        url = signed_link.signed_brief_url("m", date_str)
        logger.info("[kakao] 알림 전송: %s", url)
        try:
            notify_kakao.notify_from_report(report_data, url)
            logger.info("  ✓ 카카오톡 알림 완료")
        except Exception as exc:
            logger.warning("  ⚠️  카카오톡 알림 실패 (보고서 자체는 정상): %s", exc)
            # 카톡이 조용히 끊기면 대표가 모를 수 있으니 메일로 경고
            try:
                notify_email.send_alert(
                    "⚠️ [국토부 브리핑] 카카오톡 알림 실패 - 확인 필요",
                    f"오늘({date_str}) 브리핑은 정상 발행됐지만 카카오톡 알림이 실패했어요.\n\n"
                    f"오류: {exc}\n\n"
                    f"KOE322(토큰 만료)라면 Claude에게 '카카오 재인증 하자'라고 요청하세요.\n"
                    f"브리핑: {url}",
                )
                logger.info("  ✓ 운영자 경고 메일 발송")
            except Exception as mail_exc:
                logger.warning("  경고 메일도 실패: %s", mail_exc)

    # 7) 뉴스레터 이메일 — 기본 OFF. 대표가 카톡으로 선 검토 후
    #    newsletter.yml 워크플로(또는 --send-email)로 별도 발송한다.
    if send_email and os.environ.get("NEWSLETTER_SHEET_CSV_URL"):
        url = signed_link.signed_brief_url("e", date_str)
        logger.info("[email] 뉴스레터 발송 중...")
        try:
            result = notify_email.send_newsletter(report_data, url)
            logger.info(
                "  ✓ 이메일: 성공 %d / 실패 %d", result["sent"], result["failed"]
            )
        except Exception as exc:
            logger.warning("  ⚠️  이메일 발송 실패 (보고서 자체는 정상): %s", exc)

    logger.info("=== 완료: %d건 보고 ===", len(items))
    return report_data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD, help="조회수 기준")
    parser.add_argument("--pages", type=int, default=DEFAULT_PAGES, help="스캔할 목록 페이지 수")
    parser.add_argument("--max-items", type=int, default=DEFAULT_MAX_ITEMS, help="1회 최대 보고 건수")
    parser.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS, help="등록 후 N일 지난 글 제외")
    parser.add_argument("--weekly-guard", action="store_true", help="최근 5일 내 발행했으면 skip (백업 스케줄용)")
    parser.add_argument("--send-email", action="store_true", help="발행 직후 뉴스레터도 즉시 발송 (기본: 선 검토 후 별도 발송)")
    parser.add_argument("--push", action="store_true", help="git commit + push 실행")
    parser.add_argument("--dry-run-push", action="store_true", help="git 변경사항 확인만")
    parser.add_argument("--no-notify", action="store_true", help="카카오톡 알림 비활성화")
    parser.add_argument("--no-save", action="store_true", help="중간 JSON 저장 안 함")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run(
            threshold=args.threshold,
            pages=args.pages,
            max_items=args.max_items,
            max_age_days=args.max_age_days,
            weekly_guard=args.weekly_guard,
            send_email=args.send_email,
            push=args.push,
            dry_run_push=args.dry_run_push,
            notify=not args.no_notify,
            save_intermediate=not args.no_save,
        )
    except Exception as exc:
        logger.exception("파이프라인 실패: %s", exc)
        sys.exit(1)
