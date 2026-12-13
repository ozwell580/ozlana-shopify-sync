"""
시드니셀러: 옵션 없는 단품인데 공급처에 색상이 여러 개인 상품에 '색상' 옵션을 추가
------------------------------------------------------------------
- 공급처(오즈웨어·에버어그 등) 색상 전부를 '색상' 조합형 옵션으로 만들고, 색상별 재고를 넣음
- 옵션가는 0원, 상품 가격·할인·상세·이미지 등 다른 값은 그대로 다시 보냄
- 간편 입력 옵션이 있던 상품은 그 옵션을 지우고 조합형으로 바꿈
- 바꾼 뒤 다시 읽어서 가격·할인·상품명이 그대로인지 확인, 달라지면 즉시 멈춤

모드 (MODE)
  dry-run  : 바꾸지 않고 계획만 리포트 (지금 옵션 상태 + 만들 색상·재고)
  test-one : 첫 상품 1개만 실제 변경
  apply    : 전부 실제 변경
CODES : 대상 상품코드 (쉼표 구분). 비우면 아래 COLOR_KO 에 있는 상품 전부
결과: sydney_add_colors_report.txt
"""

import json
import os
import sys
import time

import naver_stock_sync as N
import smartstore_stock_sync as S

MODE = (os.environ.get("MODE") or "dry-run").strip().lower()
OUT = "sydney_add_colors_report.txt"

# 공급처 색상 -> 옵션 한글 이름 / 대상 코드는 naver_stock_sync.py 에 둠 (재고 연동이 같은 표로 다시 맞춤)
KO = N.ADDED_COLOR_KO
TARGETS = N.ADDED_COLOR_CODES
CODES = [c.strip().upper() for c in (os.environ.get("CODES") or "").split(",") if c.strip()] or TARGETS


def ko_name(en):
    return KO.get(str(en).strip().upper()) or str(en).strip()


def to_supplier(code, ko, skus):
    """한글 색상 -> 공급처 색상 (재고 연동과 같은 규칙)"""
    en = N.added_color(code, ko) or N.match_color(skus, ko, code)
    if en:
        for x in skus:
            if N._norm(x["color"]) == N._norm(en):
                return x["color"]
    en, _ = S.find_color(skus, ko, allow_guess=False, allow_single=False, code=code)
    return en


def plan(d, sup):
    """간편 입력 옵션이 있으면 그 색상 이름·순서를 그대로 쓰고(사진·상세와 맞춰 둔 이름), 없으면 공급처 색상 전부"""
    o = N.origin(d)
    code = N.seller_code(d).strip().upper()
    brand, skus = None, None
    for b in sup:
        skus = sup[b].get(S.OZ_CODE_ALIAS.get(code, code))
        if skus:
            brand = b
            break
    if not skus:
        return None, "공급처에서 상품을 못 찾음"
    colors = {}
    for x in skus:
        colors[x["color"]] = colors.get(x["color"], 0) + int(x["stock"] or 0)
    simple = N.opt_info(d).get("optionSimple") or []
    group = "색상"
    rows = []  # (한글 이름, 공급처 색상)
    if simple:
        group = simple[0].get("groupName") or group
        for x in simple:
            if x.get("usable") is False:
                continue
            rows.append((x.get("name"), to_supplier(code, x.get("name"), skus)))
    else:
        if len(colors) < 2:
            return None, f"공급처 색상이 1개뿐 ({', '.join(colors)})"
        rows = [(ko_name(c), c) for c in sorted(colors, key=ko_name)]
    missing = [ko for ko, en in rows if en is None]
    combos = [{"optionName1": ko, "stockQuantity": S.final_qty(colors.get(en, 0)) if en else 0,
               "price": 0, "usable": True} for ko, en in rows]
    names = [c["optionName1"] for c in combos]
    if not combos or len(set(names)) != len(names):
        return None, f"옵션 이름이 비었거나 겹침 {names}"
    unused = [c for c in colors if c not in {en for _, en in rows}]
    return {"brand": brand, "code": code, "rows": rows, "combos": combos, "group": group,
            "missing": missing, "unused": unused}, None


def build(d, p):
    body = json.loads(json.dumps(d))
    o = body["originProduct"]
    da = o.setdefault("detailAttribute", {})
    oi = da.get("optionInfo") or {}
    new_oi = {
        "optionCombinationSortType": "CREATE",
        "optionCombinationGroupNames": {"optionGroupName1": p["group"]},
        "optionCombinations": p["combos"],
        "useStockManagement": True,
    }
    for k in ("optionDeliveryAttributes", "customShippingCostInfo"):
        if oi.get(k):
            new_oi[k] = oi[k]
    da["optionInfo"] = new_oi
    o["stockQuantity"] = sum(c["stockQuantity"] for c in p["combos"])
    if o.get("statusType") in N.AUTO_STATUS:
        o["statusType"] = "SALE"
    return body


def keep(d):
    o = N.origin(d)
    return {"salePrice": o.get("salePrice"), "discount": N.discount_policy(d), "name": o.get("name")}


def main():
    if MODE not in ("dry-run", "test-one", "apply"):
        sys.exit(f"MODE 값이 잘못됐습니다: {MODE}")
    nv = N.Naver()
    nv.token()
    items = nv.list_products()
    want = set(CODES)
    found = {}
    for it in items:
        for cp in it.get("channelProducts") or []:
            c = (cp.get("sellerManagementCode") or "").strip().upper()
            if c in want and cp.get("statusType") in ("SALE", "OUTOFSTOCK"):
                found[c] = it.get("originProductNo")
    sup = S.build_supplier({S.BRAND_DK, S.BRAND_EU, S.BRAND_OW, S.BRAND_OL})
    sup = {b: v for b, v in sup.items() if v}

    lines = [f"모드: {MODE}", f"대상 코드 {len(CODES)}개 / 스토어에서 찾음 {len(found)}개", ""]
    todo = []
    for code in CODES:
        no = found.get(code)
        if not no:
            lines.append(f"- {code}: 시드니셀러에 판매중/품절 상품 없음 (건너뜀)")
            continue
        d, err = nv.get(no)
        time.sleep(N.SLEEP)
        if d is None:
            lines.append(f"- {code}: 조회 실패 {err}")
            continue
        oi = N.opt_info(d)
        if oi.get("optionCombinations"):
            lines.append(f"- {code}: 이미 조합형 옵션이 있음 (건너뜀) {N.group_names(oi)}")
            continue
        p, why = plan(d, sup)
        if p is None:
            lines.append(f"- {code}: 건너뜀 - {why}")
            continue
        now = "간편 입력 옵션 " + json.dumps(oi.get("optionSimple"), ensure_ascii=False)[:200] if oi.get("optionSimple") \
            else "옵션 없음"
        lines.append(f"- [{p['brand']}] {code} (원상품 {no})  {N.origin(d).get('name')}")
        lines.append(f"    지금: {now} / 상품재고 {N.origin(d).get('stockQuantity')}")
        lines.append(f"    만들 옵션({p['group']}): " + ", ".join(f"{c['optionName1']}({en or '공급처에 없음'}) {c['stockQuantity']}"
                                             for c, (ko, en) in zip(p["combos"], p["rows"])))
        if p["missing"]:
            lines.append(f"    ⚠️ 공급처 색상을 못 찾음 -> 재고 0: {', '.join(p['missing'])}")
        if p["unused"]:
            lines.append(f"    참고: 공급처엔 있지만 스토어 옵션엔 없는 색상(추가 안 함): {', '.join(p['unused'])}")
        todo.append((no, d, p))

    if MODE in ("test-one", "apply"):
        run = todo[:1] if MODE == "test-one" else todo
        lines += ["", f"실제 변경 시작: {len(run)}개"]
        ok = 0
        for no, d, p in run:
            before = keep(d)
            r = nv.put_product(no, build(d, p))
            time.sleep(N.SLEEP)
            if r is None or r.status_code not in (200, 204):
                lines.append(f"❌ {p['code']} 실패 HTTP {getattr(r, 'status_code', '?')} {getattr(r, 'text', '')[:500]}")
                break
            a, err = nv.get(no)
            time.sleep(N.SLEEP)
            if a is None:
                lines.append(f"❌ {p['code']} 변경 후 조회 실패 {err}")
                break
            if keep(a) != before:
                lines.append(f"❌ {p['code']} 가격·할인·이름이 바뀜 -> 중단 {before} -> {keep(a)}")
                break
            got = {c.get("optionName1"): c.get("stockQuantity") for c in N.opt_info(a).get("optionCombinations") or []}
            exp = {c["optionName1"]: c["stockQuantity"] for c in p["combos"]}
            if got != exp:
                lines.append(f"⚠️ {p['code']} 옵션이 예상과 다름: {got}")
            else:
                ok += 1
                lines.append(f"✅ {p['code']} 색상 옵션 {len(exp)}개 추가 완료")
        lines.append(f"성공 {ok} / 대상 {len(run)}")

    text = "\n".join(lines)
    print(text)
    open(OUT, "w", encoding="utf-8").write(text + "\n")


if __name__ == "__main__":
    main()
