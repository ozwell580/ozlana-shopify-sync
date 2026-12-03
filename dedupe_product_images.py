"""쇼피파이(AUSTEPS) 상품 사진 중복 정리 스크립트

같은 상품 안에 똑같은 사진이 여러 번 들어가 있으면, 가장 앞(위치가 빠른) 사진 1장만 남기고
나머지 중복 사진을 삭제한다.

- '똑같은 사진' 판단: 가로·세로 크기 + 원본 파일 용량 + 사진 내용(MD5)이 모두 같을 때만
- 다른 컬러 사진, 비슷하지만 다른 사진은 절대 지우지 않음
- 변형(컬러/사이즈)에 연결된 사진은 지우지 않음
- DRY_RUN=yes(기본값)이면 삭제하지 않고 몇 장이 지워질지만 보고 + dedupe_report.csv 저장
- DRY_RUN=no 일 때만 실제 삭제 (쇼피파이에서 삭제한 사진은 되돌릴 수 없음)

환경변수
- SHOPIFY_STORE, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET (main.py와 같은 시크릿)
- DRY_RUN       yes / no   (기본 yes)
- VENDOR        특정 브랜드만, 예 "AS UGG"  (비우면 전체 상품)
"""
import csv
import hashlib
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

SHOPIFY_STORE = (os.environ.get("SHOPIFY_STORE") or "").replace("https://", "").strip("/")
CLIENT_ID = os.environ.get("SHOPIFY_CLIENT_ID")
CLIENT_SECRET = os.environ.get("SHOPIFY_CLIENT_SECRET")
DRY_RUN = (os.environ.get("DRY_RUN") or "yes").strip().lower() not in ("no", "false", "0")
VENDOR = (os.environ.get("VENDOR") or "").strip()
API_VERSION = "2025-10"
GQL_URL = f"https://{SHOPIFY_STORE}/admin/api/{API_VERSION}/graphql.json"


def get_token():
    r = requests.post(f"https://{SHOPIFY_STORE}/admin/oauth/access_token",
                      json={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                            "grant_type": "client_credentials"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


HEADERS = {}


def gql(query, variables=None):
    for attempt in range(8):
        try:
            r = requests.post(GQL_URL, headers=HEADERS,
                              json={"query": query, "variables": variables or {}}, timeout=90)
            body = r.json()
        except Exception as e:
            print(f"  요청 예외 ({attempt + 1}차): {e}")
            time.sleep(3 * (attempt + 1))
            continue
        if body.get("errors"):
            if "THROTTLED" in str(body["errors"]):
                time.sleep(4)
                continue
            raise RuntimeError(str(body["errors"])[:500])
        cost = (body.get("extensions") or {}).get("cost", {}).get("throttleStatus", {})
        if cost and cost.get("currentlyAvailable", 1000) < 300:
            time.sleep(2)
        return body["data"]
    raise RuntimeError("요청 재시도 초과")


def list_products():
    q = """query($after: String, $q: String) {
      products(first: 250, after: $after, query: $q) {
        nodes { id handle title vendor mediaCount { count } }
        pageInfo { hasNextPage endCursor }
      } }"""
    out, after = [], None
    search = f"vendor:'{VENDOR}'" if VENDOR else None
    while True:
        d = gql(q, {"after": after, "q": search})["products"]
        out += d["nodes"]
        if not d["pageInfo"]["hasNextPage"]:
            return out
        after = d["pageInfo"]["endCursor"]


MEDIA_Q = """query($id: ID!, $after: String) {
  product(id: $id) {
    media(first: 100, after: $after) {
      nodes { id ... on MediaImage { image { url width height } originalSource { fileSize } } }
      pageInfo { hasNextPage endCursor }
    }
    variants(first: 100) { nodes { media(first: 5) { nodes { id } } } }
  } }"""


def product_media(pid):
    media, after, variant_media = [], None, set()
    while True:
        p = gql(MEDIA_Q, {"id": pid, "after": after})["product"]
        media += p["media"]["nodes"]
        for v in p["variants"]["nodes"]:
            for m in v["media"]["nodes"]:
                variant_media.add(m["id"])
        if not p["media"]["pageInfo"]["hasNextPage"]:
            return media, variant_media
        after = p["media"]["pageInfo"]["endCursor"]


SESSION = requests.Session()


def thumb_md5(url):
    sep = "&" if "?" in url else "?"
    for attempt in range(4):
        try:
            r = SESSION.get(f"{url}{sep}width=200", timeout=60)
            if r.status_code == 200:
                return hashlib.md5(r.content).hexdigest()
        except Exception:
            pass
        time.sleep(2 * (attempt + 1))
    return None


def find_duplicates(media, variant_media):
    imgs = [m for m in media if m.get("image")]
    with ThreadPoolExecutor(max_workers=16) as ex:
        hashes = list(ex.map(lambda m: thumb_md5(m["image"]["url"]), imgs))
    seen, dups = {}, []
    for m, h in zip(imgs, hashes):  # media 는 상품 사진 순서(앞→뒤) 그대로
        if h is None:
            continue  # 확인 못 한 사진은 건드리지 않음
        size = (m.get("originalSource") or {}).get("fileSize")
        key = (m["image"]["width"], m["image"]["height"], size, h)
        if key in seen:
            if m["id"] not in variant_media:
                dups.append((m, seen[key]))
        else:
            seen[key] = m
    return dups


DELETE_Q = """mutation($ids: [ID!]!) {
  fileDelete(fileIds: $ids) { deletedFileIds userErrors { field message } } }"""


def delete_media(ids):
    done = 0
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        d = gql(DELETE_Q, {"ids": chunk})["fileDelete"]
        if d["userErrors"]:
            print(f"  삭제 오류: {d['userErrors'][:3]}")
        done += len(d.get("deletedFileIds") or [])
        time.sleep(0.5)
    return done


def main():
    if not (SHOPIFY_STORE and CLIENT_ID and CLIENT_SECRET):
        print("❌ SHOPIFY_STORE / SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET 설정 필요")
        sys.exit(1)
    HEADERS.update({"X-Shopify-Access-Token": get_token(), "Content-Type": "application/json"})
    print(f"모드: {'점검만 (DRY_RUN, 삭제 안 함)' if DRY_RUN else '실제 삭제'} / 대상: {VENDOR or '전체 상품'}")

    products = [p for p in list_products() if p["mediaCount"]["count"] > 1]
    print(f"사진 2장 이상인 상품 {len(products)}개 점검 시작")

    report = open("dedupe_report.csv", "w", newline="", encoding="utf-8-sig")
    w = csv.writer(report)
    w.writerow(["handle", "title", "vendor", "사진수(정리 전)", "삭제할 중복", "정리 후", "삭제 완료"])

    total_before = total_dup = total_deleted = affected = 0
    for n, p in enumerate(products, 1):
        try:
            media, variant_media = product_media(p["id"])
            dups = find_duplicates(media, variant_media)
        except Exception as e:
            print(f"[{n}/{len(products)}] {p['handle']} 점검 실패: {e}")
            continue
        total_before += len(media)
        if not dups:
            continue
        affected += 1
        total_dup += len(dups)
        deleted = 0
        if not DRY_RUN:
            deleted = delete_media([m["id"] for m, _ in dups])
            total_deleted += deleted
        w.writerow([p["handle"], p["title"], p["vendor"], len(media), len(dups),
                    len(media) - len(dups), deleted if not DRY_RUN else "-"])
        report.flush()
        print(f"[{n}/{len(products)}] {p['handle']}: {len(media)}장 중 중복 {len(dups)}장"
              + (f" → {deleted}장 삭제" if not DRY_RUN else ""))

    report.close()
    print("=" * 60)
    print(f"중복 있는 상품: {affected}개 / 중복 사진: {total_dup}장")
    if DRY_RUN:
        print("DRY_RUN 이라 삭제하지 않았습니다. 결과는 dedupe_report.csv (Artifacts) 확인")
    else:
        print(f"삭제 완료: {total_deleted}장")


if __name__ == "__main__":
    main()
