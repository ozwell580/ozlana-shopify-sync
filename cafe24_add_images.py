"""
카페24 상품 '추가 이미지' 등록 (오세아니아셀렉트 정보 카드)
------------------------------------------------
cafe24_info_images.txt 의 '상품번호 이미지URL' 목록대로 추가 이미지를 올림.
이미 추가 이미지가 있는 상품은 건너뜀 (중복 등록 방지).
MODE: dry-run(기본) / test-one / apply
"""
import base64, os, sys, time
import requests
import cafe24_token as T

MODE = (os.environ.get("MODE") or "dry-run").strip().lower()
LIST = os.environ.get("IMAGE_LIST", "cafe24_info_images.txt")
BASE = f"https://{T.MALL_ID}.cafe24api.com/api/v2/admin"

def main():
    rows = [l.split() for l in open(LIST, encoding="utf-8") if l.strip()]
    tok = T.access_token()
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    done = skip = fail = 0
    if MODE == "test-one":
        rows = rows[:1]
    for no, url in rows:
        r = s.get(f"{BASE}/products/{no}", params={"shop_no": 1, "fields": "product_no,product_name,additional_image"}, timeout=60)
        if r.status_code != 200:
            print(f"❌ {no} 상품 조회 실패 HTTP {r.status_code} {r.text[:200]}"); fail += 1; continue
        p = r.json().get("product") or {}
        if p.get("additional_image"):
            print(f"- {no} 이미 추가 이미지 있음 ({len(p['additional_image'])}개) -> 건너뜀"); skip += 1; continue
        if MODE == "dry-run":
            print(f"· {no} {p.get('product_name','')[:40]} <- {url.rsplit('/',1)[-1]}"); continue
        img = requests.get(url, timeout=60)
        if img.status_code != 200:
            print(f"❌ {no} 이미지 다운로드 실패 {img.status_code}"); fail += 1; continue
        data = "data:image/jpeg;base64," + base64.b64encode(img.content).decode()
        r = s.post(f"{BASE}/products/{no}/additionalimages",
                   json={"shop_no": 1, "request": {"additional_image": [data]}}, timeout=120)
        if r.status_code in (200, 201):
            done += 1; print(f"✅ {no} 등록")
        else:
            fail += 1; print(f"❌ {no} 등록 실패 HTTP {r.status_code} {r.text[:300]}")
            if fail >= 5:
                print("실패 5건 - 중단"); break
        time.sleep(0.6)
    print(f"\n모드 {MODE}: 등록 {done} / 건너뜀 {skip} / 실패 {fail} / 대상 {len(rows)}")
    if fail:
        sys.exit(1)

if __name__ == "__main__":
    main()
