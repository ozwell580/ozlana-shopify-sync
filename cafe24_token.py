"""
카페24 API 토큰 관리
------------------------------------------------
- 카페24 Access Token 은 2시간, Refresh Token 은 14일 유효하고, Refresh 할 때마다 새 토큰 세트가 나옴.
- 토큰은 암호화해서 저장소의 cafe24_token.enc 에 보관 (공개 저장소라 평문 저장 금지).
- 암호 키는 시크릿 CAFE24_CLIENT_SECRET 에서 만들어서 따로 키를 관리하지 않아도 됨.
- 워크플로는 실행이 끝나면 바뀐 cafe24_token.enc 를 커밋해야 다음 실행에서 이어서 쓸 수 있음.
  (하루 두 번 돌면 14일 만료는 걱정 없음. 2주 넘게 멈추면 cafe24_auth 로 다시 발급)

환경변수: CAFE24_MALL_ID(기본 ozwell2026), CAFE24_CLIENT_ID, CAFE24_CLIENT_SECRET
"""

import base64
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests
from cryptography.fernet import Fernet, InvalidToken

MALL_ID = (os.environ.get("CAFE24_MALL_ID") or "ozwell2026").strip()
CLIENT_ID = os.environ.get("CAFE24_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("CAFE24_CLIENT_SECRET", "").strip()
TOKEN_FILE = os.environ.get("CAFE24_TOKEN_FILE", "cafe24_token.enc")
TOKEN_URL = f"https://{MALL_ID}.cafe24api.com/api/v2/oauth/token"


def _fernet():
    if not CLIENT_SECRET:
        sys.exit("CAFE24_CLIENT_SECRET 시크릿이 없습니다.")
    key = base64.urlsafe_b64encode(hashlib.sha256((CLIENT_SECRET + "|cafe24-token").encode()).digest())
    return Fernet(key)


def save(data):
    keep = {k: data.get(k) for k in ("access_token", "expires_at", "refresh_token",
                                     "refresh_token_expires_at", "scopes", "issued_at")}
    keep["saved_at"] = datetime.now(timezone.utc).isoformat()
    with open(TOKEN_FILE, "wb") as f:
        f.write(_fernet().encrypt(json.dumps(keep).encode()))


def load():
    if not os.path.exists(TOKEN_FILE):
        sys.exit(f"{TOKEN_FILE} 가 없습니다. 먼저 cafe24_auth 워크플로로 토큰을 발급하세요.")
    try:
        return json.loads(_fernet().decrypt(open(TOKEN_FILE, "rb").read()))
    except InvalidToken:
        sys.exit("토큰 파일을 풀 수 없습니다 (CAFE24_CLIENT_SECRET 이 바뀌었으면 cafe24_auth 로 다시 발급).")


def _post(form):
    if not CLIENT_ID:
        sys.exit("CAFE24_CLIENT_ID 시크릿이 없습니다.")
    auth = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    last = None
    for i in range(3):
        try:
            r = requests.post(TOKEN_URL, data=form, timeout=30, headers={
                "Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
        except requests.RequestException as e:
            last = e
            time.sleep(2 * (i + 1))
            continue
        if r.status_code == 200:
            return r.json()
        # 토큰 값은 로그에 남기지 않음
        last = f"HTTP {r.status_code} {r.text[:200]}"
        if r.status_code < 500:
            break
        time.sleep(2 * (i + 1))
    sys.exit(f"카페24 토큰 요청 실패: {last}")


def exchange_code(code, redirect_uri):
    data = _post({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})
    save(data)
    return data


def _expired(ts, margin_sec):
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return (t - datetime.now(timezone.utc)).total_seconds() < margin_sec
    except ValueError:
        return True


def access_token():
    """항상 refresh 해서 새 토큰 세트를 받고 파일에 저장 (Refresh Token 14일 만료를 계속 밀어냄)"""
    tok = load()
    if _expired(tok.get("refresh_token_expires_at"), 0):
        sys.exit("카페24 Refresh Token 이 만료됐습니다 (14일). cafe24_auth 워크플로로 다시 발급하세요.")
    data = _post({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
    save(data)
    print(f"카페24 토큰 갱신 완료 (Refresh Token 만료: {data.get('refresh_token_expires_at')})")
    return data["access_token"]
