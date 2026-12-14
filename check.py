"""u-SAINT 성적 알리미 (여러 계정).

- 계정마다 rusaint-cli 로 이번 학기 과목별 성적을 가져와 지난번과 비교
- 바뀌면 ntfy 로 "[이름] 학점 업데이트" 알림 (학점 내용은 알림에 안 넣음)
- 성적 데이터는 SITE_PASSWORD 로 암호화해서 data/grades.enc.json 에 커밋
  → 사이트(index.html)에서 비밀번호로 풀어서 봄
- 공개 저장소라 로그에는 성적을 절대 출력하지 않음
"""
import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

YEAR = os.environ.get("YEAR", "2026")
SEMESTER = os.environ.get("SEMESTER", "2")  # 1, summer, 2, winter
TOPIC = os.environ["NTFY_TOPIC"]
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
SITE_URL = os.environ.get("SITE_URL", "")
STATE_DIR = pathlib.Path("state")
DATA_FILE = pathlib.Path("data/grades.enc.json")
KDF_ITER = 250_000


# ---------- 공통 ----------
def push(title, message, priority=3, tags=None):
    payload = {"topic": TOPIC, "title": title, "message": message,
               "priority": priority, "tags": tags or []}
    if SITE_URL:  # 알림 누르면 비밀번호 입력 없이 바로 열리는 링크
        payload["click"] = SITE_URL + ("#k=" + quote(SITE_PASSWORD, safe="") if SITE_PASSWORD else "")
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20)


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False))


def accounts():
    out, i = [], 1
    while os.environ.get(f"ACC{i}_NAME"):
        acc = {"idx": i, "name": os.environ[f"ACC{i}_NAME"],
               "id": os.environ.get(f"ACC{i}_ID", ""), "pw": os.environ.get(f"ACC{i}_PW", "")}
        if acc["id"] and acc["pw"]:
            out.append(acc)
        else:
            print(f"계정 {i}: 아이디/비밀번호 Secret 이 비어 있어서 건너뜀")
        i += 1
    return out


def as_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return [data]


def key_of(item):
    if isinstance(item, dict):
        for k in ("code", "class_code", "course_code"):
            if item.get(k):
                return str(item[k])
        for k, v in item.items():
            if "name" in k.lower() and isinstance(v, str):
                return v
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


# ---------- 조회 ----------
def fetch(acc):
    env = dict(os.environ, SSO_ID=acc["id"], SSO_PASSWORD=acc["pw"])
    r = subprocess.run(
        ["rusaint", "--format", "json", "grades", "classes", "-y", YEAR, "-s", SEMESTER],
        capture_output=True, text=True, timeout=300, env=env,
    )
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()[-300:]
        raise RuntimeError(msg.replace(acc["id"], "***").replace(acc["pw"], "***"))
    out = r.stdout
    start = min([i for i in (out.find("["), out.find("{")) if i >= 0])
    return as_list(json.loads(out[start:]))


def check_account(acc):
    """계정 하나 확인. 보낼 알림 목록을 돌려줌."""
    path = STATE_DIR / f"acc{acc['idx']}.json"
    state = load_json(path, {"ok": None, "data": None})
    name = acc["name"]
    try:
        items = fetch(acc)
    except Exception as e:
        print(f"[계정{acc['idx']}] 조회 실패", file=sys.stderr)
        notes = []
        if state.get("ok") is not False:
            notes.append((f"[{name}] 조회 실패",
                          f"u-SAINT 조회가 안 돼요. 아이디/비밀번호나 접속 차단을 확인해 주세요.\n{str(e)[:200]}",
                          4, ["warning"]))
        state["ok"] = False
        save_json(path, state)
        return notes

    print(f"[계정{acc['idx']}] 조회 성공: {len(items)}과목")
    prev = state.get("data")
    notes = []
    if prev is None:
        notes.append((f"[{name}] 알리미 시작", f"{len(items)}과목 조회 성공. 학점 뜨면 알려줄게요.", 3, ["eyes"]))
    else:
        before = {key_of(i): i for i in as_list(prev)}
        if any(before.get(key_of(i)) != i for i in items):
            notes.append((f"[{name}] 학점 업데이트", "사이트에서 확인해보세요 👀", 5, ["tada"]))
    save_json(path, {"ok": True, "data": items})
    return notes


# ---------- 사이트 데이터 ----------
def encrypt(plaintext: bytes) -> dict:
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITER).derive(SITE_PASSWORD.encode())
    ct = AESGCM(key).encrypt(iv, plaintext, None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "iter": KDF_ITER, "salt": b64(salt), "iv": b64(iv), "ct": b64(ct)}


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def publish_site(accs):
    if not SITE_PASSWORD:
        return
    people = []
    for acc in accs:
        st = load_json(STATE_DIR / f"acc{acc['idx']}.json", {})
        people.append({"name": acc["name"], "items": st.get("data") or []})
    body = {"year": YEAR, "semester": SEMESTER, "people": people}
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    meta_path = STATE_DIR / "site.json"
    if load_json(meta_path, {}).get("hash") == digest and DATA_FILE.exists():
        return  # 바뀐 것 없음

    body["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S+09:00", time.gmtime(time.time() + 9 * 3600))
    save_json(DATA_FILE, encrypt(json.dumps(body, ensure_ascii=False).encode()))
    git("add", str(DATA_FILE))
    if git("commit", "-q", "-m", "update data").returncode == 0:
        git("pull", "-q", "--rebase")
        r = git("push", "-q")
        if r.returncode != 0:
            print("push 실패:", r.stderr[-300:], file=sys.stderr)
            return
    save_json(meta_path, {"hash": digest})
    print("사이트 데이터 갱신")


# ---------- 메인 ----------
def tick(accs):
    notes = []
    for acc in accs:
        try:
            notes += check_account(acc)
        except Exception as e:
            print(f"[계정{acc['idx']}] 오류: {e}", file=sys.stderr)
    try:
        publish_site(accs)  # 알림 누르면 바로 보이게 데이터 먼저 올림
    except Exception as e:
        print("사이트 데이터 오류:", e, file=sys.stderr)
    for n in notes:
        try:
            push(*n)
        except Exception as e:
            print("알림 전송 실패:", e, file=sys.stderr)


def main():
    accs = accounts()
    if not accs:
        sys.exit("등록된 계정이 없어요. Secrets 를 확인하세요.")
    interval = float(os.environ.get("INTERVAL_MINUTES", "3")) * 60
    run_for = float(os.environ.get("RUN_MINUTES", "55")) * 60
    start = time.time()
    while True:
        print(time.strftime("%H:%M:%S"), flush=True)
        tick(accs)
        if time.time() - start + interval > run_for:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
