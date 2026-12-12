"""
시드니셀러 상품 판매중지 (상품 1,000개 한도 자리 만들기용)

- dry-run : 품절 상품 전체 목록과, 판매중지 대상(지정한 코드 중 지금 '품절'인 상품)을 리포트로만 저장
- apply   : 판매중지 대상을 실제로 판매중지(SUSPENSION)로 바꿈
- 대상은 '지금 품절 상태'인 상품만. 판매중이거나 재고가 있는 상품은 코드가 맞아도 건드리지 않음
- 판매중지는 셀러센터에서 언제든 판매중으로 되돌릴 수 있음

환경변수: SYDNEY_CLIENT_ID, SYDNEY_CLIENT_SECRET, NAVER_PROXY, MODE, CODES(쉼표/공백 구분)
결과: sydney_suspend_report.txt
"""

import base64
import json
import os
import re
import sys
import time

import bcrypt
import requests

API = "https://api.commerce.naver.com/external"
CLIENT_ID = os.environ.get("SYDNEY_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("SYDNEY_CLIENT_SECRET", "").strip()
PROXY = os.environ.get("NAVER_PROXY", "").strip()
PROXIES = {"http": PROXY, "https": PROXY} if PROXY else None
MODE = os.environ.get("MODE", "dry-run").strip()
CODES = {c.strip().upper() for c in re.split(r"[,\s]+", os.environ.get("CODES", "")) if c.strip()}
OUT = "sydney_suspend_report.txt"

_tok = {"t": None, "at": 0}


def token():
    if _tok["t"] and time.time() - _tok["at"] < 2400:
        return _tok["t"]
    ts = str(int(time.time() * 1000))
    sign = base64.b64encode(bcrypt.hashpw(f"{CLIENT_ID}_{ts}".encode(), CLIENT_SECRET.encode())).decode()
    r = requests.post(f"{API}/v1/oauth2/token", data={
        "client_id": CLIENT_ID, "timestamp": ts, "client_secret_sign": sign,
        "grant_type": "client_credentials", "type": "SELF"}, proxies=PROXIES, timeout=30)
    if r.status_code != 200:
        sys.exit(f"네이버 토큰 발급 실패: HTTP {r.status_code} {r.text[:300]}")
    _tok["t"], _tok["at"] = r.json()["access_token"], time.time()
    return _tok["t"]


def call(method, path, body=None):
    r = None
    for attempt in range(6):
        try:
            r = requests.request(method, f"{API}{path}", headers={
                "Authorization": f"Bearer {token()}", "Content-Type": "application/json"},
                data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                proxies=PROXIES, timeout=60)
        except requests.RequestException as e:
            print(f"  네트워크 오류 ({attempt + 1}차): {e}")
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 401:
            _tok["t"] = None
            continue
        return r
    return r


def list_products():
    items, page = [], 1
    while True:
        r = call("POST", "/v1/products/search", {"page": page, "size": 100})
        if r is None or r.status_code != 200:
            sys.exit(f"상품 목록 조회 실패: {getattr(r, 'status_code', '?')} {getattr(r, 'text', '')[:300]}")
        d = r.json()
        items += d.get("contents", [])
        if page >= (d.get("totalPages") or 1):
            return items
        page += 1
        time.sleep(0.3)


CODE_IN_NAME = re.compile(r"\b([A-Z]{1,3}\d{2,5}[A-Z]{0,4}|\d{5,6})\s*$")


def code_of(cp):
    c = (cp.get("sellerManagementCode") or "").strip().upper()
    if c:
        return c
    m = CODE_IN_NAME.search((cp.get("name") or "").strip().upper())
    return m.group(1) if m else ""


def main():
    if MODE not in ("dry-run", "apply"):
        sys.exit(f"MODE 는 dry-run 또는 apply: {MODE}")
    items = list_products()
    status_count, soldout, targets, skipped = {}, [], [], []
    for it in items:
        for cp in it.get("channelProducts") or []:
            st = cp.get("statusType")
            status_count[st] = status_count.get(st, 0) + 1
            code = code_of(cp)
            row = (it.get("originProductNo"), cp.get("channelProductNo"), code, st, cp.get("stockQuantity"), cp.get("name") or "")
            if st == "OUTOFSTOCK":
                soldout.append(row)
            if code in CODES:
                (targets if st == "OUTOFSTOCK" else skipped).append(row)

    counted = sum(v for k, v in status_count.items() if k in ("SALE", "WAIT", "OUTOFSTOCK"))
    lines = [f"모드: {MODE}",
             f"전체 상품 {len(items)}개 / 상태별 {json.dumps(status_count, ensure_ascii=False)}",
             f"한도에 잡히는 상품(판매중+판매대기+품절): {counted}개 (한도 1,000)",
             f"요청 코드 {len(CODES)}개 / 판매중지 대상(지금 품절) {len(targets)}개 / 품절이 아니라 건드리지 않음 {len(skipped)}개",
             f"요청 코드 중 시드니셀러에 없음: {', '.join(sorted(CODES - {r[2] for r in targets + skipped})) or '-'}",
             ""]
    ok = fail = 0
    lines.append("■ 판매중지 대상")
    for o, c, code, st, q, name in targets:
        msg = ""
        if MODE == "apply":
            r = call("PUT", f"/v1/products/origin-products/{o}/change-status", {"statusType": "SUSPENSION"})
            if r is not None and r.status_code == 200:
                ok += 1
                msg = " -> ✅ 판매중지"
            else:
                fail += 1
                msg = f" -> ❌ HTTP {getattr(r, 'status_code', '?')} {getattr(r, 'text', '')[:300]}"
            time.sleep(0.4)
        lines.append(f"  {code}  원상품 {o} / 상품 {c}  {name}{msg}")
    if MODE == "apply":
        lines.insert(4, f"판매중지 성공 {ok} / 실패 {fail}")
    lines.append("")
    lines.append("■ 요청 코드지만 품절이 아니라 그대로 둔 상품")
    for o, c, code, st, q, name in skipped:
        lines.append(f"  {code}  {st} 재고 {q}  상품 {c}  {name}")
    lines.append("")
    lines.append(f"■ 지금 품절인 상품 전체 ({len(soldout)}개)")
    for o, c, code, st, q, name in sorted(soldout, key=lambda x: x[2]):
        lines.append(f"  {code or '(코드없음)'}  상품 {c}  {name}")
    text = "\n".join(lines)
    print(text[:4000])
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main()
