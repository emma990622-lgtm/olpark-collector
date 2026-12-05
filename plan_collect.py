"""
공연일 자동 수집 계획 — '지금 수집을 시작해야 하나, 몇 분 동안?'을 공연 일정에서 스스로 정한다.
(2026-12-05부터. 그전에는 collet.yml에 공연 날짜를 손으로 적었다.)

  일정 출처: olpark-traffic 저장소의 web/data/events.json (올림픽공원 공식 일정 + 예매처, 하루 두 번 자동 갱신)
  대상: KSPO DOME 공연이 있는 날
  수집 구간: 첫 회차 시작 260분 전 ~ 마지막 회차 시작 340분 뒤(관람시간이 길면 '관람시간 + 220분' 뒤까지)
  한 번에 최대 350분(GitHub 작업 한도 6시간)이라 여러 번 이어 받는다.
    - 이어 받는 경계는 '회차 시작 45분 뒤'(공연 중)에 오게 한다 → 관객이 빠져나가는 시간대에 빈칸이 생기지 않게.
  이미 수집 중인 실행이 있으면 새로 시작하지 않는다(GitHub API로 확인).

  실행: python3 plan_collect.py                 (예약 실행용: 수집 중인 실행이 있으면 0분)
        python3 plan_collect.py --self --plain  (수집 작업 안에서 다시 계산: 수집 중 확인을 건너뜀, "분 날짜 이름표" 한 줄 출력)
        PLAN_NOW="2026-12-05 13:40" python3 plan_collect.py --self --dry   (시험)
  출력: GITHUB_OUTPUT에 minutes, day, label, title / data/show_plan.json(그날 계획 기록, 현장 비교 스크립트가 읽음)
"""
import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
KST = dt.timezone(dt.timedelta(hours=9))
EVENTS_URL = "https://raw.githubusercontent.com/emma990622-lgtm/olpark-traffic/main/web/data/events.json"
PLAN_FILE = os.path.join(HERE, "data", "show_plan.json")
VENUE = "KSPO DOME"
PRE_MIN = 260       # 첫 회차 시작 몇 분 전부터
POST_MIN = 340      # 마지막 회차 시작 몇 분 뒤까지
SAFE_AFTER = 45     # 이어 받는 경계: 회차 시작 45분 뒤(공연 중)
CAP_MIN = 350       # 한 번에 최대
MIN_RUN = 15        # 이보다 짧게 남았으면 시작하지 않음
LABEL = "kspo"


def now_kst():
    fake = os.environ.get("PLAN_NOW")
    if fake:
        return dt.datetime.strptime(fake, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    return dt.datetime.now(KST)


def fetch_events():
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(EVENTS_URL, headers={"User-Agent": "olpark-collector"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # 못 받으면 저장해 둔 계획(show_plan.json)으로 간다
            last = e
            time.sleep(3 * (i + 1))
    print(f"[계획] 공연 일정을 못 받음: {last}", file=sys.stderr)
    return None


def day_plan(events, day):
    """그날 KSPO DOME 공연 → 수집 계획(없으면 None)"""
    shows = [e for e in events if e.get("date") == day and (e.get("venue") or "").strip() == VENUE and e.get("times")]
    if not shows:
        return None
    starts = sorted({t for e in shows for t in e["times"]})
    run = max([int(e["runMin"]) for e in shows if e.get("runMin")] or [0])
    base = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=KST)
    at = [base + dt.timedelta(hours=int(t[:2]), minutes=int(t[3:5])) for t in starts]
    ws = at[0] - dt.timedelta(minutes=PRE_MIN)
    we = at[-1] + dt.timedelta(minutes=max(POST_MIN, run + 220))
    return {"day": day, "venue": VENUE, "title": " / ".join(sorted({e["title"] for e in shows})), "starts": starts,
            "runMin": run or None, "runFrom": next((e.get("runFrom") for e in shows if e.get("runMin")), None),
            "windowStart": ws.strftime("%Y-%m-%d %H:%M"), "windowEnd": we.strftime("%Y-%m-%d %H:%M")}


def load_plans():
    try:
        return json.load(open(PLAN_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def minutes_for(plan, now):
    """이 계획에서 지금 시작하면 몇 분 받을지(구간 밖이면 0)"""
    p = lambda s: dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    ws, we = p(plan["windowStart"]), p(plan["windowEnd"])
    if not (ws <= now < we):
        return 0
    left = (we - now).total_seconds() / 60
    if left < MIN_RUN:
        return 0
    if left <= CAP_MIN:
        return int(left)
    base = dt.datetime.strptime(plan["day"], "%Y-%m-%d").replace(tzinfo=KST)
    safe = [base + dt.timedelta(hours=int(t[:2]), minutes=int(t[3:5]) + SAFE_AFTER) for t in plan["starts"]]
    cand = [(s - now).total_seconds() / 60 for s in safe]
    cand = [c for c in cand if MIN_RUN <= c <= CAP_MIN]
    return int(max(cand)) if cand else CAP_MIN


def others_running():
    """같은 수집 작업이 이미 돌고 있는지(자기 자신 제외). 확인을 못 하면 None"""
    repo, token, me = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_RUN_ID")
    if not (repo and token):
        return None
    n = 0
    for status in ("in_progress", "queued"):
        url = f"https://api.github.com/repos/{repo}/actions/workflows/collet.yml/runs?status={status}&per_page=20"
        try:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                                       "User-Agent": "olpark-collector"})
            with urllib.request.urlopen(req, timeout=20) as r:
                runs = json.loads(r.read().decode("utf-8")).get("workflow_runs", [])
        except Exception as e:
            print(f"[계획] 실행 중인 작업 확인 실패: {e}", file=sys.stderr)
            return None
        skip = {str(me), os.environ.get("IGNORE_RUN", "") or str(me)}      # IGNORE_RUN: 나를 부르고 끝나 가는 앞 실행
        n += sum(1 for x in runs if str(x.get("id")) not in skip)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--self", action="store_true", help="수집 작업 안에서 다시 계산(수집 중 확인을 건너뜀)")
    ap.add_argument("--dry", action="store_true", help="계획 파일을 쓰지 않음(시험)")
    ap.add_argument("--plain", action="store_true", help="표준 출력에 '분 날짜 이름표' 한 줄만(작업 스크립트용)")
    a = ap.parse_args()
    now = now_kst()
    today, yday = now.strftime("%Y-%m-%d"), (now - dt.timedelta(days=1)).strftime("%Y-%m-%d")

    plans = load_plans()
    before = json.dumps(plans, ensure_ascii=False, sort_keys=True)
    events = fetch_events()
    if events is not None:
        for day in (today, (now + dt.timedelta(days=1)).strftime("%Y-%m-%d")):
            p = day_plan(events, day)
            if p:
                keep = plans.get(day, {})
                p["firstSeen"] = keep.get("firstSeen") or now.strftime("%Y-%m-%d %H:%M")
                plans[day] = p
            # 일정에서 사라진 날은 지우지 않는다(이미 수집을 시작했을 수 있음). 기록만 남김.
            elif day in plans and not plans[day].get("goneAt"):
                plans[day]["goneAt"] = now.strftime("%Y-%m-%d %H:%M")
    changed = json.dumps(plans, ensure_ascii=False, sort_keys=True) != before
    if changed and not a.dry:
        os.makedirs(os.path.dirname(PLAN_FILE), exist_ok=True)
        with open(PLAN_FILE, "w", encoding="utf-8") as f:
            json.dump(plans, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")

    minutes, day, title = 0, "", ""
    for d in (yday, today):            # 자정을 넘긴 어제 공연의 뒷부분이 먼저
        p = plans.get(d)
        if p and not p.get("goneAt"):
            m = minutes_for(p, now)
            if m:
                minutes, day, title = m, d, p["title"]
                break
    why = "수집 구간 아님" if not minutes else f"{day} {title} · {minutes}분"
    if minutes and not a.self:
        n = others_running()
        if n:
            why, minutes = f"이미 수집 중인 실행 {n}개 → 새로 시작 안 함 ({why})", 0
    print(f"[계획] {now:%Y-%m-%d %H:%M} → {why}", file=sys.stderr if a.plain else sys.stdout)
    if a.plain:
        print(minutes, day or "-", LABEL if minutes else "-")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"minutes={minutes}\nday={day}\nlabel={LABEL if minutes else ''}\nplan_changed={'1' if changed else '0'}\n")


if __name__ == "__main__":
    main()
