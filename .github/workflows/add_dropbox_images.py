"""드랍박스 상품 사진을 AUSTEPS(쇼피파이) 상품에 추가하는 스크립트

오즈웨어 가격표의 드랍박스 폴더(컬러별 하위 폴더)를 통째로 받아서
컬러마다 사진 몇 장씩 골라 쇼피파이 상품 사진 뒤에 붙인다.

- 같은 사진(내용이 똑같은 파일)은 한 번만 올림
- 이미 상품에 있는 사진은 그대로 두고 뒤에 추가 (메인 사진 순서 유지)
- 맥 숨김파일(._), 사이즈표 같은 중국어 파일명(圖片) 은 제외
- 컬러가 여러 개면 컬러당 PER_COLOR 장(기본 4), 컬러가 1개면 SINGLE_COLOR 장(기본 8)
- 사진은 긴 쪽 1600px JPG 로 줄여서 올림

환경변수
- SHOPIFY_STORE, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET (main.py 와 같은 시크릿)
- CODES        쉼표로 구분한 스타일 코드 (비우면 아래 DROPBOX 전체)
- MODE         dry-run(기본, 미리보기만) / apply(실제 추가)
- PER_COLOR, SINGLE_COLOR
"""
import collections
import hashlib
import io
import os
import sys
import time
import zipfile

import requests
from PIL import Image

STORE = (os.environ.get("SHOPIFY_STORE") or "").replace("https://", "").strip("/")
CLIENT_ID = os.environ.get("SHOPIFY_CLIENT_ID")
CLIENT_SECRET = os.environ.get("SHOPIFY_CLIENT_SECRET")
MODE = (os.environ.get("MODE") or "dry-run").strip().lower()
PER_COLOR = int(os.environ.get("PER_COLOR") or 4)
SINGLE_COLOR = int(os.environ.get("SINGLE_COLOR") or 8)
API = "2025-10"

# 스타일 코드 -> 드랍박스 폴더 링크 (오즈웨어 가격표 PRODUCT IMAGES 칸)
DROPBOX = {
    "OB1061": "https://www.dropbox.com/scl/fo/g0kfq34wvopdp2pu6qi29/AKtTt8RAg5F6H8d36x3eXKc?rlkey=2a3k6cwx2j9vz4xo8y1zmozsk&dl=1",
    "OB1080": "https://www.dropbox.com/scl/fo/rl876804ft3felfq467x0/AMdncboKS5d68EMdu0cpQgs?rlkey=yziefwmm4d5ejh27atfs4hten&dl=1",
    "OB1094": "https://www.dropbox.com/scl/fo/54lda67fzgic6kezybhik/ACjQdXMGVzTMMupqb5vyS7w?rlkey=b78nbt5kaldo8h91biomfswho&dl=1",
    "OB1095": "https://www.dropbox.com/scl/fo/40apvzdvo4fsiyta7cda8/AECGHM9tAfZun0CnOAuUOuw?rlkey=88j8bg6ism6ovv0pd5kvyi6ql&dl=1",
    "OB1123": "https://www.dropbox.com/scl/fo/sdzq26lyk9ipuhjiuzlv5/AFS8EXWB-Ub8EJmSSPRScuY?rlkey=qdfxgmddv8vnrr9rhtph8zntf&dl=1",
    "OB939K": "https://www.dropbox.com/scl/fo/trzhdi4j9hz011xczw5dc/ALDm2lqB5KBCUOwOPWZSanU?rlkey=2yjxa5861m09bjvordjdehok0&dl=1",
}

HEADERS = {}


def token():
    r = requests.post(f"https://{STORE}/admin/oauth/access_token",
                      json={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                            "grant_type": "client_credentials"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def gql(q, v=None):
    for attempt in range(6):
        r = requests.post(f"https://{STORE}/admin/api/{API}/graphql.json", headers=HEADERS,
                          json={"query": q, "variables": v or {}}, timeout=120)
        body = r.json()
        if body.get("errors"):
            if "THROTTLED" in str(body["errors"]):
                time.sleep(4)
                continue
            raise RuntimeError(str(body["errors"])[:400])
        return body["data"]
    raise RuntimeError("재시도 초과")


def find_product(code):
    d = gql("""query($q:String!){ products(first:5, query:$q){ nodes{ id title mediaCount{count} } } }""",
            {"q": f"vendor:'OZWEAR UGG' AND title:*({code})*"})
    for p in d["products"]["nodes"]:
        if f"({code})" in p["title"]:
            return p
    return None


def pick_images(code):
    r = requests.get(DROPBOX[code], timeout=600)
    try:
        z = zipfile.ZipFile(io.BytesIO(r.content))
    except zipfile.BadZipFile:
        print(f"  {code}: 드랍박스 폴더를 받을 수 없음 (권한 없음/링크 만료)")
        return []
    names = sorted(n for n in z.namelist()
                   if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
                   and not os.path.basename(n).startswith("._") and "圖片" not in n)
    by_color = collections.OrderedDict()
    for n in names:
        by_color.setdefault(n.split("/")[-2] if "/" in n else "_", []).append(n)
    limit = SINGLE_COLOR if len(by_color) == 1 else PER_COLOR
    seen, out = set(), []
    for color, files in by_color.items():
        taken = 0
        for n in files:
            if taken >= limit:
                break
            raw = z.read(n)
            h = hashlib.md5(raw).hexdigest()
            if h in seen:
                continue
            seen.add(h)
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            im.thumbnail((1600, 1600))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            out.append((f"{code}_{color}_{taken + 1}.jpg".replace(" ", "_"), buf.getvalue(), color))
            taken += 1
    print(f"  {code}: 컬러 {list(by_color)} -> 사진 {len(out)}장 선택")
    return out


def upload(code, product, images):
    targets = gql("""mutation($i:[StagedUploadInput!]!){ stagedUploadsCreate(input:$i){
        stagedTargets{ url resourceUrl } userErrors{ message } } }""",
                  {"i": [{"filename": fn, "mimeType": "image/jpeg", "resource": "IMAGE", "httpMethod": "PUT"}
                         for fn, _, _ in images]})["stagedUploadsCreate"]["stagedTargets"]
    media = []
    for (fn, data, color), t in zip(images, targets):
        r = requests.put(t["url"], data=data, headers={"Content-Type": "image/jpeg"}, timeout=120)
        if r.status_code != 200:
            print(f"    업로드 실패 {fn}: {r.status_code}")
            continue
        media.append({"originalSource": t["resourceUrl"], "mediaContentType": "IMAGE",
                      "alt": f"{product['title']} - {color}"})
    added = 0
    for i in range(0, len(media), 10):
        d = gql("""mutation($id:ID!,$m:[CreateMediaInput!]){ productUpdate(product:{id:$id}, media:$m){
            product{ mediaCount{count} } userErrors{ message } } }""",
                {"id": product["id"], "m": media[i:i + 10]})["productUpdate"]
        if d["userErrors"]:
            print(f"    오류: {d['userErrors']}")
        else:
            added += len(media[i:i + 10])
    print(f"  {code}: {added}장 추가 완료")


def main():
    if not (STORE and CLIENT_ID and CLIENT_SECRET):
        sys.exit("SHOPIFY_STORE / SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET 필요")
    HEADERS.update({"X-Shopify-Access-Token": token(), "Content-Type": "application/json"})
    codes = [c.strip().upper() for c in (os.environ.get("CODES") or "").split(",") if c.strip()] or list(DROPBOX)
    print(f"모드: {MODE} / 대상: {', '.join(codes)}")
    for code in codes:
        if code not in DROPBOX:
            print(f"■ {code}: 드랍박스 링크 없음 (DROPBOX 목록에 추가 필요)")
            continue
        p = find_product(code)
        if not p:
            print(f"■ {code}: AUSTEPS에 상품 없음")
            continue
        print(f"■ {code}: {p['title']} (현재 사진 {p['mediaCount']['count']}장)")
        imgs = pick_images(code)
        if imgs and MODE == "apply":
            upload(code, p, imgs)


if __name__ == "__main__":
    main()
