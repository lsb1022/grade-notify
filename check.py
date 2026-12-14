"""u-SAINT 성적 변경 감지 → ntfy 푸시.

rusaint-cli 로 이번 학기 과목별 성적을 가져와 지난번 결과와 비교하고,
달라진 과목이 있으면 폰으로 알림을 보낸다.
"""
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

YEAR = os.environ.get("YEAR", "2026")
SEMESTER = os.environ.get("SEMESTER", "2")  # 1, summer, 2, winter
TOPIC = os.environ["NTFY_TOPIC"]
STATE = pathlib.Path("state/state.json")


def push(title, message, priority=3, tags=None):
    body = json.dumps({
        "topic": TOPIC, "title": title, "message": message,
        "priority": priority, "tags": tags or [],
    }).encode()
    req = urllib.request.Request("https://ntfy.sh/", data=body,
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20)


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {"ok": None, "data": None}


def save_state(s):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=1))


def as_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return [data]


def name_of(item):
    if isinstance(item, dict):
        for k, v in item.items():
            if "name" in k.lower() and isinstance(v, str):
                return v
    return str(item)[:40]


def key_of(item):
    if isinstance(item, dict):
        for k in ("code", "class_code", "course_code"):
            if item.get(k):
                return str(item[k])
    return name_of(item)


def fetch():
    r = subprocess.run(
        ["rusaint", "--format", "json", "grades", "classes", "-y", YEAR, "-s", SEMESTER],
        capture_output=True, text=True, timeout=300,
    )
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-500:])
    out = r.stdout
    return json.loads(out[out.index(next(c for c in out if c in "[{")):])


def check_once():
    state = load_state()
    try:
        data = fetch()
    except Exception as e:
        print("조회 실패:", e, file=sys.stderr)
        if state.get("ok") is not False:  # 실패 알림은 연속 실패 중 한 번만
            push("성적 알리미: 조회 실패",
                 f"u-SAINT 조회가 안 돼요. 로그인 정보나 접속 차단을 확인해 주세요.\n{str(e)[:300]}",
                 priority=4, tags=["warning"])
        state["ok"] = False
        save_state(state)
        return

    items = as_list(data)
    # 공개 저장소에서는 로그가 공개되므로 성적 내용은 출력하지 않는다
    print(f"조회 성공: {len(items)}과목")

    prev = state.get("data")
    if prev is None:
        push("성적 알리미 시작",
             f"{YEAR}-{SEMESTER}학기 {len(items)}과목 조회 성공. 바뀌면 알려줄게요.",
             tags=["eyes"])
    else:
        before = {key_of(i): i for i in as_list(prev)}
        changed = []
        for i in items:
            old = before.get(key_of(i))
            if old != i:
                if isinstance(i, dict) and isinstance(old, dict):
                    diff = ", ".join(f"{k}: {old.get(k)!r}→{v!r}"
                                     for k, v in i.items() if old.get(k) != v)
                else:
                    diff = "새로 표시됨"
                changed.append(f"• {name_of(i)} ({diff})")
        if changed:
            push("🎉 성적 업데이트!", "\n".join(changed)[:3500], priority=5, tags=["tada"])

    save_state({"ok": True, "data": items})


def main():
    # 한 번 실행되면 RUN_MINUTES 동안 INTERVAL_MINUTES 간격으로 반복 확인
    interval = float(os.environ.get("INTERVAL_MINUTES", "3")) * 60
    run_for = float(os.environ.get("RUN_MINUTES", "55")) * 60
    start = time.time()
    while True:
        print(time.strftime("%H:%M:%S"), end=" ", flush=True)
        try:
            check_once()
        except Exception as e:  # 알림 전송 실패 등으로 루프가 죽지 않게
            print("오류:", e, file=sys.stderr)
        if time.time() - start + interval > run_for:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
