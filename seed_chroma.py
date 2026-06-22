"""
SQL 파일 → 템플릿화 → Chroma 시딩

흐름:
  1. LLM이 쿼리 분석 → 변수 목록 + 템플릿 SQL 제시
  2. 사용자가 확인/수정 요청
  3. 수정 요청 시 LLM이 반영 후 재제시 (루프)
  4. 승인 시 저장

실행:
  python seed_chroma.py           # 인터랙티브 모드
  python seed_chroma.py --batch   # 배치 모드 (자동 승인)
"""

import sys
import time
from pathlib import Path

from langchain_ollama import ChatOllama
from langchain_core.messages import HumanMessage, SystemMessage
from chroma_manager import SQLRAGManager, LLM_MODEL

SQL_DIR    = Path("/notebooks/datajeonpart/sqls")
BATCH_SLEEP = 0.5

llm = ChatOllama(model=LLM_MODEL, temperature=0)
rag = SQLRAGManager()

SYSTEM_PROMPT = """당신은 Oracle SQL 전문가입니다.
주어진 SQL을 분석해서 템플릿화하는 역할을 합니다.

규칙:
1. 특정 값(날짜, 증번, 코드값, 금액 등 하드코딩된 값)은 바인드 변수로 치환
2. 테이블명, 컬럼명, JOIN 구조, 집계 로직은 그대로 유지
3. 변수명은 의미있게 작성 (예: :cntr_ym → 계약년월)
4. 출력 형식 반드시 준수

출력 형식:
질문: (이 쿼리로 무엇을 조회하는지 한 문장)
변수목록:
  - :변수명 → 설명 (예시값)
템플릿:
```sql
(템플릿 SQL)
```
"""


def analyze_and_template(sql: str, feedback: str = "") -> str:
    """LLM에게 템플릿 초안 또는 수정본 요청."""
    if feedback:
        user_content = (
            f"아래 SQL을 다시 수정해줘.\n"
            f"수정 요청: {feedback}\n\n"
            f"원본 SQL:\n{sql[:3000]}"
        )
    else:
        user_content = f"아래 SQL을 분석해서 템플릿화해줘.\n\nSQL:\n{sql[:3000]}"

    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=user_content),
    ]
    return llm.invoke(messages).content.strip()


def parse_response(raw: str) -> tuple[str, str, str]:
    """LLM 응답에서 질문, 변수목록, 템플릿 SQL 파싱."""
    question = ""
    variables = ""
    template_sql = ""

    lines = raw.splitlines()
    section = None
    sql_lines = []
    var_lines = []
    in_sql = False

    for line in lines:
        if line.startswith("질문:"):
            question = line[3:].strip()
        elif line.startswith("변수목록:"):
            section = "vars"
        elif line.startswith("템플릿:") or line.strip().startswith("```sql"):
            section = "sql"
            if "```sql" in line:
                in_sql = True
            continue
        elif line.strip() == "```" and in_sql:
            in_sql = False
            section = None
        elif section == "vars" and line.strip().startswith("-"):
            var_lines.append(line.strip())
        elif section == "sql" or in_sql:
            if not line.strip().startswith("```"):
                sql_lines.append(line)

    variables = "\n".join(var_lines)
    template_sql = "\n".join(sql_lines).strip()

    if not template_sql:
        template_sql = raw

    return question, variables, template_sql


def run_interactive(sql_files: list[Path]):
    total = len(sql_files)
    print(f"SQL 파일 {total}개 | 인터랙티브 모드")
    print("명령어: 엔터=승인 / r=수정요청 / s=스킵 / q=종료\n")
    saved = skipped = 0

    for i, path in enumerate(sql_files, 1):
        sql = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not sql:
            continue

        print(f"\n{'='*60}")
        print(f"[{i}/{total}] {path.name}")
        print(f"{'='*60}")
        print(sql[:500] + ("..." if len(sql) > 500 else ""))
        print()

        print("LLM 분석 중...")
        raw = analyze_and_template(sql)
        question, variables, template_sql = parse_response(raw)

        while True:
            print(f"\n[LLM 제안]")
            print(f"질문     : {question}")
            if variables:
                print(f"변수목록 :\n{variables}")
            print(f"템플릿   :\n{template_sql}")
            print()
            print("엔터=승인 / r=수정요청 / s=스킵 / q=종료 > ", end="", flush=True)

            user_input = input().strip()

            if user_input.lower() == "q":
                print("종료합니다.")
                print(f"\n완료 — 저장: {saved}개 / 스킵: {skipped}개")
                rag.stats()
                return

            elif user_input.lower() == "s":
                skipped += 1
                print("스킵")
                break

            elif user_input.lower() == "r":
                print("수정 요청 내용 입력 > ", end="", flush=True)
                feedback = input().strip()
                if not feedback:
                    continue
                print("LLM 수정 중...")
                raw = analyze_and_template(sql, feedback=feedback)
                question, variables, template_sql = parse_response(raw)

            elif user_input == "":
                if rag.add(
                    question=question,
                    sql=template_sql,
                    file=path.name,
                    highlight=variables,
                ):
                    saved += 1
                    print("저장 완료")
                else:
                    print("중복 스킵")
                break

            else:
                question = user_input
                if rag.add(
                    question=question,
                    sql=template_sql,
                    file=path.name,
                    highlight=variables,
                ):
                    saved += 1
                    print("저장 완료")
                else:
                    print("중복 스킵")
                break

    print(f"\n완료 — 저장: {saved}개 / 스킵: {skipped}개")
    rag.stats()


def run_batch(sql_files: list[Path]):
    total = len(sql_files)
    print(f"SQL 파일 {total}개 | 배치 모드 (LLM 자동 승인)\n")
    saved = skipped = errors = 0
    start = time.time()

    for i, path in enumerate(sql_files, 1):
        sql = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not sql:
            continue

        try:
            raw = analyze_and_template(sql)
            question, variables, template_sql = parse_response(raw)

            result = rag.add(
                question=question,
                sql=template_sql,
                file=path.name,
                highlight=variables,
            )
            if result:
                saved += 1
            else:
                skipped += 1

            if i % 50 == 0:
                elapsed = time.time() - start
                rate = i / elapsed
                eta = (total - i) / rate / 60
                print(
                    f"  [{i}/{total}] 저장:{saved} 중복:{skipped} "
                    f"오류:{errors} | 남은시간 약 {eta:.0f}분"
                )

            time.sleep(BATCH_SLEEP)

        except Exception as e:
            errors += 1
            print(f"  [오류] {path.name}: {e}")

    print(f"\n완료 — 저장: {saved}개 / 중복: {skipped}개 / 오류: {errors}개")
    rag.stats()


def main():
    batch_mode = "--batch" in sys.argv

    sql_files = sorted(SQL_DIR.glob("**/*.sql"))
    if not sql_files:
        print(f"[ERROR] SQL 파일 없음: {SQL_DIR}")
        return

    if batch_mode:
        run_batch(sql_files)
    else:
        run_interactive(sql_files)


if __name__ == "__main__":
    main()
