"""재고 연동 점검 에이전트 (스마트스토어 수정양식 리포트 자동 검사)

smartstore_stock_sync.py 가 만든 리포트(smartstore_stock_report.txt, sydneyseller_stock_report.txt)를 읽어서
재고가 제대로 연동되지 않는 상품이 있는지 검사한다.

- 위험: 재고가 아예 연동되지 않는 상품 (초과판매 위험)
    · 간편 입력 옵션(엑셀 수정 불가, 업로드 제외)  -> 스마트스토어 재고가 영원히 안 바뀜
    · 업로드 파일 상품 수 0                         -> 연동 자체가 안 됨
    · 리포트 파일 자체가 없음                       -> 스크립트 실패
- 확인필요: 사람이 한번 봐야 하는 상품
    · 오즈 못 찾은 상품(재고 유지), 중복 등록 상품, 추정 매칭 색상
- 참고: 공급처에 없는 상품/색상/사이즈 -> 자동 품절 처리 (정상 동작)

위험 항목이 하나라도 있으면 실패(빨간 X)로 끝나서 GitHub이 메일로 알려준다.
결과 요약은 Actions 실행 화면(Summary)에 표로 보인다.
"""
import os
import re
import sys

REPORTS = [
    ("마켓오세아니아", "smartstore_stock_report.txt", True),   # 반드시 있어야 함
    ("시드니셀러", "sydneyseller_stock_report.txt", False),     # 있으면 검사
]

DANGER = ["간편 입력 옵션(엑셀 수정 불가, 업로드 제외)"]

# 단종이지만 리뷰 때문에 삭제하지 않고 남겨둔 상품 (스마트스토어에서 품절/판매중지로 직접 관리)
# 여기 적은 모델코드는 간편 입력 옵션이어도 '위험'으로 세지 않음 -> 단종 상품 추가 시 여기에 코드만 추가
DISCONTINUED = {"AS3075"}
CHECK = ["오즈 못 찾은 상품(재고 유지)", "중복 등록 상품(확인 권장)", "추정 매칭 색상(확인 권장)"]
INFO = ["공급처에 없는 상품(품절)", "공급처에 없는 색상(품절)", "공급처에 없는 사이즈(품절)"]


def parse(path):
    text = open(path, encoding="utf-8").read()
    counts, sections = {}, {}
    head = text.split("\n\n■", 1)[0]
    for line in head.splitlines():
        m = re.match(r"^(.+?):\s*(\d+)", line.strip())
        if m:
            counts[m.group(1).strip()] = int(m.group(2))
    for block in text.split("■ ")[1:]:
        lines = block.splitlines()
        title = re.sub(r"\s*\(\d+\)\s*$", "", lines[0]).strip()
        sections[title] = [l.strip() for l in lines[1:] if l.strip()]
    return counts, sections


def main():
    out = []      # Summary 마크다운
    danger_total = 0
    for store, path, required in REPORTS:
        if not os.path.exists(path):
            if required:
                out.append(f"## ❌ {store}: 리포트 파일이 없습니다 ({path}) — 재고 연동 스크립트가 실패했어요")
                danger_total += 1
            continue
        counts, sections = parse(path)
        uploaded = counts.get("업로드 파일 상품 수", 0)
        out.append(f"## {store} 재고 연동 점검")
        out.append(f"업로드 대상 상품: **{uploaded}개**")
        if uploaded == 0:
            out.append("- ❌ **위험**: 업로드할 상품이 0개 — forms 폴더 수정양식을 확인하세요")
            danger_total += 1

        # 단종 상품은 위험 목록에서 빼서 따로 표시
        disc_items = []
        for key in DANGER:
            items = sections.get(key, [])
            keep = [i for i in items if i.split()[0].upper() not in DISCONTINUED]
            disc_items += [i for i in items if i.split()[0].upper() in DISCONTINUED]
            sections[key] = keep
            if key in counts:
                counts[key] = len(keep)

        rows = []
        for key in DANGER:
            n = counts.get(key, 0)
            if n:
                danger_total += n
                rows.append(("❌ 위험", key, n))
        if disc_items:
            rows.append(("ℹ️ 참고", "단종 상품(리뷰 때문에 유지, 연동 제외)", len(disc_items)))
        for key in CHECK:
            n = counts.get(key, 0)
            if n:
                rows.append(("⚠️ 확인필요", key, n))
        for key in INFO:
            n = counts.get(key, 0)
            if n:
                rows.append(("ℹ️ 참고(자동 품절)", key, n))
        if rows:
            out.append("| 구분 | 항목 | 개수 |")
            out.append("|---|---|---|")
            for level, key, n in rows:
                out.append(f"| {level} | {key} | {n} |")
        else:
            out.append("✅ 문제 없음")

        for key in DANGER:
            items = sections.get(key, [])
            if items:
                out.append(f"\n**{key}** — 스마트스토어에서 옵션을 '직접 입력하기 + 조합형'으로 바꿔야 재고가 연동돼요")
                out.extend(f"- {i}" for i in items)
        for key in CHECK:
            items = sections.get(key, [])
            if items:
                out.append(f"\n**{key}**")
                out.extend(f"- {i}" for i in items[:30])
                if len(items) > 30:
                    out.append(f"- … 외 {len(items) - 30}개 (리포트 파일 참고)")
        out.append("")

    verdict = (f"# ❌ 재고 연동 점검 실패 — 재고가 연동되지 않는 상품 {danger_total}건"
               if danger_total else "# ✅ 재고 연동 점검 통과")
    summary = verdict + "\n\n" + "\n".join(out)
    print(summary)
    step = os.environ.get("GITHUB_STEP_SUMMARY")
    if step:
        with open(step, "a", encoding="utf-8") as f:
            f.write(summary + "\n")
    with open("sync_check_result.md", "w", encoding="utf-8") as f:
        f.write(summary + "\n")
    sys.exit(1 if danger_total else 0)


if __name__ == "__main__":
    main()
