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


def sydney_apply():
    import naver_stock_sync as N
    import naver_sydney_register as SR
    no = "13780237913"
    nv = N.Naver(); nv.token()
    urls, err = SR.upload_images(nv, ["OZWEAR/OSC008/OSC008_main_1.jpg"])
    if err or not urls: print("upload fail", err); return
    d, err = nv.get(no)
    if d is None or N.seller_code(d) != CODE: print("get fail / 코드 불일치", err); return
    before, st, dt = N.snapshot(d), N.stocks_of(d), N.origin(d).get("detailContent")
    old = N.origin(d)["images"]["representativeImage"]["url"]
    N.origin(d)["images"]["representativeImage"] = {"url": urls[0]}
    r = nv.put_product(no, d)
    print("PUT", getattr(r, "status_code", None), getattr(r, "text", "")[:400])
    a, err = nv.get(no)
    if a is None: print("recheck fail", err); return
    print("old", old); print("new", json.dumps(N.origin(a).get("images"), ensure_ascii=False), N.origin(a).get("statusType"))
    print("unchanged snapshot", N.snapshot(a) == before, "stock", N.stocks_of(a) == st, "detail", N.origin(a).get("detailContent") == dt)

def eleven_all():
    import eleven_api_stock_sync as A
    A.STATUSES = {"103": "판매중", "104": "품절", "105": "판매중지", "106": "판매종료", "108": "판매금지"}
    ps = A.Eleven().list_products()
    print("11st total", len(ps), {k: sum(p["selStatCd"] == k for p in ps.values()) for k in A.STATUSES})
    for p in ps.values():
        t = (p["sellerPrdCd"] + " " + p["prdNm"]).upper()
        if CODE in t or ("후드" in t and "베스트" in t): print("11ST", p)

def verify():
    import html
    import naver_stock_sync as N, naver_sydney_register as SR
    nv = N.Naver(); nv.token()
    d, err = nv.get("13780237913")
    c = N.origin(d).get("detailContent")
    print("VERIFY raw", c)
    print("VERIFY srcs", json.dumps(srcs(html.unescape(c))))
    exp = SR.detail_html({"detail_images": [f"OZWEAR/OSC008/OSC008_detail_{i}.jpg" for i in range(1, 7)]}, "gift_banner")
    print("VERIFY same-as-original-template", html.unescape(c) == exp)
    u = N.origin(d)["images"]["representativeImage"]["url"]
    r = requests.get(u, timeout=60); print("VERIFY main", r.status_code, len(r.content))

def pin():
    """상세 이미지 주소를 @main -> 고정 커밋 주소로 (OSC008 이미지만)"""
    import html
    import naver_stock_sync as N
    no, sha = "13780237913", "acf5383c85d7e9a4c074c5cc4c093aa695db05f9"
    nv = N.Naver(); nv.token()
    d, err = nv.get(no)
    if d is None or N.seller_code(d) != CODE: print("PIN get fail", err); return
    before, st, img = N.snapshot(d), N.stocks_of(d), N.origin(d)["images"]
    c = html.unescape(N.origin(d)["detailContent"])
    new = c.replace("market-images@main/OZWEAR/OSC008/", f"market-images@{sha}/OZWEAR/OSC008/")
    print("PIN replaced", c.count("@main/OZWEAR/OSC008/"))
    N.origin(d)["detailContent"] = new
    r = nv.put_product(no, d); print("PIN PUT", getattr(r, "status_code", None), "" if r is not None and r.status_code == 200 else getattr(r, "text", "")[:400])
    a, err = nv.get(no)
    print("PIN ok", html.unescape(N.origin(a)["detailContent"]) == new, "snapshot", N.snapshot(a) == before, "stock", N.stocks_of(a) == st, "main", N.origin(a)["images"] == img)
    for u in srcs(html.unescape(N.origin(a)["detailContent"])): print("PIN img", requests.get(u, timeout=60).status_code, u)

if __name__ == "__main__":
    for f in ([sydney_apply, eleven_all] if MODE == "apply" else [pin] if MODE == "pin" else [verify] if MODE == "verify" else [purge, sydney, eleven]):
        try: f()
        except BaseException as e: print("FAIL", f.__name__, type(e).__name__, str(e)[:500])
