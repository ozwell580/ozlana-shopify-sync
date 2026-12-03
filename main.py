import os
import requests
import json
import time
from datetime import datetime, timezone

# ================= Configuration =================
OZLANA_TOKEN = os.environ.get("OZLANA_TOKEN")
SHOPIFY_STORE = os.environ.get("SHOPIFY_STORE")

SHOPIFY_CLIENT_ID = os.environ.get("SHOPIFY_CLIENT_ID")
SHOPIFY_CLIENT_SECRET = os.environ.get("SHOPIFY_CLIENT_SECRET")

EVERUGG_BASE_URL = os.environ.get("EVERUGG_BASE_URL", "http://api.everugg.net.au:9990")
EVERUGG_USER_ID = os.environ.get("EVERUGG_USER_ID")
EVERUGG_PASSWORD = os.environ.get("EVERUGG_PASSWORD")

# Ozlana의 prodTradePrice는 GST(부가세) 불포함 원가로 확인됨
# (예: OZ0026 - 본사 사이트 $62 GST불포함 = API 값과 일치).
# 마진은 더 이상 여기서 얹지 않고, GST 10%만 반영해 순수 원가로 Shopify에 반영한다.
# 등급별 마진은 Shopify 카탈로그(가격표)에서 처리한다.
MARGIN_RATE = 1.10
BASE_URL_OZLANA = "http://www.ozlanacms.com.au:30008"

# EverUgg의 Price 필드는 이미 GST(부가세) 포함된 최종 판매가로 확인됨
# (실제 주문 사이트 가격과 API의 Price 필드 값이 정확히 일치, 예: AS2055K 23.1 = 23.1).
# 그러므로 별도로 곱하지 않고 그대로 사용한다.
EVERUGG_GST_MULTIPLIER = 1.0

# DK UGG 재고 API (인증 없음, GET 방식). 재고만 갱신하고 가격은 API에 없어서 건드리지 않는다.
# Shopify 상품은 Variant Barcode에 DK UGG SKU id(13자리 바코드)가 들어 있어 바코드로 매칭한다.
DKUGG_API_URL = os.environ.get(
    "DKUGG_API_URL", "https://api.dkugg.dreamdaytech.com/api/product_stock?num=1"
)

# 재고표(사이트 상품 페이지)에 "마지막 동기화" 시각을 보여주기 위해
# 동기화가 끝나면 Shopify 스토어 메타필드(custom.stock_synced_at)에 완료 시각을 저장한다.
SHOPIFY_GRAPHQL_VERSION = "2025-10"

# ================= Helper Functions =================
# Shopify REST는 초당 2건 제한. 쓰기 요청 사이에 이만큼 쉰다.
WRITE_INTERVAL = 0.55


def same_price(current, new):
    """Shopify에 이미 들어있는 가격과 새 가격이 같은지 (센트 단위 비교)"""
    try:
        return round(float(current), 2) == round(float(new), 2)
    except (TypeError, ValueError):
        return False


def same_qty(current, new):
    try:
        return int(current) == int(new)
    except (TypeError, ValueError):
        return False

def check_env_vars():
    print("=== [환경변수 검증] ===")
    if not SHOPIFY_STORE:
        print("❌ SHOPIFY_STORE 설정 안됨")
    else:
        clean_store = SHOPIFY_STORE.replace("https://", "").strip("/")
        print(f"👉 SHOPIFY_STORE: {clean_store}")

    if not SHOPIFY_CLIENT_ID or not SHOPIFY_CLIENT_SECRET:
        print("❌ SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET 설정 안됨")
    else:
        print(f"👉 SHOPIFY_CLIENT_ID: {SHOPIFY_CLIENT_ID}")

    if not EVERUGG_USER_ID or not EVERUGG_PASSWORD:
        print("⚠️ EVERUGG 환경변수가 일부 설정되지 않았습니다.")
    else:
        print(f"👉 EVERUGG 계정 ID: {EVERUGG_USER_ID}")
    print("=========================")


def get_shopify_access_token():
    if not SHOPIFY_STORE:
        print("❌ SHOPIFY_STORE가 설정되지 않아 토큰을 발급받을 수 없습니다.")
        return None
    if not SHOPIFY_CLIENT_ID or not SHOPIFY_CLIENT_SECRET:
        print("❌ SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET이 설정되지 않았습니다.")
        return None

    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    url = f"https://{store_domain}/admin/oauth/access_token"
    payload = {
        "client_id": SHOPIFY_CLIENT_ID,
        "client_secret": SHOPIFY_CLIENT_SECRET,
        "grant_type": "client_credentials",
    }

    try:
        res = requests.post(url, json=payload, timeout=15)
        if res.status_code == 200:
            data = res.json()
            token = data.get("access_token")
            print(f"-> Shopify 토큰 발급 성공 (범위: {data.get('scope')})")
            return token
        else:
            print(f"❌ Shopify 토큰 발급 실패: {res.status_code} - {res.text}")
    except Exception as e:
        print(f"❌ Shopify 토큰 발급 중 예외: {e}")
    return None


def get_shopify_location_id(shopify_headers):
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/") if SHOPIFY_STORE else ""
    url = f"https://{store_domain}/admin/api/2024-01/locations.json"

    # 다른 작업과 겹쳐 속도 제한(429)에 걸리면 잠깐 기다렸다가 다시 시도
    for attempt in range(6):
        try:
            res = requests.get(url, headers=shopify_headers, timeout=30)
            if res.status_code == 200:
                locations = res.json().get("locations", [])
                if locations:
                    loc_id = locations[0]["id"]
                    print(f"-> Location ID 조회 성공: {loc_id}")
                    return loc_id
                print("[Location API] 위치 정보가 비어 있습니다.")
                return None
            if res.status_code == 429 or res.status_code >= 500:
                wait = float(res.headers.get("Retry-After", 2)) + attempt * 2
                print(f"[Location API] {res.status_code} - {wait:.0f}초 후 재시도 ({attempt + 1}/6)")
                time.sleep(wait)
                continue
            print(f"[Location API 에러 상세]: {res.text}")
            return None
        except Exception as e:
            print(f"Location ID 조회 중 예외 발생: {e}")
            time.sleep(2 * (attempt + 1))
    return None

def set_shopify_inventory(inventory_item_id, location_id, quantity, shopify_headers):
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    url = f"https://{store_domain}/admin/api/2024-01/inventory_levels/set.json"
    payload = {
        "location_id": location_id,
        "inventory_item_id": inventory_item_id,
        "available": quantity
    }
    ok = set_shopify_inventory_retry(inventory_item_id, location_id, quantity, shopify_headers)
    time.sleep(WRITE_INTERVAL)
    return ok


def set_shopify_price(variant_id, price, shopify_headers):
    """variant 가격을 갱신한다. 네트워크 순간 끊김(SSL/커넥션 리셋)에도 몇 번 재시도한다."""
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    url = f"https://{store_domain}/admin/api/2024-01/variants/{variant_id}.json"
    payload = {"variant": {"id": variant_id, "price": f"{price:.2f}"}}

    for attempt in range(5):
        try:
            res = requests.put(url, headers=shopify_headers, json=payload, timeout=30)
        except Exception as e:
            time.sleep(2 * (attempt + 1))
            continue
        if res.status_code == 200:
            time.sleep(WRITE_INTERVAL)
            return True
        if res.status_code == 429:
            wait = float(res.headers.get("Retry-After", 2))
            time.sleep(wait)
            continue
        if res.status_code >= 500:
            time.sleep(2 * (attempt + 1))
            continue
        print(f"가격 입력 실패 (Variant ID {variant_id}): {res.status_code} - {res.text[:200]}")
        return False
    print(f"가격 입력 최종 실패 (Variant ID {variant_id}): 재시도 모두 실패")
    return False


def get_existing_shopify_variants(shopify_headers):
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    sku_map = {}
    url = f"https://{store_domain}/admin/api/2024-01/products.json?limit=250"

    retries = 0
    while url:
        try:
            res = requests.get(url, headers=shopify_headers, timeout=60)
            if (res.status_code == 429 or res.status_code >= 500) and retries < 6:
                retries += 1
                wait = float(res.headers.get("Retry-After", 2)) + retries * 2
                print(f"[Product API] {res.status_code} - {wait:.0f}초 후 재시도 ({retries}/6)")
                time.sleep(wait)
                continue
            if res.status_code != 200:
                print(f"[Product API 에러 응답]: {res.status_code} - {res.text}")
                break
            retries = 0
            time.sleep(0.5)  # 페이지 사이 간격 (초당 2건 제한 여유)

            products = res.json().get("products", [])
            for p in products:
                for v in p.get("variants", []):
                    info = {
                        "variant_id": v.get("id"),
                        "inventory_item_id": v.get("inventory_item_id"),
                        # 바뀐 것만 갱신하기 위해 현재 값도 저장
                        "price": v.get("price"),
                        "qty": v.get("inventory_quantity"),
                        "inventory_management": v.get("inventory_management"),
                    }
                    sku = v.get("sku")
                    if sku:
                        sku_map[str(sku).strip().upper()] = info
                    # DK UGG 매칭용: 바코드도 따로 저장 (SKU와 겹치지 않게 BARCODE: 접두어 사용)
                    barcode = v.get("barcode")
                    if barcode:
                        sku_map["BARCODE:" + str(barcode).strip().upper()] = info

            link_header = res.headers.get("Link")
            url = None
            if link_header:
                links = link_header.split(",")
                for link in links:
                    if 'rel="next"' in link:
                        url = link.split(";")[0].strip("<> ")
        except Exception as e:
            print(f"쇼피파이 Variant 매핑 중 오류: {e}")
            break

    return sku_map

# ================= EverUgg Specific Sync =================
def get_everugg_token():
    """EverUgg 토큰 발급 - GET /Api/Token/getToken (쿼리 파라미터: user, password)
    EverUgg 서버가 종종 응답이 느려서, 넉넉한 타임아웃과 재시도를 둔다."""
    if not EVERUGG_USER_ID or not EVERUGG_PASSWORD:
        print("EverUgg 계정 정보가 없어 EverUgg 동기화를 건너뜁니다.")
        return None

    login_url = f"{EVERUGG_BASE_URL}/Api/Token/getToken"
    params = {"user": EVERUGG_USER_ID, "password": EVERUGG_PASSWORD}

    for attempt in range(3):
        try:
            res = requests.get(login_url, params=params, timeout=30)
            if res.status_code == 200:
                body = res.json()
                result_obj = body.get("result", {})
                token = result_obj.get("token") if isinstance(result_obj, dict) else None
                print(f"-> EverUgg 토큰 발급 결과: {body.get('msg')}")
                return token
            else:
                print(f"EverUgg 토큰 발급 실패 ({attempt + 1}차 시도): {res.status_code} - {res.text}")
        except Exception as e:
            print(f"EverUgg 토큰 발급 중 예외 ({attempt + 1}차 시도): {e}")

        if attempt < 2:
            wait = 10 * (attempt + 1)
            print(f"  {wait}초 후 재시도합니다...")
            time.sleep(wait)

    return None

def fetch_everugg_stock_list(endpoint_path, token):
    """AuStock 또는 SydStock 등 전체 재고 목록 조회 (여러 응답 형식에 대응)"""
    url = f"{EVERUGG_BASE_URL.rstrip('/')}/{endpoint_path.lstrip('/')}"
    params = {"token": token}
    headers = {"Accept": "application/json"}
    try:
        res = requests.get(url, params=params, headers=headers, timeout=30)
        print(f"\nDEBUG [{endpoint_path}] URL: {res.url}")
        print(f"DEBUG [{endpoint_path}] Status: {res.status_code}")
        print(f"DEBUG [{endpoint_path}] Content-Type: {res.headers.get('Content-Type')}")
        print(f"DEBUG [{endpoint_path}] Raw Response: {res.text[:1000]}")
        res.raise_for_status()

        try:
            body = res.json()
        except ValueError:
            print(f"❌ JSON 응답이 아닙니다: {res.text[:500]}")
            return []

        print(f"DEBUG body type: {type(body).__name__}")

        if isinstance(body, list):
            result = body
        elif isinstance(body, dict):
            result = None
            for key in ("result", "data", "items", "list"):
                if key in body and body[key] is not None:
                    result = body[key]
                    print(f"DEBUG 선택된 최상위 키: {key}")
                    break
            if result is None:
                result = body
            if isinstance(result, dict):
                nested_result = None
                for key in ("data", "items", "list", "result"):
                    if key in result and isinstance(result[key], list):
                        nested_result = result[key]
                        print(f"DEBUG 선택된 내부 키: {key}")
                        break
                if nested_result is not None:
                    result = nested_result
                else:
                    result = [
                        {"sku": sku, "quantity": quantity}
                        for sku, quantity in result.items()
                    ]
        else:
            print(f"❌ 예상하지 못한 응답 형식: {type(body).__name__}")
            return []

        print(f"✅ {endpoint_path} 파싱 성공: {len(result)}건")
        if result:
            print(f"DEBUG 첫 번째 재고 데이터: {result[0]}")
        return result

    except requests.exceptions.Timeout:
        print(f"❌ {endpoint_path} 요청 시간 초과")
    except requests.exceptions.HTTPError as e:
        print(f"❌ HTTP 오류: {e}")
    except requests.exceptions.RequestException as e:
        print(f"❌ 네트워크 요청 오류: {e}")
    except Exception as e:
        print(f"❌ {endpoint_path} 처리 중 예외: {type(e).__name__}: {e}")
    return []

def fetch_everugg_stocks():
    """EverUgg 재고 데이터 가져오기 (AuStock + SydStock + SydrhStock 호주 창고 3곳 합산)"""
    token = get_everugg_token()
    if not token:
        print("EverUgg 토큰을 가져오지 못했습니다.")
        return []

    au_stock = fetch_everugg_stock_list("/Api/Stock/AuStock", token)
    syd_stock = fetch_everugg_stock_list("/Api/Stock/SydStock", token)
    sydrh_stock = fetch_everugg_stock_list("/Api/Stock/SydrhStock", token)

    combined = {}
    for item in au_stock + syd_stock + sydrh_stock:
        if not isinstance(item, dict):
            continue
        barcode = str(item.get("Barcode", "")).strip()
        if not barcode:
            continue
        qty = int(item.get("AvaiStockQty", 0) or 0)
        if barcode not in combined:
            combined[barcode] = dict(item)
            combined[barcode]["AvaiStockQty"] = qty
        else:
            combined[barcode]["AvaiStockQty"] += qty

    return list(combined.values())

def build_everugg_sku_candidates(item):
    """EverUgg 재고 항목 하나에서 쇼피파이 SKU로 매칭해볼 후보 목록 생성.
    실제 업로드 CSV 확인 결과 정식 규칙: AS-{ProductCode}-{ColorName}-{Size}
    - 가방/액세서리처럼 사이즈가 없는 상품은 AS-{ProductCode}-{ColorName} 형태로 등록됨
    - 에버어그가 사이즈를 "One Size"로 줄 때도 있어 사이즈 유무와 무관하게 2단 후보도 생성
    - KIDS 신발은 에버어그가 나이대 사이즈(4-5, 6-7 등)로 주지만 Shopify는 발 크기(25, 27 등)로
      등록되어 있어 매핑 필요
    - 의류류는 에버어그가 약자(S/M/L/XL)로 주지만 Shopify는 전체 단어(SMALL/MEDIUM/LARGE/EXTRA-LARGE)
      로 등록되어 있어 매핑 필요
    """
    barcode = str(item.get("Barcode", "")).strip().upper()
    product_code = str(item.get("ProductCode", "")).strip().upper()
    color_name = str(item.get("ColorName", "")).strip().upper()
    color_code = str(item.get("ColorCode", "")).strip().upper()
    size = str(item.get("Size", "")).strip().upper()

    color_name_dash = color_name.replace(" ", "-")
    color_code_dash = color_code.replace(" ", "-")

    KIDS_SHOE_SIZE_MAP = {
        "4-5": "25", "6-7": "27", "8-10": "29", "11-12": "31", "13-2": "33",
    }
    CLOTHING_SIZE_MAP = {
        "S": "SMALL", "M": "MEDIUM", "L": "LARGE", "XL": "EXTRA-LARGE",
    }

    mapped_sizes = [size]
    if size in KIDS_SHOE_SIZE_MAP:
        mapped_sizes.append(KIDS_SHOE_SIZE_MAP[size])
    if size in CLOTHING_SIZE_MAP:
        mapped_sizes.append(CLOTHING_SIZE_MAP[size])

    candidates = []

    for s in mapped_sizes:
        if product_code and color_name and s:
            candidates.append(f"AS-{product_code}-{color_name}-{s}")
            candidates.append(f"AS-{product_code}-{color_name_dash}-{s}")
        if product_code and color_code and s:
            candidates.append(f"AS-{product_code}-{color_code}-{s}")
            candidates.append(f"AS-{product_code}-{color_code_dash}-{s}")

    if product_code and color_name:
        candidates.append(f"AS-{product_code}-{color_name}")
        candidates.append(f"AS-{product_code}-{color_name_dash}")
    if product_code and color_code:
        candidates.append(f"AS-{product_code}-{color_code}")
        candidates.append(f"AS-{product_code}-{color_code_dash}")

    if barcode:
        candidates.append(barcode)

    return candidates

# ================= DK UGG Specific Sync =================
def fetch_dkugg_products():
    """DK UGG 전체 상품/재고 조회 (GET, 인증 없음). 서버가 느릴 때를 대비해 재시도한다."""
    for attempt in range(3):
        try:
            res = requests.get(DKUGG_API_URL, timeout=120)
            if res.status_code == 200:
                body = res.json()
                if isinstance(body, dict):
                    if isinstance(body.get("products"), list):
                        return body["products"]
                    inner = body.get("data")
                    if isinstance(inner, dict) and isinstance(inner.get("products"), list):
                        return inner["products"]
                    if isinstance(inner, list):
                        return inner
                print(f"❌ DK UGG 응답 형식이 예상과 다릅니다: {res.text[:300]}")
                return []
            print(f"DK UGG API 실패 ({attempt + 1}차 시도): {res.status_code} - {res.text[:200]}")
        except Exception as e:
            print(f"DK UGG API 예외 ({attempt + 1}차 시도): {e}")
        if attempt < 2:
            time.sleep(10 * (attempt + 1))
    return []


def set_shopify_inventory_retry(inventory_item_id, location_id, quantity, shopify_headers):
    """재고 입력 + 속도 제한(429)·서버 오류 시 재시도"""
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    url = f"https://{store_domain}/admin/api/2024-01/inventory_levels/set.json"
    payload = {
        "location_id": location_id,
        "inventory_item_id": inventory_item_id,
        "available": quantity
    }
    for attempt in range(4):
        try:
            res = requests.post(url, headers=shopify_headers, json=payload, timeout=30)
        except Exception:
            time.sleep(2 * (attempt + 1))
            continue
        if res.status_code == 200:
            return True
        if res.status_code == 429:
            time.sleep(float(res.headers.get("Retry-After", 2)))
            continue
        if res.status_code >= 500:
            time.sleep(2 * (attempt + 1))
            continue
        print(f"재고 입력 실패 (Item ID {inventory_item_id}): {res.status_code} - {res.text[:200]}")
        return False
    return False


def sync_dkugg(shopify_variants, location_id, shopify_headers):
    print("2-3. DK UGG API 수집 중...")
    products = fetch_dkugg_products()
    if not products:
        print("-> DK UGG 재고 데이터를 가져오지 못했습니다.")
        return False

    total_skus = sum(len(p.get("skus") or []) for p in products if isinstance(p, dict))
    print(f"-> DK UGG 상품 {len(products)}개 / 옵션 {total_skus}건 수집 완료!")

    dk_updated = 0
    dk_failed = 0
    dk_same = 0
    dk_unmatched = []

    for prod in products:
        if not isinstance(prod, dict):
            continue
        code = str(prod.get("id", "")).strip()
        for s in prod.get("skus") or []:
            if not isinstance(s, dict):
                continue
            barcode = str(s.get("id", "")).strip().upper()
            if not barcode:
                continue

            # 재고가 숫자가 아닌 경우(sufficient/shortage/out) 대비
            raw_stock = s.get("stock", 0)
            try:
                qty = max(int(str(raw_stock).strip()), 0)
            except ValueError:
                qty = {"sufficient": 10, "shortage": 2, "out": 0}.get(str(raw_stock).strip().lower(), 0)

            matched = shopify_variants.get("BARCODE:" + barcode) or shopify_variants.get(barcode)
            if not matched:
                dk_unmatched.append(f"{code}/{s.get('color')}/{s.get('size')}")
                continue

            if same_qty(matched.get("qty"), qty):
                dk_same += 1
                continue

            inv_item_id = matched["inventory_item_id"]
            if inv_item_id and set_shopify_inventory(inv_item_id, location_id, qty, shopify_headers):
                dk_updated += 1
            else:
                dk_failed += 1

    print(f"-> [DK UGG] 총 {dk_updated}개 옵션 재고 세팅 완료! (변동 없음 {dk_same}개, 실패 {dk_failed}개)")
    if dk_unmatched:
        print(f"-> [DK UGG] Shopify에 없는 옵션 {len(dk_unmatched)}개 (예시 최대 10개): {dk_unmatched[:10]}")
    return True



# ================= 오즈라나 창고별 재고 메타필드 =================
OZLANA_SYDNEY_WH = "49"
OZLANA_CHINA_WH = "55"


def save_ozlana_warehouse_metafields(rows, shopify_headers):
    """rows: [(variant_id, 시드니재고, 중국재고)] -> 변형 메타필드
    custom.stock_sydney / custom.stock_china 에 저장 (사이트 재고표에서 창고별로 나눠 표시)"""
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    url = f"https://{store_domain}/admin/api/{SHOPIFY_GRAPHQL_VERSION}/graphql.json"
    mutation = """
    mutation($m: [MetafieldsSetInput!]!) {
      metafieldsSet(metafields: $m) { userErrors { field message } }
    }"""
    items = []
    for variant_id, syd, cn in rows:
        gid = f"gid://shopify/ProductVariant/{variant_id}"
        items.append({"ownerId": gid, "namespace": "custom", "key": "stock_sydney",
                      "type": "number_integer", "value": str(int(syd))})
        items.append({"ownerId": gid, "namespace": "custom", "key": "stock_china",
                      "type": "number_integer", "value": str(int(cn))})
    ok = fail = 0
    for i in range(0, len(items), 25):  # metafieldsSet 은 한 번에 최대 25개
        chunk = items[i:i + 25]
        for attempt in range(4):
            try:
                res = requests.post(url, headers=shopify_headers,
                                    json={"query": mutation, "variables": {"m": chunk}}, timeout=60)
                body = res.json()
            except Exception as e:
                print(f"창고별 재고 메타필드 저장 예외: {e}")
                time.sleep(2 * (attempt + 1))
                continue
            if body.get("errors"):
                if "THROTTLED" in str(body["errors"]):
                    time.sleep(3)
                    continue
                print(f"창고별 재고 메타필드 저장 실패: {str(body['errors'])[:200]}")
                fail += len(chunk)
                break
            errs = ((body.get("data") or {}).get("metafieldsSet") or {}).get("userErrors") or []
            if errs:
                print(f"창고별 재고 메타필드 오류: {errs[:3]}")
                fail += len(chunk)
            else:
                ok += len(chunk)
            break
        time.sleep(0.5)
    print(f"-> [Ozlana] 창고별(시드니/중국) 재고 메타필드 {ok // 2}개 옵션 저장 (실패 {fail // 2}개)")

# ================= 동기화 시각 저장 =================
def save_sync_time(shopify_headers, brands_ok):
    """동기화 완료 시각(UTC)을 Shopify 스토어 메타필드 custom.stock_synced_at에 저장.
    사이트 재고표에는 시드니 시간으로 바뀌어 표시된다."""
    store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
    url = f"https://{store_domain}/admin/api/{SHOPIFY_GRAPHQL_VERSION}/graphql.json"
    try:
        res = requests.post(url, headers=shopify_headers, json={"query": "{ shop { id } }"}, timeout=30)
        shop_id = res.json()["data"]["shop"]["id"]

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mutation = """
        mutation($m: [MetafieldsSetInput!]!) {
          metafieldsSet(metafields: $m) { userErrors { field message } }
        }"""
        metafields = [{
            "ownerId": shop_id,
            "namespace": "custom",
            "key": "stock_synced_at",
            "type": "date_time",
            "value": now,
        }]
        res = requests.post(url, headers=shopify_headers,
                            json={"query": mutation, "variables": {"m": metafields}}, timeout=30)
        body = res.json()
        errors = (body.get("data") or {}).get("metafieldsSet", {}).get("userErrors") if body.get("data") else body.get("errors")
        if errors:
            print(f"❌ 동기화 시각 저장 실패: {errors}")
        else:
            print(f"-> 동기화 시각 저장 완료: {now} (UTC) / 성공 브랜드: {', '.join(brands_ok)}")
    except Exception as e:
        print(f"❌ 동기화 시각 저장 중 예외: {e}")


# ================= Main Sync Execution =================
def sync_data():
    check_env_vars()

    access_token = get_shopify_access_token()
    if not access_token:
        print("Error: Shopify 접근 토큰을 발급받지 못해 동기화를 중단합니다.")
        return

    shopify_headers = {
        "X-Shopify-Access-Token": access_token,
        "Content-Type": "application/json"
    }

    print("1. 쇼피파이 Location ID 및 기존 Variant 수집 중...")
    location_id = get_shopify_location_id(shopify_headers)
    if not location_id:
        print("Error: 쇼피파이 Location ID를 불러오지 못했습니다.")
        return

    shopify_variants = get_existing_shopify_variants(shopify_headers)
    print(f"-> 총 {len(shopify_variants)}개 쇼피파이 SKU 매핑 완료")

    # 이번 회차에 재고를 정상으로 받아온 브랜드 (하나라도 있으면 동기화 시각 저장)
    brands_ok = []

    if OZLANA_TOKEN:
        print("2-1. 오즈라나 /stocks API 수집 중 (시드니+중국 창고)...")
        try:
            import ozlana_api  # 시드니+중국 창고 재고 합산
            products = ozlana_api.get_all_stocks()
            if products is None:
                print("-> [Ozlana] 재고 조회 실패, 이번 회차는 오즈라나 재고 유지")
            else:
                print(f"-> [Ozlana] 창고별 재고: {ozlana_api.summary_text()}")

                updated_count = 0
                same_count = 0
                store_domain = SHOPIFY_STORE.replace("https://", "").strip("/")
                wh_rows = {}  # variant_id -> (시드니, 중국)  창고별 재고표용

                for prod in products:
                    if not isinstance(prod, dict): continue
                    raw_prod_mark = str(prod.get("prodMark", "")).strip().upper()
                    converted_mark = raw_prod_mark.replace("OZ3", "OZ") if raw_prod_mark.startswith("OZ3") else raw_prod_mark
                    color_name = str(prod.get("colorName", "")).strip().upper()

                    try: trade_price = float(prod.get("prodTradePrice") or 0)
                    except: trade_price = 0.0
                    final_price = f"{round(trade_price * MARGIN_RATE, 2):.2f}" if trade_price > 0 else "0.00"

                    for s in prod.get("stocks", []):
                        if not isinstance(s, dict): continue
                        raw_size = str(s.get("sizeRemark", "")).strip()
                        size_clean = raw_size.split("#")[0] if "#" in raw_size else raw_size
                        stock_num = int(s.get("stockNum", 0))

                        possible_skus = [
                            f"OZL-{converted_mark}-{color_name}-{size_clean}",
                            f"OZL-{raw_prod_mark}-{color_name}-{size_clean}",
                            f"OZL-{converted_mark}-{size_clean}",
                            f"OZL-{raw_prod_mark}-{size_clean}",
                            f"{converted_mark}-{color_name}-{size_clean}",
                            f"{raw_prod_mark}-{size_clean}"
                        ]

                        matched_variant = None
                        for target_sku in possible_skus:
                            if target_sku.upper() in shopify_variants:
                                matched_variant = shopify_variants[target_sku.upper()]
                                break

                        if matched_variant:
                            variant_id = matched_variant["variant_id"]
                            inv_item_id = matched_variant["inventory_item_id"]

                            wh = s.get("warehouseStocks") or {}
                            wh_rows[variant_id] = (int(wh.get(OZLANA_SYDNEY_WH, 0) or 0),
                                                   int(wh.get(OZLANA_CHINA_WH, 0) or 0))

                            if not (same_price(matched_variant.get("price"), final_price)
                                    and matched_variant.get("inventory_management") == "shopify"):
                                update_url = f"https://{store_domain}/admin/api/2024-01/variants/{variant_id}.json"
                                update_payload = {"variant": {"id": variant_id, "price": final_price, "inventory_management": "shopify"}}
                                try:
                                    requests.put(update_url, headers=shopify_headers, json=update_payload, timeout=30)
                                except Exception as e:
                                    print(f"Ozlana 가격 입력 실패 (Variant ID {variant_id}): {e}")
                                time.sleep(WRITE_INTERVAL)

                            if same_qty(matched_variant.get("qty"), stock_num):
                                same_count += 1
                            elif inv_item_id and set_shopify_inventory(inv_item_id, location_id, stock_num, shopify_headers):
                                updated_count += 1

                print(f"-> [Ozlana] 총 {updated_count}개 옵션 재고 세팅 완료! (변동 없음 {same_count}개)")
                if wh_rows:
                    save_ozlana_warehouse_metafields(
                        [(vid, syd, cn) for vid, (syd, cn) in wh_rows.items()], shopify_headers)
                brands_ok.append("Ozlana")
        except Exception as e:
            print(f"Ozlana 동기화 중 에러: {e}")

    print("2-2. EverUgg API 수집 중...")
    everugg_data = fetch_everugg_stocks()
    if everugg_data:
        print(f"-> EverUgg 데이터 {len(everugg_data)}건 수집 완료!")

        eu_updated_count = 0
        eu_price_updated_count = 0
        eu_same_count = 0
        eu_price_same_count = 0
        eu_unmatched = []

        for item in everugg_data:
            qty = int(item.get("AvaiStockQty", 0) or 0)
            candidates = build_everugg_sku_candidates(item)

            matched_variant = None
            for target_sku in candidates:
                if target_sku.upper() in shopify_variants:
                    matched_variant = shopify_variants[target_sku.upper()]
                    break

            if matched_variant:
                inv_item_id = matched_variant["inventory_item_id"]
                variant_id = matched_variant["variant_id"]

                if same_qty(matched_variant.get("qty"), qty):
                    eu_same_count += 1
                elif inv_item_id and set_shopify_inventory(inv_item_id, location_id, qty, shopify_headers):
                    eu_updated_count += 1

                # 가격도 매번 최신 원가(GST 제외) 기준으로 GST 10% 포함해서 갱신
                try:
                    raw_price = float(item.get("Price", 0) or 0)
                except (TypeError, ValueError):
                    raw_price = 0.0

                if raw_price > 0 and variant_id:
                    new_price = round(raw_price * EVERUGG_GST_MULTIPLIER, 2)
                    if same_price(matched_variant.get("price"), new_price):
                        eu_price_same_count += 1
                    elif set_shopify_price(variant_id, new_price, shopify_headers):
                        eu_price_updated_count += 1
            else:
                eu_unmatched.append(candidates[0] if candidates else "UNKNOWN")

        print(f"-> [EverUgg] 총 {eu_updated_count}개 옵션 재고 세팅 완료! (변동 없음 {eu_same_count}개)")
        print(f"-> [EverUgg] 총 {eu_price_updated_count}개 옵션 가격(GST 10% 포함) 세팅 완료! (변동 없음 {eu_price_same_count}개)")
        if eu_unmatched:
            print(f"-> [EverUgg] 매칭 실패 SKU 예시 (최대 10개): {eu_unmatched[:10]}")
        brands_ok.append("EverUgg")
    else:
        print("-> EverUgg 재고 데이터를 가져오지 못했습니다.")

    try:
        if sync_dkugg(shopify_variants, location_id, shopify_headers):
            brands_ok.append("DK UGG")
    except Exception as e:
        print(f"DK UGG 동기화 중 에러: {e}")

    print("2-4. 오즈웨어(OZWEAR UGG) 재고 동기화 중...")
    try:
        import sync_ozwear_inventory  # 오즈웨어 전용 스크립트 (같은 저장소)
        if sync_ozwear_inventory.sync_ozwear_inventory():
            brands_ok.append("Ozwear")
        else:
            print("-> [Ozwear] 이번 회차 오즈웨어 재고 동기화 실패 (기존 재고 유지)")
    except Exception as e:
        print(f"오즈웨어 동기화 중 에러: {e}")

    print("3. 동기화 시각 저장 중...")
    if brands_ok:
        save_sync_time(shopify_headers, brands_ok)
    else:
        print("-> 이번 회차는 성공한 브랜드가 없어 동기화 시각을 갱신하지 않습니다.")

if __name__ == "__main__":
    sync_data()
