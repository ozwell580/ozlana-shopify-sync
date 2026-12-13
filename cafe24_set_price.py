"""
카페24 판매가 변경 (PRICE_UPDATES="상품번호=가격,상품번호=가격")
바꾼 뒤 다시 읽어서 확인함.
"""
import os, sys
import requests
import cafe24_token as T

BASE = f"https://{T.MALL_ID}.cafe24api.com/api/v2/admin"

def main():
    pairs = [p.split("=") for p in os.environ.get("PRICE_UPDATES", "").split(",") if "=" in p]
    if not pairs:
        print("변경할 가격 없음"); return
    tok = T.access_token()
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    bad = 0
    for no, price in pairs:
        no, price = no.strip(), price.strip()
        before = s.get(f"{BASE}/products/{no}", params={"shop_no": 1, "fields": "product_no,product_name,price"}, timeout=60).json().get("product", {})
        r = s.put(f"{BASE}/products/{no}", json={"shop_no": 1, "request": {"price": price}}, timeout=60)
        after = s.get(f"{BASE}/products/{no}", params={"shop_no": 1, "fields": "product_no,price"}, timeout=60).json().get("product", {})
        ok = r.status_code == 200 and float(after.get("price") or 0) == float(price)
        print(f"{'✅' if ok else '❌'} {no} {before.get('product_name','')[:30]}  {before.get('price')} -> {after.get('price')}  (HTTP {r.status_code} {'' if ok else r.text[:300]})")
        bad += 0 if ok else 1
    if bad:
        sys.exit(1)

if __name__ == "__main__":
    main()
