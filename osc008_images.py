"""OSC008 이미지 교체 (시드니셀러·11번가). MODE=inspect(읽기만) / apply"""
import json, os, re, time
import requests
CODE = "OSC008"
MODE = os.environ.get("MODE", "inspect")
srcs = lambda h: re.findall(r'<img[^>]+?src=["\']?([^"\'\s>]+)', h or "", flags=re.I)

def purge():
    for f in ["detail_2", "detail_5", "detail_6", "main_1", "main_2"]:
        u = f"gh/ozwell580/market-images@main/OZWEAR/OSC008/OSC008_{f}.jpg"
        r = requests.get("https://purge.jsdelivr.net/" + u, timeout=60)
        time.sleep(1)
        h = requests.get("https://cdn.jsdelivr.net/" + u, timeout=60)
        print("purge", f, r.status_code, "cdn bytes", len(h.content))

def sydney():
    import naver_stock_sync as N
    nv = N.Naver(); nv.token()
    for it in nv.list_products():
        for cp in it.get("channelProducts") or []:
            if CODE == (cp.get("sellerManagementCode") or "").strip().upper() or CODE in (cp.get("name") or "").upper():
                no = it.get("originProductNo")
                d, err = nv.get(no)
                if d is None: print("sydney get fail", err); continue
                o = N.origin(d)
                print("SYDNEY", no, cp.get("statusType"), o.get("name"), N.seller_code(d))
                print(" images", json.dumps(o.get("images"), ensure_ascii=False))
                print(" detail", json.dumps(srcs(o.get("detailContent")), ensure_ascii=False, indent=1))

def eleven():
    import eleven_api_stock_sync as A
    api = A.Eleven()
    for no, p in api.list_products().items():
        if CODE in (p["sellerPrdCd"] + " " + p["prdNm"]).upper():
            print("11ST", p)
            root = A.parse(api.req("GET", f"/prodmarketservice/prodmarket/{no}"))
            print(" images", [(e.tag, e.text) for e in root.iter() if "image" in str(e.tag).lower()])
            print(" detail", json.dumps(srcs(root.findtext(".//htmlDetail")), ensure_ascii=False, indent=1))
            print(" tags", [e.tag for e in root.iter()])

if __name__ == "__main__":
    for f in [purge, sydney, eleven]:
        try: f()
        except BaseException as e: print("FAIL", f.__name__, type(e).__name__, str(e)[:500])
