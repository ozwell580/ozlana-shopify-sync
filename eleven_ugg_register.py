"""
11번가 어그 상품 등록 (에버어그 / 오즈웨어 / DK어그 / 오즈라나, 11번가 Open API)
------------------------------------------------
시드니셀러(네이버)에 올라간 어그 상품 중 11번가에 아직 없는 상품을 11번가에 새로 등록합니다.
등록 설정은 eleven_ozlana_register.py 와 같고, 아래만 다릅니다.

대상   : eleven_ugg_targets.txt 에 적힌 상품코드 (마켓오세아니아에 있고 11번가에 없는 어그, 재고 있는 것)
제외   : eleven_all_codes.txt (11번가의 판매중·품절·판매중지·판매금지 상품코드 전체) + 지금 11번가에 있는 코드
         -> 같은 코드를 또 올려서 '중복등록'으로 판매금지되는 것을 막음
브랜드 : 상품명·코드로 판단 (에버어그 / 오즈웨어 / DK어그 / 오즈라나)
대표이미지 : 시드니셀러 대표이미지 주소 그대로
발송   : 발송예정일 템플릿 4327488 (오늘 주문완료 건 4일내 발송처리), 우체국택배
가격   : 11번가 판매가 = 시드니셀러 판매가(할인가) x 1.13, 100원 단위 올림
배송비 : 시드니셀러 배송비 x 1.05 (100원 단위 올림, 11번가 배송비 수수료 감안), 상품 1개당 배송비, 선결제, 반품 25,000 / 교환 50,000

실행 모드 (환경변수 MODE)
  dry-run  : 등록하지 않고 보고서만 만듦 (기본값)
  test-one : 1개만 등록 (ONLY_CODES 로 고를 수 있음)
  apply    : 대상 전부 등록 (MAX_COUNT 로 개수 제한 가능)

출력: 11st_ugg_register_report.txt
"""
import collections
import datetime
import json
import math
import os
import re
import sys
import time

import naver_stock_sync as N
import eleven_api_stock_sync as A
import eleven_stock_sync as E
import smartstore_stock_sync as S
import eleven_ozlana_register as R

MODE = (os.environ.get("MODE") or "dry-run").strip().lower()
ONLY = {c.strip().upper() for c in os.environ.get("ONLY_CODES", "").split(",") if c.strip()}
MAX_COUNT = int(os.environ.get("MAX_COUNT") or 0)
SEND_CLOSE_TMPLT = "4327488"   # 오늘 주문완료 건 4일내 발송처리
REPORT = "11st_ugg_register_report.txt"
BRANDS = (S.BRAND_DK, S.BRAND_EU, S.BRAND_OW, S.BRAND_OL)


def read_codes(path):
    if not os.path.exists(path):
        return []
    return [l.strip().upper() for l in open(path, encoding="utf-8") if l.strip()]


def rep_image(d):
    imgs = N.origin(d).get("images") or {}
    return ((imgs.get("representativeImage") or {}).get("url")) or ""


SYD_RE = re.compile(r"(sydney[\s_\-]*seller|시드니\s*셀러)", re.I)
FEE_RATE = 1.05   # 11번가는 배송비에도 수수료(3.3% + 제휴 2%)를 떼서 배송비를 5% 올림 (100원 단위 올림)


def fee11(fee):
    return int(math.ceil(int(fee) * FEE_RATE / 100.0) * 100) if fee else 0


def clean_detail(h):
    """11번가는 마켓오세아니아 계정 -> '시드니셀러' 흔적을 전부 마켓오세아니아로 바꿈"""
    h = re.sub(r"header_sydney[\s_\-]*seller", "header_marketoceania", h, flags=re.I)
    h = re.sub(r"footer_sydney[\s_\-]*seller", "footer_marketoceania", h, flags=re.I)
    h = re.sub(r"\[\s*시드니\s*셀러\s*\]", "[마켓오세아니아]", h)
    h = re.sub(r"시드니\s*셀러", "마켓오세아니아", h)
    return h


def build_xml(d, code, brand, ctg, p11, fee, stock_total, main_img):
    o = d.get("originProduct") or {}
    name = (o.get("name") or "").strip()[:100]
    names, combos = R.options_of(d)
    nt = R.noti_type(ctg)
    cd = R.cdata
    x = ['<?xml version="1.0" encoding="euc-kr"?>', "<Product>",
         "<abrdBuyPlace>A</abrdBuyPlace>", "<abrdSizetableDispYn>Y</abrdSizetableDispYn>",
         "<selMnbdNckNm>" + cd("마켓오세아니아") + "</selMnbdNckNm>",
         "<selMthdCd>01</selMthdCd>", f"<dispCtgrNo>{ctg}</dispCtgrNo>", "<prdTypCd>01</prdTypCd>",
         "<prdNm>" + cd(name) + "</prdNm>", "<advrtStmt>" + cd("호주 구매대행 마켓오세아니아") + "</advrtStmt>",
         "<brand>" + cd(brand) + "</brand>",
         "<rmaterialTypCd>04</rmaterialTypCd>", "<orgnTypCd>02</orgnTypCd>", "<orgnTypDtlsCd>1441</orgnTypDtlsCd>",
         f"<sellerPrdCd>{code}</sellerPrdCd>", "<suplDtyfrPrdClfCd>01</suplDtyfrPrdClfCd>",
         "<forAbrdBuyClf>01</forAbrdBuyClf>", "<importFeeCd>03</importFeeCd>",
         "<prdStatCd>01</prdStatCd>", "<minorSelCnYn>Y</minorSelCnYn>",
         f"<prdImage01>{main_img}</prdImage01>",
         "<htmlDetail>" + cd(clean_detail(R.detail_html(d, code))) + "</htmlDetail>"]
    for g, obj in (("01", "03"), ("02", "03"), ("03", "03"), ("04", "05")):
        x.append(f"<ProductCertGroup><crtfGrpTypCd>{g}</crtfGrpTypCd><crtfGrpObjClfCd>{obj}</crtfGrpObjClfCd></ProductCertGroup>")
    today = datetime.datetime.utcnow() + datetime.timedelta(hours=9)
    end = today.replace(year=today.year + 3) - datetime.timedelta(days=1)
    x += ["<reviewDispYn>Y</reviewDispYn>", "<selPrdClfCd>3y:110</selPrdClfCd>",
          f"<aplBgnDy>{today:%Y/%m/%d}</aplBgnDy>", f"<aplEndDy>{end:%Y/%m/%d}</aplEndDy>",
          f"<selPrc>{p11}</selPrc>"]
    if combos:
        x += ["<optSelectYn>Y</optSelectYn>", "<txtColCnt>1</txtColCnt>",
              f"<optionAllQty>{max(1, stock_total)}</optionAllQty>", "<optionAllAddPrc>0</optionAllAddPrc>",
              "<optionAllAddWght>0</optionAllAddWght>", "<prdExposeClfCd>00</prdExposeClfCd>"]
        for gi, gname in enumerate(names, 1):
            vals = []
            for c in combos:
                v = c.get(f"optionName{gi}")
                if v and v not in vals:
                    vals.append(v)
            title = "사이즈" if "사이즈" in (gname or "") else "색상"
            x.append("<ProductRootOption>" + "<colTitle>" + cd(title) + "</colTitle>" + "".join(
                "<ProductOption><colOptPrice>0</colOptPrice><colValue0>" + cd(v) + "</colValue0></ProductOption>"
                for v in vals) + "</ProductRootOption>")
    x.append(f"<prdSelQty>{max(1, stock_total)}</prdSelQty>")
    x += ["<gftPackTypCd>01</gftPackTypCd>", "<dlvCnAreaCd>01</dlvCnAreaCd>", "<dlvWyCd>01</dlvWyCd>",
          "<dlvEtprsCd>00007</dlvEtprsCd>", f"<dlvSendCloseTmpltNo>{SEND_CLOSE_TMPLT}</dlvSendCloseTmpltNo>",
          "<dlvCstInstBasiCd>05</dlvCstInstBasiCd>",
          f"<dlvCst1>{fee}</dlvCst1>", f"<dlvCst4>{fee}</dlvCst4>", "<dlvCnt1>1</dlvCnt1>",
          "<bndlDlvCnYn>N</bndlDlvCnYn>", "<dlvCstPayTypCd>03</dlvCstPayTypCd>",
          "<jejuDlvCst>0</jejuDlvCst>", "<islandDlvCst>0</islandDlvCst>",
          "<addrSeqOut>2</addrSeqOut>", "<outsideYnOut>Y</outsideYnOut>", "<addrSeqIn>3</addrSeqIn>", "<outsideYnIn>Y</outsideYnIn>",
          "<rtngdDlvCst>25000</rtngdDlvCst>", "<exchDlvCst>50000</exchDlvCst>", "<rtngdDlvCd>01</rtngdDlvCd>",
          "<asDetail>" + cd(R.AS_DETAIL) + "</asDetail>", "<rtngExchDetail>" + cd(R.RTNG_DETAIL) + "</rtngExchDetail>",
          "<dlvClf>02</dlvClf>"]
    x.append(f"<ProductNotification><type>{nt}</type>" + "".join(
        f"<item><code>{c}</code><name>" + cd("상품상세설명 참조") + "</name></item>" for c in R.NOTI[nt])
        + "</ProductNotification>")
    x.append("<prcCmpExpYn>Y</prcCmpExpYn><prcDscCmpExpYn>Y</prcDscCmpExpYn>")
    x.append("</Product>")
    return "".join(x)


def main():
    if MODE not in ("dry-run", "test-one", "apply"):
        sys.exit(f"MODE 값이 잘못됐습니다: {MODE}")
    targets = read_codes("eleven_ugg_targets.txt")
    target_set = set(targets)
    exclude = set(read_codes("eleven_all_codes.txt"))

    api = A.Eleven()
    have = set()
    for no, p in api.list_products().items():
        c = (p.get("sellerPrdCd") or "").upper() or E.code_of(p.get("prdNm"))
        if c:
            have.add(c)
    print(f"대상 {len(targets)}개 / 11번가 기존 코드(전체 상태) {len(exclude)}개 / 지금 판매중·품절 {len(have)}개")

    nv = N.Naver()
    nv.token()
    sydney = {}
    for it in N.Naver.list_products(nv):
        ch = (it.get("channelProducts") or [{}])[0]
        code = (ch.get("sellerManagementCode") or "").upper() or E.code_of(ch.get("name"))
        if code and code not in sydney and ch.get("statusType") in ("SALE", "OUTOFSTOCK"):
            sydney[code] = (it.get("originProductNo"), ch)
    print(f"시드니셀러 상품코드 {len(sydney)}개")

    sup = S.build_supplier(set(BRANDS))

    todo, skipped = [], collections.defaultdict(list)
    for code in targets:
        if ONLY and code not in ONLY:
            continue
        if code in exclude or code in have:
            skipped["11번가에 이미 있음 (중복 방지)"].append(code)
            continue
        if code not in sydney:
            skipped["시드니셀러에 없음 (마켓오세아니아에만 있음)"].append(code)
            continue
        origin_no, ch = sydney[code]
        brand = E.brand_of(ch.get("name"), code)
        if brand not in BRANDS:
            skipped["브랜드 판단 불가"].append(code)
            continue
        ctg = R.CTG.get(str(ch.get("categoryId")))
        if not ctg:
            skipped[f"카테고리 대응 없음"].append(f"{code}(네이버 {ch.get('categoryId')})")
            continue
        sp = int(ch.get("discountedPrice") or ch.get("salePrice") or 0)
        todo.append((origin_no, code, brand, ctg, R.price11(sp), fee11(ch.get("deliveryFee") or 0), ch.get("name")))

    out = [f"모드: {MODE}", f"등록 대상 {len(todo)}개 (대상 목록 {len(targets)}개)"]
    bc = collections.Counter(t[2] for t in todo)
    out.append("브랜드별: " + ", ".join(f"{b} {n}" for b, n in bc.items()))
    for k, v in skipped.items():
        out.append(f"건너뜀 - {k}: {len(v)}개  {', '.join(v[:60])}")

    if MODE == "dry-run":
        out.append("\n등록 예정 목록 (코드 | 브랜드 | 11번가 카테고리 | 11번가 판매가 | 배송비 | 상품명)")
        for origin_no, code, brand, ctg, p11, fee, nm in todo:
            out.append(f"  {code} | {brand} | {ctg} | {p11:,} | {fee:,} | {nm}")
        out.append("\n'시드니셀러' 문구 점검 (등록 예정 상품 XML 전체)")
        bad_n = 0
        for origin_no, code, brand, ctg, p11, fee, nm in todo:
            d, err = nv.get(origin_no)
            if not d:
                continue
            raw = SYD_RE.findall(json.dumps(d, ensure_ascii=False))
            left = SYD_RE.findall(build_xml(d, code, brand, ctg, p11, fee, 1, "x"))
            bad_n += bool(left)
            out.append(f"  {code}: 원본 {len(raw)}곳 -> 11번가용 남은 곳 {len(left)} {set(left) if left else ''}")
            time.sleep(0.2)
        out.append(f"남은 곳 있는 상품: {bad_n}개")
        if todo:
            origin_no, code, brand, ctg, p11, fee, nm = todo[0]
            d, err = nv.get(origin_no)
            if d:
                xml = build_xml(d, code, brand, ctg, p11, fee, 1, rep_image(d))
                xml = re.sub(r"<htmlDetail>.*?</htmlDetail>", "<htmlDetail>…</htmlDetail>", xml, flags=re.S)
                out.append(f"\n예시 XML ({code}):\n{xml}")
    else:
        if MODE == "test-one":
            todo = todo[:1]
        elif MAX_COUNT:
            todo = todo[:MAX_COUNT]
        done = fail = 0
        for origin_no, code, brand, ctg, p11, fee, nm in todo:
            d, err = nv.get(origin_no)
            time.sleep(0.3)
            if d is None:
                out.append(f"❌ {code} 시드니셀러 상세 조회 실패 {err}")
                fail += 1
                continue
            names, combos = R.options_of(d)
            bad = [c for c in combos for k in ("optionName1", "optionName2") if c.get(k) and R.BAD_OPT.search(c[k])]
            if bad:
                out.append(f"❌ {code} 옵션값에 쓸 수 없는 특수문자: {[c.get('optionName1') for c in bad[:3]]}")
                fail += 1
                continue
            main_img = rep_image(d)
            if not main_img or not R.img_ok(main_img):
                out.append(f"❌ {code} 대표이미지 확인 실패: {main_img}")
                fail += 1
                continue
            stock_total = sum(int(c.get("stockQuantity") or 0) for c in combos) if combos else int((d.get("originProduct") or {}).get("stockQuantity") or 0)
            xml = build_xml(d, code, brand, ctg, p11, fee, stock_total or 1, main_img)
            left = SYD_RE.findall(xml)
            if left:
                out.append(f"❌ {code} '시드니셀러' 문구가 남아 있어 등록 안 함: {set(left)}")
                fail += 1
                continue
            r = api.req("POST", "/prodservices/product", xml)
            try:
                root = A.parse(r)
                rc = (root.findtext(".//resultCode") or "").strip()
                msg = (root.findtext(".//message") or "").strip()
                prd = (root.findtext(".//productNo") or "").strip()
            except Exception:
                rc, msg, prd = "", r.text[:300], ""
            if rc not in ("200", "210") or not prd:
                fail += 1
                out.append(f"❌ {code} 등록 실패 HTTP {r.status_code} {rc} {msg[:400]}")
                if fail >= 5:
                    out.append("실패 5건이라 중단")
                    break
                continue
            done += 1
            line = f"✅ {code} [{brand}] 등록 -> 11번가 상품번호 {prd} (판매가 {p11:,}원, 배송비 {fee:,}원)"
            time.sleep(2)
            srows, serr = api.stocks(prd)
            if srows:
                RR = collections.defaultdict(list)
                b2, c2, new = E.plan_opts(d["originProduct"]["name"], A.opt_list(srows), sup, RR, code=code)
                if new and len(new) == len(srows):
                    nset = 0
                    for row, q in zip(srows, new):
                        if E.to_int(row["stckQty"]) != q:
                            ok, m = api.set_stock(prd, row, q)
                            nset += ok
                            time.sleep(0.2)
                    line += f" / 재고 {nset}개 옵션 맞춤 (재고 합계 {sum(new)})"
                else:
                    line += " / ⚠️ 재고 맞춤 못 함 (다음 정기 재고 연동 때 맞춰짐)"
            else:
                line += f" / ⚠️ 재고 조회 실패 {serr}"
            out.append(line)
            time.sleep(1)
        out.insert(2, f"등록 성공 {done} / 실패 {fail}")

    txt = "\n".join(str(x) for x in out)
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
