"""
카페24(오세아니아셀렉트) 어그 재고 자동 연동 (카페24 Admin API)
------------------------------------------------
공급처 재고(DK UGG / 에버어그 / 오즈웨어 / 오즈라나)를 읽어서
오세아니아셀렉트 어그 상품의 '품목(옵션)별 재고'만 카페24 API로 갱신합니다.
가격·옵션·진열·판매 상태는 건드리지 않습니다. 건강식품·분유 등 어그가 아닌 상품도 건드리지 않습니다.
공급처 조회와 색상·사이즈 맞추기 규칙은 smartstore_stock_sync.py / eleven_stock_sync.py 를 그대로 씁니다.

재고를 바꿀 때 그 품목의 '재고관리 사용(use_inventory)'과 '품절 표시(display_soldout)'도 함께 켭니다.
(카페24는 재고관리가 꺼져 있으면 재고 숫자와 상관없이 계속 주문이 들어옴)

실행 모드 (환경변수 MODE)
  dry-run  : 바꾸지 않고 '바꿀 예정' 보고서만 만듦 (기본값)
  test-one : 바뀌는 상품 중 1개만 실제로 바꾸고, 다시 읽어서 확인
  apply    : 바뀌는 상품 전부 실제로 바꿈 (상품마다 바꾼 뒤 다시 읽어서 확인)

안전장치
  - 품목 재고 숫자와 재고관리/품절표시 설정만 바꿈
  - 공급처 조회가 실패한 브랜드는 건너뜀
  - 한 브랜드에서 품절(0)로 바뀌는 품목이 너무 많으면(기본 50% 초과) 그 브랜드는 건너뜀
  - 사이즈가 하나도 안 맞는 상품은 0으로 덮어쓰지 않고 건너뜀 (표기 차이 의심)
  - 공급처에서 상품코드를 못 찾으면 4개 브랜드 모두 품절 (2026-12, 스토어팜과 같은 규칙)
  - 실패가 5건 쌓이면 중단

토큰
  카페24 Refresh Token 은 14일 유효하고 쓸 때마다 새로 발급됨.
  -> 암호화해서 저장소의 cafe24_token.enc 에 저장하고, 실행할 때마다 새 토큰으로 바꿔 저장(워크플로가 커밋).
  -> 암호 키는 CAFE24_CLIENT_SECRET 에서 만들어서 시크릿 밖으로 나가지 않음.
  최초 토큰은 cafe24_auth.py (워크플로 'cafe24_auth') 로 발급.

필요한 GitHub 시크릿
  CAFE24_MALL_ID(없으면 ozwell2026), CAFE24_CLIENT_ID, CAFE24_CLIENT_SECRET
  + 공급처 시크릿 (EVERUGG_*, OZLANA_*, OZWEAR_*, SHOPIFY_*)
출력
  cafe24_stock_report.txt
"""

import collections
import os
import re
import sys
import time

import requests

import cafe24_token as T
import smartstore_stock_sync as S
import eleven_stock_sync as E

MODE = (os.environ.get("MODE") or "dry-run").strip().lower()
MAX_ZERO_RATIO = float(os.environ.get("MAX_ZERO_RATIO", "0.5"))
ONLY_CODES = {c.strip().upper() for c in os.environ.get("ONLY_CODES", "").split(",") if c.strip()}
E.ONLY_CODES = ONLY_CODES
REPORT_FILE = "cafe24_stock_report.txt"
SHOP_NO = 1


class Cafe24:
    def __init__(self, token):
        self.base = f"https://{T.MALL_ID}.cafe24api.com/api/v2/admin"
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        ver = os.environ.get("CAFE24_API_VERSION", "").strip()
        if ver:
            self.s.headers["X-Cafe24-Api-Version"] = ver

    def req(self, method, path, tries=5, **kw):
        last = None
        for i in range(tries):
            try:
                r = self.s.request(method, self.base + path, timeout=60, **kw)
            except requests.RequestException as e:
                last = e
                time.sleep(2 * (i + 1))
                continue
            # 호출 제한(Leaky Bucket): 버킷이 거의 찼으면 잠깐 쉼
            lim = r.headers.get("X-Api-Call-Limit", "")
            m = re.match(r"(\d+)/(\d+)", lim)
            if m and int(m.group(1)) >= int(m.group(2)) - 5:
                time.sleep(2)
            if r.status_code == 429:
                time.sleep(float(r.headers.get("X-Cafe24-Call-Remain", 0) or 0) or 3)
                last = r
                continue
            if r.status_code >= 500:
                last = r
                time.sleep(2 * (i + 1))
                continue
            return r
        if isinstance(last, Exception):
            raise last
        return last

    def list_products(self):
        out = []
        offset = 0
        while True:
            r = self.req("GET", "/products", params={
                "shop_no": SHOP_NO, "limit": 100, "offset": offset,
                "fields": "product_no,product_code,custom_product_code,product_name,has_option,display,selling"})
            if r.status_code != 200:
                raise RuntimeError(f"상품 목록 조회 실패 HTTP {r.status_code}: {r.text[:300]}")
            items = r.json().get("products") or []
            out += items
            if len(items) < 100:
                break
            offset += 100
        return out

    def variants(self, no):
        r = self.req("GET", f"/products/{no}/variants", params={"shop_no": SHOP_NO, "embed": "inventories"})
        if r.status_code != 200:
            return None, f"HTTP {r.status_code} {r.text[:200]}"
        rows = []
        for v in r.json().get("variants") or []:
            inv = v.get("inventories")
            if isinstance(inv, list):
                inv = inv[0] if inv else {}
            inv = inv or {}
            rows.append({
                "variant_code": v.get("variant_code"),
                "options": v.get("options") or [],
                "quantity": E.to_int(inv.get("quantity", v.get("quantity"))),
                "use_inventory": inv.get("use_inventory", v.get("use_inventory")) or "F",
                "display_soldout": inv.get("display_soldout", v.get("display_soldout")) or "F",
            })
        if not rows:
            return None, "품목 정보 없음"
        return rows, None

    def set_inventory(self, no, row, qty):
        body = {"shop_no": SHOP_NO, "request": {"use_inventory": "T", "display_soldout": "T", "quantity": qty}}
        r = self.req("PUT", f"/products/{no}/variants/{row['variant_code']}/inventories", json=body)
        ok = r.status_code == 200
        return ok, f"HTTP {r.status_code} {r.text[:200] if not ok else ''}"


def norm_size(v):
    """카페24 사이즈 표기 'EU35(230mm)' -> 'EU35' (mm 괄호만 떼고 나머지는 그대로)"""
    s = re.sub(r"\s*\(\s*\d{3}\s*mm\s*\)\s*$", "", str(v or "").strip(), flags=re.I)
    # 오즈웨어 슬리퍼 'S(35/36 AUS5/6)' -> 스토어팜 표기 'S(EU35/36)'
    m = re.fullmatch(r"(XS|S|M|L|XL|XXL)\s*\(\s*(\d{2})\s*/\s*(\d{2})\s*AUS?[\d/ ]*\)", s, flags=re.I)
    if m:
        return f"{m.group(1).upper()}(EU{m.group(2)}/{m.group(3)})"
    # 오즈웨어 카페24 표기 '35(5L)', '44(11M/13L)', '39(6M)' -> 스토어팜 표기 '5L(EU35)' 로 바꿔서 같은 규칙으로 맞춤
    m = re.fullmatch(r"(\d{2})\s*\(\s*([0-9]{1,2}[LM](?:/[0-9]{1,2}[LM])?)\s*\)", s, flags=re.I)
    if m:
        inner = m.group(2).upper()
        lm = re.search(r"(\d{1,2})L$", inner)  # '11M/13L' -> 공급처 기준 EU = L + OZ_EU_OFFSET
        eu = int(lm.group(1)) + S.OZ_EU_OFFSET if lm else m.group(1)
        return f"{inner}(EU{eu})"
    # 오즈웨어 '37(5/7)' -> 공급처 '5/7'
    m = re.fullmatch(r"\d{2}\s*\(\s*(\d{1,2}/\d{1,2})\s*\)", s)
    if m:
        return m.group(1)
    return s


def opt_str(row):
    """카페24 품목 옵션 -> 'color,size' 문자열 (eleven_stock_sync.split_option 형식)"""
    color, size, other = None, None, []
    for o in row["options"]:
        nm = str(o.get("name") or "")
        val = str(o.get("value") or "").strip()
        if re.search(r"사이즈|size|치수", nm, re.I):
            size = norm_size(val)
        elif re.search(r"컬러|색상|color|colour", nm, re.I):
            color = val
        else:
            other.append(norm_size(val))
    parts = [p for p in (color, size) if p] or other
    return ",".join(parts)


NO_MATCH = "사이즈 표기가 하나도 안 맞음 (재고 유지, 확인 필요)"
ALT_NOTE = "카페24 사이즈를 공급처 표기로 바꿔서 맞춤 (확인 권장)"


def alt_size(brand, size):
    """카페24 상품 사이즈 표기가 공급처와 다른 상품용 대체 표기 (첫 매칭이 하나도 안 될 때만 씀)"""
    s = str(size or "").strip().upper().replace(" ", "")
    if brand == S.BRAND_EU:
        m = re.fullmatch(r"EU(\d{2})", s)  # 에버어그 L사이즈: L4 = EU35 (everugg_label 과 같은 기준)
        if m:
            return f"L{int(m.group(1)) - 31}"
        if s in ("M", "S"):  # 장갑 M/L -> 공급처 S-M / L-XL
            return "S-M"
        if s in ("L", "XL"):
            return "L-XL"
    return size


def plan_with_retry(name, opts, sup, R, code0):
    n0 = len(R[NO_MATCH])
    brand, code, new = E.plan_opts(name, opts, sup, R, code=code0)
    if new is not None or len(R[NO_MATCH]) == n0 or not opts:
        return brand, code, new
    alt = []
    for o in opts:
        c, sz = E.split_option(o)
        a = alt_size(brand, sz)
        alt.append(",".join(x for x in (c, a) if x))
    if alt == opts:
        return brand, code, new
    R2 = collections.defaultdict(list)
    b2, c2, new2 = E.plan_opts(name, alt, sup, R2, code=code0)
    if new2 is None or R2[NO_MATCH]:
        return brand, code, new
    del R[NO_MATCH][n0:]
    for k, v in R2.items():
        R[k] += v
    R[ALT_NOTE].append(f"[{brand}] {code}  {name}  ({opts[0]} -> {alt[0]} 식으로 맞춤)")
    return b2, c2, new2


def needs_change(row, q):
    return row["quantity"] != q or row["use_inventory"] != "T" or row["display_soldout"] != "T"


def main():
    if MODE not in ("dry-run", "test-one", "apply"):
        sys.exit(f"MODE 값이 잘못됐습니다: {MODE}")
    print(f"모드: {MODE}  /  쇼핑몰: {T.MALL_ID}")
    token = T.access_token()
    api = Cafe24(token)
    prods = api.list_products()
    print(f"카페24 상품: {len(prods)}개")

    sup = S.build_supplier({S.BRAND_DK, S.BRAND_EU, S.BRAND_OW, S.BRAND_OL})
    for b in list(sup):
        if not sup[b]:
            print(f"⚠️ {b}: 공급처 재고를 못 가져와서 이 브랜드는 건너뜀")
            del sup[b]

    R = collections.defaultdict(list)
    plans = []  # (brand, code, no, name, rows, changes[(row, old, new)])
    zero_new = collections.Counter()
    opt_total = collections.Counter()
    n = 0
    for p in prods:
        no = p["product_no"]
        name = str(p.get("product_name") or "")
        code0 = str(p.get("custom_product_code") or "").strip().upper()
        if not S.CODE_RE.fullmatch(code0 or "-"):
            code0 = ""
        code_guess = code0 or E.code_of(name)
        brand = E.brand_of(name, code_guess.upper())
        if brand not in sup:
            if brand or re.search(r"어그|UGG", name, re.I):
                R["다른 브랜드·공급처 없음 (건너뜀)"].append(f"[{brand or '-'}] {no}  {name}")
            continue
        if ONLY_CODES and code_guess.upper() not in ONLY_CODES:
            continue
        rows, err = api.variants(no)
        n += 1
        if n % 100 == 0:
            print(f"  {n}개 품목 조회")
        if rows is None:
            R["재고 조회 실패 (건너뜀)"].append(f"{no}  {name}  {err}")
            continue
        opts = [] if (p.get("has_option") == "F" or (len(rows) == 1 and not rows[0]["options"])) else [opt_str(r) for r in rows]
        brand, code, new = plan_with_retry(name, opts, sup, R, code0)
        if new is None:
            continue
        if len(new) != len(rows):
            R["옵션 개수가 맞지 않음 (건너뜀)"].append(f"[{brand}] {code}  {no}  {name}")
            continue
        changes = [(row, row["quantity"], q) for row, q in zip(rows, new) if needs_change(row, q)]
        opt_total[brand] += len(new)
        zero_new[brand] += sum(1 for row, old, q in changes if q == 0 and (old > 0 or row["use_inventory"] != "T"))
        if changes:
            plans.append((brand, code, no, name, rows, changes))

    skip = set()
    for b, cnt in opt_total.items():
        if cnt and zero_new[b] / cnt > MAX_ZERO_RATIO:
            skip.add(b)
            R["⚠️ 공급처 이상 의심으로 건너뛴 브랜드"].append(
                f"{b}: 품목 {cnt}개 중 {zero_new[b]}개가 품절로 바뀔 예정 ({zero_new[b] / cnt:.0%}) -> 이번엔 바꾸지 않음")
    plans = [x for x in plans if x[0] not in skip]

    def label(row):
        return opt_str(row) or "상품재고"

    def old_txt(row, old):
        return f"{old}" if row["use_inventory"] == "T" else f"{old}(재고관리 꺼짐)"

    for brand, code, no, name, rows, changes in plans:
        parts = ", ".join(f"{label(r)} {old_txt(r, old)}→{q}" for r, old, q in changes[:12])
        more = f" 외 {len(changes) - 12}개" if len(changes) > 12 else ""
        R["재고 변경 예정" if MODE == "dry-run" else "재고 변경 대상"].append(
            f"[{brand}] {code}  {no}  {name}\n      {parts}{more}")

    done, failed = 0, 0
    if MODE in ("test-one", "apply") and plans:
        todo = plans
        if MODE == "test-one":
            pick = [x for x in plans if len({E.split_option(label(r))[0] for r in x[4]}) >= 2
                    and any(q == 0 for _, _, q in x[5]) and any(q > 0 for _, _, q in x[5])]
            todo = (pick or plans)[:1]
        stop = False
        for brand, code, no, name, rows, changes in todo:
            bad = 0
            for row, old, q in changes:
                ok, msg = api.set_inventory(no, row, q)
                if not ok:
                    bad += 1
                    failed += 1
                    R["❌ 변경 실패"].append(f"[{brand}] {code}  {no}  {label(row)} {old}→{q}  {msg}")
                    if failed >= 5:
                        R["❌ 변경 실패"].append("실패가 5건이라 중단함")
                        stop = True
                        break
            if stop:
                break
            after, err = api.variants(no)
            if after is None:
                R["❌ 변경 후 확인 실패"].append(f"[{brand}] {code}  {no}  {err}")
                continue
            want = {r["variant_code"]: q for r, _, q in changes}
            got = {r["variant_code"]: (r["quantity"], r["use_inventory"]) for r in after}
            wrong = [(k, v, got.get(k)) for k, v in want.items() if got.get(k) != (v, "T")]
            if wrong:
                R["⚠️ 재고가 예상과 다름"].append(f"[{brand}] {code}  {no}  {wrong[:5]}")
            if not bad:
                done += 1
                R["✅ 변경 완료"].append(f"[{brand}] {code}  {no}  품목 {len(changes)}개")
            if MODE == "test-one":
                R["시험 상품 결과 (카페24에서 확인)"].append(
                    f"{no}  {name}\n      " + "\n      ".join(
                        f"{label(r)} -> {r['quantity']} (재고관리 {r['use_inventory']}, 품절표시 {r['display_soldout']})"
                        for r in after))

    order = ["❌ 변경 실패", "❌ 변경 후 확인 실패", "⚠️ 재고가 예상과 다름", "⚠️ 공급처 이상 의심으로 건너뛴 브랜드",
             "시험 상품 결과 (카페24에서 확인)", "✅ 변경 완료", "재고 변경 예정", "재고 변경 대상",
             "공급처에 없는 상품 (전체 품절)", "공급처에 없는 색상 (품절)", "공급처에 없는 사이즈 (품절)",
             "옵션 없는 상품인데 공급처 색상이 여러 개 (합계로 반영, 확인 권장)", "추정 매칭 색상 (확인 권장)", ALT_NOTE,
             "에버어그 재고 API엔 없지만 가격표에 있는 상품 (재고 유지)", "오즈 공급처에 없는 상품 (재고 유지)",
             "상품명에서 상품코드를 못 찾음 (건너뜀)", "옵션 개수가 맞지 않음 (건너뜀)", "재고 조회 실패 (건너뜀)",
             "다른 브랜드·공급처 없음 (건너뜀)"]
    order += [k for k in R if k not in order]
    summary = [f"모드: {MODE}", f"카페24 상품: {len(prods)}  (어그 품목 조회 {n})",
               f"재고가 바뀌는 상품: {len(plans)}개 / 품목 {sum(len(x[5]) for x in plans)}개",
               "브랜드별: " + ", ".join(f"{b} {sum(1 for x in plans if x[0] == b)}"
                                     for b in (S.BRAND_DK, S.BRAND_EU, S.BRAND_OW, S.BRAND_OL))]
    if MODE != "dry-run":
        summary.append(f"실제 변경: 상품 성공 {done} / 품목 실패 {failed}")
    summary += [f"⚠️ {x}" for x in S.SUPPLIER_NOTES]
    summary += [f"{k}: {len(R[k])}" for k in order if R[k]]
    body = []
    for k in order:
        if R[k]:
            body.append(f"\n■ {k} ({len(R[k])})")
            body += ["  " + x for x in R[k]]
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(summary) + "\n" + "\n".join(body) + "\n")
    print("\n" + "\n".join(summary))
    print("\n========== 상세 보고서 ==========")
    print("\n".join(body))
    if R["❌ 변경 실패"] or R["❌ 변경 후 확인 실패"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
