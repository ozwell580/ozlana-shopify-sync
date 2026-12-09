"""재고 연동 점검 에이전트 (모든 재고 연동 리포트 자동 검사)

재고 연동이 끝나면 리포트를 읽어서 '재고가 연동되지 않은 상품'을 모델명(상품코드)과 함께 뽑아준다.
마켓오세아니아·시드니셀러(엑셀), 시드니셀러(커머스API), 11번가(Open API) 리포트를 모두 같은 규칙으로 검사한다.

- 🚨 위험: 재고가 연동되지 않아 주문이 들어올 수 있는 상품 (초과판매 -> 주문 취소 -> 페널티)
    · 리포트 제목에 '재고 유지', '건너뜀', '업로드 제외'가 들어간 항목 (일부러 뺀 항목은 IGNORE 참고)
    · 공급처(본사) 조회 실패, 공급처 이상으로 건너뛴 브랜드, 변경 실패(❌)
    · 마켓오세아니아·시드니셀러 엑셀: 스토어엔 재고가 있는데 본사 품절인 상품 -> 업로드 파일을 바로 올려야 함
    · 브랜드를 못 알아봐서 '다른 브랜드'로 빠졌는데 상품명에 어그/오즈/에버/DK 가 있는 상품
- ⚠️ 확인필요: 사람이 한번 봐야 하는 상품 (추정 매칭 색상, 중복 등록, 일부 옵션만 본사 품절 등)
- ℹ️ 참고: 본사에 없어서 자동 품절 처리된 상품/색상/사이즈 (정상 동작)
    · 단, 상품코드가 없어서 품절된 상품은 ⚠️ 확인필요로 올림 (코드만 넣으면 다시 연동됨)

위험 항목이 하나라도 있으면 실패(빨간 X)로 끝나서 GitHub이 메일로 알려준다.
결과는 Actions 실행 화면 Summary 와 실행 로그, sync_check_result.md 에 모델명 목록으로 나온다.

검사할 리포트는 환경변수 REPORTS 로 지정 ("이름=파일,이름=파일"). 비우면 아래 DEFAULT_REPORTS.
파일 이름 앞에 ! 를 붙이면 반드시 있어야 하는 리포트 (없으면 위험).
"""
import os
import re
import sys

DEFAULT_REPORTS = "마켓오세아니아=!smartstore_stock_report.txt,시드니셀러(엑셀)=sydneyseller_stock_report.txt"

# 일부러 연동에서 뺀 항목 (위험으로 세지 않음)
IGNORE = {
    "기타 브랜드(업로드 제외)",        # 건강식품 등 어그 아닌 상품
    "다른 브랜드 (건너뜀)",
    "다른 브랜드·공급처 없음 (건너뜀)",
    "연동 제외 (스토어 재고 그대로 둠)",  # naver_stock_sync.py SKIP_CODES
}
# 다른 브랜드로 빠졌어도 상품명에 이게 있으면 어그일 수 있으니 위험으로 올림
UGG_RE = re.compile(r"어그|UGG|오즈웨어|오즈라나|에버어그|OZWEAR|OZLANA|EVERUGG|\bDK\b", re.I)

# 단종이지만 리뷰 때문에 삭제하지 않고 남겨둔 상품 (스마트스토어에서 품절/판매중지로 직접 관리)
# 여기 적은 모델코드는 연동이 안 돼도 '위험'으로 세지 않음 -> 단종 상품 추가 시 여기에 코드만 추가
DISCONTINUED = {"AS3075"}

DANGER_RE = re.compile(r"재고 유지|건너뜀|업로드 제외|^❌|공급처 이상|예상과 다름|조회 실패|본사 품절\(상품 전체\)")
CHECK_RE = re.compile(r"확인 권장|확인 필요|중복|본사 품절\(일부 옵션\)")
INFO_RE = re.compile(r"품절")

HINT = {
    "간편 입력 옵션(엑셀 수정 불가, 업로드 제외)": "스마트스토어에서 옵션을 '직접 입력하기 + 조합형'으로 바꿔야 재고가 연동돼요",
    "건너뜀: 간편 입력 옵션 (재고 유지)": "스마트스토어에서 옵션을 '직접 입력하기 + 조합형'으로 바꿔야 재고가 연동돼요",
    "건너뜀: 단독형 옵션 (재고 유지)": "옵션을 조합형으로 바꿔야 재고가 연동돼요",
    "🚨 업로드 필요: 스토어엔 재고 있는데 본사 품절(상품 전체)": "이번 업로드 파일을 바로 스마트스토어에 올려야 주문이 안 들어와요",
    "🚨 업로드 필요: 스토어엔 재고 있는데 본사 품절(일부 옵션)": "업로드 파일을 올리면 해당 옵션이 품절로 바뀌어요",
    "상품명에서 상품코드를 못 찾음 (건너뜀)": "11번가 상품명 끝에 모델코드(예: OB974)를 넣어야 연동돼요",
}


def parse(path):
    text = open(path, encoding="utf-8").read()
    head = text.split("\n■", 1)[0]
    notes = [l.strip() for l in head.splitlines() if l.strip().startswith("⚠️")]
    sections = {}
    for block in re.split(r"\n■ ", "\n" + text)[1:]:
        lines = block.splitlines()
        title = re.sub(r"\s*\(\d+\)\s*$", "", lines[0]).strip()
        sections[title] = [l.strip() for l in lines[1:] if l.strip()]
    return notes, sections


def code_of(line):
    m = re.match(r"^(?:\[[^\]]*\]\s*)?(\S+)", line)
    return m.group(1).upper() if m else ""


def main():
    spec = os.environ.get("REPORTS") or DEFAULT_REPORTS
    out = []
    danger_total = 0
    for part in [p for p in spec.split(",") if "=" in p]:
        store, path = [x.strip() for x in part.split("=", 1)]
        required = path.startswith("!")
        path = path.lstrip("!")
        if not os.path.exists(path):
            if required:
                out.append(f"## ❌ {store}: 리포트 파일이 없습니다 ({path}) — 재고 연동 스크립트가 실패했어요\n")
                danger_total += 1
            continue
        notes, sections = parse(path)
        danger, check, info = [], [], []   # (제목, [줄])

        for n in notes:
            if "재고 유지" in n or "실패" in n:
                danger.append(("공급처(본사) 재고를 못 가져옴 — 이 브랜드는 재고가 안 바뀜", [n.lstrip("⚠️ ").strip()]))

        for title, items in sections.items():
            if title in IGNORE:
                ugg = [i for i in items if UGG_RE.search(i)]
                if ugg and title != "연동 제외 (스토어 재고 그대로 둠)":
                    danger.append((f"어그 상품인데 브랜드를 못 알아봐서 연동 안 됨 ({title})", ugg))
                continue
            if not items:
                continue
            if DANGER_RE.search(title):
                keep = [i for i in items if code_of(i) not in DISCONTINUED]
                if keep:
                    danger.append((title, keep))
            elif CHECK_RE.search(title):
                check.append((title, items))
            elif INFO_RE.search(title):
                nocode = [i for i in items if "상품코드 없음" in i]
                if nocode:
                    check.append((f"{title} — 상품코드가 없어서 품절됨 (판매자 상품코드를 넣으면 다시 연동)", nocode))
                info.append((title, items))

        n_danger = sum(len(v) for _, v in danger)
        danger_total += n_danger
        out.append(f"## {store} 재고 연동 점검 — " + (f"🚨 연동 안 된 상품 {n_danger}건" if n_danger else "✅ 문제 없음"))
        rows = [("🚨 위험", t, len(v)) for t, v in danger] + [("⚠️ 확인필요", t, len(v)) for t, v in check] + \
               [("ℹ️ 참고(자동 품절)", t, len(v)) for t, v in info]
        if rows:
            out.append("| 구분 | 항목 | 개수 |")
            out.append("|---|---|---|")
            out += [f"| {a} | {b} | {c} |" for a, b, c in rows]
        for level, group, limit in (("🚨", danger, 200), ("⚠️", check, 50)):
            for title, items in group:
                out.append(f"\n**{level} {title}** ({len(items)})" + (f" — {HINT[title]}" if title in HINT else ""))
                out += [f"- {i}" for i in items[:limit]]
                if len(items) > limit:
                    out.append(f"- … 외 {len(items) - limit}개 (리포트 파일 참고)")
        out.append("")

    verdict = (f"# 🚨 재고 연동 점검 실패 — 재고가 연동되지 않은 상품 {danger_total}건 (아래 모델명 확인)"
               if danger_total else "# ✅ 재고 연동 점검 통과 — 연동 안 된 상품 없음")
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
