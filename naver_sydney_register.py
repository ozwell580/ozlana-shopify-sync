"""
시드니셀러(네이버 커머스API) 어그 상품 등록
------------------------------------------------
마켓오세아니아에는 있고 시드니셀러에는 없는 어그 상품을 시드니셀러에 새로 등록합니다.
상품 정보는 sydney_register_data.json (2026-12-09 마켓오세아니아 상품 엑셀에서 만든 자료)을 씁니다.

등록 방식
  - 시드니셀러에 이미 있는 비슷한 상품(같은 카테고리, 가능하면 같은 브랜드)을 '틀'로 읽어서
    A/S·원산지·배송·반품·상품정보고시 같은 설정은 그대로 쓰고,
    상품명·카테고리·가격·할인·옵션·재고·이미지·상세·태그·상품코드만 바꿔서 새 상품으로 올립니다.
  - 이미지: market-images 저장소의 {코드}_main_N.jpg 를 네이버에 업로드해서 대표/추가 이미지로 씀
  - 상세: 시드니셀러 머리말 + {코드}_detail_N.jpg + 시드니셀러 꼬리말 (틀 상품에 사은품 배너가 있으면 같이 넣음)
  - 상세 이미지가 market-images 에 없는 상품은 건너뜀 (보고서에 목록)
  - 지금 시드니셀러에 같은 상품코드가 있으면 건너뜀 (중복 방지)

실행 모드 (환경변수 MODE)
  dry-run  : 등록하지 않고 보고서와 예시 내용만 만듦 (기본값)
  test-one : 1개만 등록 (ONLY_CODES 로 고를 수 있음)
  apply    : 대상 전부 등록 (MAX_COUNT 로 개수 제한 가능)

필요한 GitHub 시크릿: SYDNEY_CLIENT_ID, SYDNEY_CLIENT_SECRET, NAVER_PROXY
출력: sydney_register_report.txt
"""
import collections
import copy
import json
import os
import re
import sys
import time

import requests

import naver_stock_sync as N
import eleven_stock_sync as E

MODE = (os.environ.get("MODE") or "dry-run").strip().lower()
ONLY = {c.strip().upper() for c in os.environ.get("ONLY_CODES", "").split(",") if c.strip()}
MAX_COUNT = int(os.environ.get("MAX_COUNT") or 0)
DATA = "sydney_register_data.json"
REPORT = "sydney_register_report.txt"
IMG = "https://cdn.jsdelivr.net/gh/ozwell580/market-images@main"
RAW = "https://raw.githubusercontent.com/ozwell580/market-images/main"
BAD_OPT = re.compile(r"[\[\]&#;\"%<>†]")


def brand_of(v, code):
    b = E.brand_of(v.get("name"), code)
    if b:
        return b
    t = v.get("brand") or ""
    if "디케이" in t or "DK" in t.upper():
        return "DK어그"
    return t


def fetch(path):
    if path.startswith("http"):
        m = re.match(r"https?://shop\d*\.phinf\.naver\.net/(.+)", path)
        urls = ([f"https://shop-phinf.pstatic.net/{m.group(1)}"] if m else []) + [path, path.replace("http://", "https://")]
        for u in urls:
            for _ in range(2):
                try:
                    r = requests.get(u, timeout=60, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://smartstore.naver.com/"})
                    if r.status_code == 200 and len(r.content) > 1000:
                        return r.content
                    print(f"  이미지 {u} -> HTTP {r.status_code}")
                except requests.RequestException as e:
                    print(f"  이미지 {u} -> {e}")
                time.sleep(1)
        return None
    for base in (RAW, IMG):
        for _ in range(3):
            try:
                r = requests.get(f"{base}/{path}", timeout=60)
                if r.status_code == 200 and len(r.content) > 1000:
                    return r.content
            except requests.RequestException:
                pass
            time.sleep(2)
    return None


MAX_BATCH = 9 * 1024 * 1024   # 네이버 이미지 업로드 한 번 요청 한도 10MB -> 9MB씩 나눠 올림


def shrink(b, ext):
    """한 장이 9MB를 넘으면 가로 860px 기준으로 줄이고 JPEG 품질을 낮춤"""
    if len(b) <= MAX_BATCH:
        return b, ext
    try:
        from io import BytesIO
        from PIL import Image
        im = Image.open(BytesIO(b)).convert("RGB")
        if im.width > 860:
            im = im.resize((860, round(im.height * 860 / im.width)))
        for q in (85, 75, 65, 55):
            out = BytesIO()
            im.save(out, "JPEG", quality=q, optimize=True)
            if out.tell() <= MAX_BATCH:
                return out.getvalue(), "jpeg"
        return out.getvalue(), "jpeg"
    except Exception as e:
        print(f"  이미지 줄이기 실패: {e}")
        return b, ext


def _post_images(nv, files):
    for attempt in range(4):
        r = requests.post(f"{N.API}/v1/product-images/upload", headers={"Authorization": f"Bearer {nv.token()}"},
                          files=files, proxies=N.PROXIES, timeout=120)
        if r.status_code == 200:
            return [i.get("url") for i in r.json().get("images", [])], None
        if r.status_code == 401:
            nv.tok = None
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(3 * (attempt + 1))
            continue
        return None, f"이미지 업로드 실패 HTTP {r.status_code} {r.text[:300]}"
    return None, "이미지 업로드 재시도 초과"


def upload_images(nv, paths):
    """market-images 파일들을 네이버에 올리고 네이버 이미지 주소 목록을 돌려줌 (최대 10장, 요청당 9MB 이하로 나눠 올림)"""
    files = []
    for p in paths[:10]:
        b = fetch(p)
        if b is None:
            return None, f"이미지 내려받기 실패 {p}"
        ext = "png" if p.lower().split("?")[0].endswith(".png") else "jpeg"
        b, ext = shrink(b, ext)
        name = os.path.basename(p.split("?")[0])
        if ext == "jpeg" and name.lower().endswith(".png"):
            name = name[:-4] + ".jpg"
        files.append(("imageFiles", (name, b, f"image/{ext}")))
    urls, batch, size = [], [], 0
    for f in files:
        n = len(f[1][1])
        if batch and size + n > MAX_BATCH:
            got, err = _post_images(nv, batch)
            if err:
                return None, err
            urls += got
            batch, size = [], 0
        batch.append(f)
        size += n
    if batch:
        got, err = _post_images(nv, batch)
        if err:
            return None, err
        urls += got
    return urls, None


def detail_html(v, tmpl_html):
    gift = "gift_banner" in (tmpl_html or "")
    st = 'style="display:block;width:100%;max-width:860px;margin:0 auto;"'
    h = [f'<div style="text-align:center;"><img src="{IMG}/common/header_sydneyseller.png" {st}>']
    if gift:
        h.append(f'<img src="{IMG}/common/gift_banner.png" {st}>')
    h += [f'<img src="{IMG}/{p}" {st}>' for p in v["detail_images"]]
    h.append(f'<img src="{IMG}/common/footer_sydneyseller.png" {st}></div>')
    return "".join(h)


def tags_of(v):
    if not v.get("tags_file"):
        return []
    b = fetch(v["tags_file"])
    if not b:
        return []
    out = []
    for t in re.split(r"[,\n]", b.decode("utf-8", "ignore")):
        t = re.sub(r"[^0-9A-Za-z가-힣]", "", t.strip())
        if t and t not in out:
            out.append(t)
    return out[:10]


def strip_ids(o):
    if isinstance(o, dict):
        return {k: strip_ids(x) for k, x in o.items() if k not in ("id", "originProductNo", "channelProductNo", "groupProductNo")}
    if isinstance(o, list):
        return [strip_ids(x) for x in o]
    return o


def is_kids(code, name):
    return code.endswith("K") or bool(re.search(r"키즈|아동|유아|베이비", name or ""))


def build_body(tmpl, v, code, brand, img_urls, tags):
    t = copy.deepcopy(tmpl)
    o = t["originProduct"]
    o["statusType"] = "SALE"
    o["leafCategoryId"] = v["category"]
    o["name"] = v["name"][:100]
    o["salePrice"] = int(v["price"])
    o["images"] = {"representativeImage": {"url": img_urls[0]},
                   "optionalImages": [{"url": u} for u in img_urls[1:10]]}
    o["detailContent"] = detail_html(v, o.get("detailContent"))
    da = o.setdefault("detailAttribute", {})
    da["sellerCodeInfo"] = {"sellerManagementCode": code}
    da["naverShoppingSearchInfo"] = {"brandName": brand, "manufacturerName": brand}
    if is_kids(code, v.get("name")):
        # 키즈(어린이인증 대상 카테고리): 모델명 필수, 구매대행이라 어린이제품 인증 제외로 둠 (기존 키즈 상품과 같은 설정)
        da["naverShoppingSearchInfo"]["modelName"] = code
        ex = da.get("certificationTargetExcludeContent") or {}
        ex["childCertifiedProductExclusionYn"] = True
        da["certificationTargetExcludeContent"] = ex
    da.pop("productAttributes", None)
    da.pop("modelId", None)
    # 인증정보는 다른 상품 것을 복사하지 않음 (틀의 '인증 대상 아님' 설정만 유지)
    da.pop("productCertificationInfos", None)
    seo = da.get("seoInfo") or {}
    seo.pop("pageTitle", None)
    seo.pop("metaDescription", None)
    seo["sellerTags"] = [{"text": x} for x in tags]
    da["seoInfo"] = seo
    names = v["option_names"]
    combos = [(vals, st, use) for vals, st, use in zip(v["option_values"], v["option_stock"],
                                                       v["option_use"] + ["Y"] * len(v["option_values"]))]
    if v["option_type"] == "조합형" and names and combos:
        oi = {"optionCombinationSortType": "CREATE",
              "optionCombinationGroupNames": {f"optionGroupName{i}": n for i, n in enumerate(names, 1)},
              "optionCombinations": [], "useStockManagement": True}
        for vals, st, use in combos:
            c = {f"optionName{i}": x.strip() for i, x in enumerate(vals, 1) if i <= len(names)}
            c.update({"stockQuantity": int(st), "price": 0, "usable": use != "N"})
            oi["optionCombinations"].append(c)
        da["optionInfo"] = oi
        o["stockQuantity"] = sum(int(st) for _, st, _ in combos)
    else:
        da.pop("optionInfo", None)
        o["stockQuantity"] = int(v["stock"])
    cb = o.setdefault("customerBenefit", {})
    cb.pop("immediateDiscountPolicy", None)
    if v.get("discount_value"):
        unit = "PERCENT" if "%" in v.get("discount_unit", "") else "WON"
        cb["immediateDiscountPolicy"] = {"discountMethod": {"value": int(float(v["discount_value"])), "unitType": unit}}
    di = o.get("deliveryInfo") or {}
    fee = di.get("deliveryFee") or {}
    fee["baseFee"] = int(v["fee"])
    di["deliveryFee"] = fee
    o["deliveryInfo"] = di
    ch = t.get("smartstoreChannelProduct") or {}
    for k in ("channelProductName", "channelProductDisplayStatusType", "storeKeepExclusiveProduct"):
        ch.pop(k, None)
    ch["naverShoppingRegistration"] = True
    ch["channelProductDisplayStatusType"] = "ON"
    t["smartstoreChannelProduct"] = ch
    return strip_ids(t)


def main():
    if MODE not in ("dry-run", "test-one", "apply"):
        sys.exit(f"MODE 값이 잘못됐습니다: {MODE}")
    data = json.load(open(DATA, encoding="utf-8"))
    nv = N.Naver()
    nv.token()
    items = N.Naver.list_products(nv)
    have, by_ctg = set(), collections.defaultdict(list)
    for it in items:
        ch = (it.get("channelProducts") or [{}])[0]
        code = (ch.get("sellerManagementCode") or "").upper() or E.code_of(ch.get("name"))
        if code:
            have.add(code)
        if ch.get("statusType") in ("SALE", "OUTOFSTOCK"):
            by_ctg[str(ch.get("categoryId"))].append((it.get("originProductNo"), ch, E.brand_of(ch.get("name"), code)))
    print(f"시드니셀러 상품코드 {len(have)}개 / 자료 {len(data)}개")

    todo, skipped, fallback_tmpl = [], collections.defaultdict(list), []
    for code, v in data.items():
        if ONLY and code not in ONLY:
            continue
        if code.startswith("?"):
            skipped["상품코드 없음"].append(v["name"][:30])
            continue
        if code in have:
            skipped["시드니셀러에 이미 있음"].append(code)
            continue
        if not v["detail_images"]:
            skipped["상세 이미지 없음"].append(code)
            continue
        if not v["main_images"]:
            # 대표이미지가 저장소에 없으면 마켓오세아니아 대표/추가 이미지를 그대로 씀
            v["main_images"] = [u for u in [v.get("mo_main_url")] + (v.get("mo_extra_urls") or []) if u]
        if not v["main_images"]:
            skipped["대표 이미지 없음"].append(code)
            continue
        brand = brand_of(v, code)
        cands = by_ctg.get(v["category"]) or []
        tm = [c for c in cands if c[2] == brand] or cands
        if not tm:
            # 같은 카테고리 상품이 없으면 같은 브랜드의 다른 카테고리 상품을 틀로 씀 (카테고리는 마켓오세아니아 것으로 바꿔 넣음)
            allc = [c for cs in by_ctg.values() for c in cs]
            if is_kids(code, v.get("name")):
                # 키즈 상품은 어린이제품 인증 정보가 필요해서 키즈 상품을 틀로 씀
                kids = [c for c in allc if (c[1].get("sellerManagementCode") or "").upper().endswith("K")]
                allc = kids or allc
            tm = [c for c in allc if c[2] == brand] or allc
            if tm:
                fallback_tmpl.append(f"{code}({v['category']}<-{tm[0][1].get('categoryId')})")
        if not tm:
            skipped["틀 상품 없음"].append(f"{code}({v['category']})")
            continue
        bad = [x for vals in v["option_values"] for x in vals if BAD_OPT.search(x)]
        if bad:
            skipped["옵션값 특수문자"].append(f"{code}{bad[:2]}")
            continue
        todo.append((code, v, brand, tm[0][0]))

    out = [f"모드: {MODE}", f"등록 대상 {len(todo)}개 (자료 {len(data)}개)",
           "브랜드별: " + ", ".join(f"{b} {n}" for b, n in collections.Counter(t[2] for t in todo).items())]
    for k, v in skipped.items():
        out.append(f"건너뜀 - {k}: {len(v)}개  {', '.join(v)}")
    if fallback_tmpl:
        out.append(f"다른 카테고리 상품을 틀로 씀: {len(fallback_tmpl)}개  {', '.join(fallback_tmpl)}")

    if MODE == "dry-run":
        out.append("\n등록 예정 (코드 | 브랜드 | 카테고리 | 판매가 | 할인 | 배송비 | 옵션수 | 상품명)")
        for code, v, brand, tno in todo:
            out.append(f"  {code} | {brand} | {v['category']} | {v['price']:,} | {v['discount_value']}{v['discount_unit']} | "
                       f"{v['fee']:,} | {len(v['option_values'])} | {v['name']}")
        if todo:
            code, v, brand, tno = todo[0]
            d, err = nv.get(tno)
            if d:
                da0 = d["originProduct"].get("detailAttribute") or {}
                out.append("\n틀 상품 인증/모델 정보: " + json.dumps({k: da0.get(k) for k in (
                    "productCertificationInfos", "certificationTargetExcludeContent", "naverShoppingSearchInfo",
                    "productInfoProvidedNotice")}, ensure_ascii=False)[:3000])
                body = build_body(d, v, code, brand, ["(업로드된 대표이미지)"], ["(태그)"])
                body["originProduct"]["detailContent"] = body["originProduct"]["detailContent"][:300] + "…"
                out.append(f"\n예시 ({code}, 틀 상품 {tno}):\n" + json.dumps(body, ensure_ascii=False, indent=1)[:6000])
    else:
        if MODE == "test-one":
            todo = todo[:1]
        elif MAX_COUNT:
            todo = todo[:MAX_COUNT]
        done = fail = 0
        for code, v, brand, tno in todo:
            d, err = nv.get(tno)
            if d is None:
                out.append(f"❌ {code} 틀 상품 {tno} 조회 실패 {err}")
                fail += 1
                continue
            urls, err = upload_images(nv, v["main_images"])
            if not urls:
                out.append(f"❌ {code} {err}")
                fail += 1
                continue
            body = build_body(d, v, code, brand, urls, tags_of(v))
            r = nv.call("POST", "/v2/products", body)
            if r is None or r.status_code not in (200, 201):
                fail += 1
                out.append(f"❌ {code} 등록 실패 HTTP {getattr(r, 'status_code', '?')} {getattr(r, 'text', '')[:800]}")
                if fail >= 5:
                    out.append("실패 5건이라 중단")
                    break
                continue
            j = r.json()
            done += 1
            out.append(f"✅ {code} [{brand}] 등록 -> 원상품번호 {j.get('originProductNo')} / 스마트스토어 상품번호 "
                       f"{j.get('smartstoreChannelProductNo')} (판매가 {v['price']:,}원, 배송비 {v['fee']:,}원, 틀 {tno})")
            time.sleep(1)
        out.insert(2, f"등록 성공 {done} / 실패 {fail}")

    txt = "\n".join(str(x) for x in out)
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
