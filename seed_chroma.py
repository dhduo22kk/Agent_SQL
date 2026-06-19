"""
SQL 파일 → Chroma 시딩
- 인터랙티브 모드: Qwen이 질문 추측 → 사용자 확인/수정
- 배치 모드 (--batch): 사용자 확인 없이 Qwen 추측 그대로 저장 (3000개용)
"""

import sys
import time
from pathlib import Path

from langchain_ollama import ChatOllama
from langchain_core.messages import HumanMessage
from chroma_manager import SQLRAGManager, LLM_MODEL

SQL_DIR = Path("/notebooks/datajeonpart/sqls")
BATCH_SLEEP = 0.5  # 배치 모드에서 Ollama 과부하 방지 딜레이(초)

llm = ChatOllama(model=LLM_MODEL, temperature=0)
rag = SQLRAGManager()


def guess_question(sql: str) -> str:
    prompt = (
        "아래 SQL 쿼리를 보고, 이 쿼리를 요청할 때 사용자가 했을 법한 "
        "자연어 질문을 한 문장으로 만들어줘. 질문만 출력해.\n\nSQL:\n" + sql
    )
    return llm.invoke([HumanMessage(content=prompt)]).content.strip()


def run_interactive(sql_files: list[Path]):
    total = len(sql_files)
    print(f"SQL 파일 {total}개 | 인터랙티브 모드 (s=스킵 / q=종료)\n")
    saved = skipped = 0

    for i, path in enumerate(sql_files, 1):
        sql = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not sql:
            continue

        print(f"[{i}/{total}] {path.name}")
        print("─" * 60)
        print(sql[:500] + ("..." if len(sql) > 500 else ""))
        print("─" * 60)

        print("Qwen 질문 추측 중...")
        question = guess_question(sql)
        print(f"추측 질문: {question}")
        print("확인(엔터) / 직접입력 / s=스킵 / q=종료 > ", end="", flush=True)

        user_input = input().strip()
        if user_input.lower() == "q":
            print("종료합니다.")
            break
        elif user_input.lower() == "s":
            skipped += 1
            print("스킵\n")
            continue
        elif user_input:
            question = user_input

        if rag.add(question=question, sql=sql, file=path.name):
            saved += 1
            print("저장 완료\n")

    return saved, skipped


def run_batch(sql_files: list[Path]):
    total = len(sql_files)
    print(f"SQL 파일 {total}개 | 배치 모드 (Qwen 자동 저장)\n")
    saved = skipped = errors = 0
    start = time.time()

    for i, path in enumerate(sql_files, 1):
        sql = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not sql:
            continue

        try:
            question = guess_question(sql)
            result = rag.add(question=question, sql=sql, file=path.name)
            if result:
                saved += 1
            else:
                skipped += 1  # 중복

            # 진행률 출력 (50개마다)
            if i % 50 == 0:
                elapsed = time.time() - start
                rate = i / elapsed
                eta = (total - i) / rate / 60
                print(f"  [{i}/{total}] 저장:{saved} 중복스킵:{skipped} 오류:{errors} | 남은시간 약 {eta:.0f}분")

            time.sleep(BATCH_SLEEP)

        except Exception as e:
            errors += 1
            print(f"  [오류] {path.name}: {e}")

    return saved, skipped, errors


def main():
    batch_mode = "--batch" in sys.argv

    sql_files = sorted(SQL_DIR.glob("**/*.sql"))
    if not sql_files:
        print(f"[ERROR] SQL 파일 없음: {SQL_DIR}")
        return

    if batch_mode:
        saved, skipped, errors = run_batch(sql_files)
        print(f"\n완료 — 저장: {saved}개 / 중복스킵: {skipped}개 / 오류: {errors}개")
    else:
        saved, skipped = run_interactive(sql_files)
        print(f"\n완료 — 저장: {saved}개 / 스킵: {skipped}개")

    rag.stats()


if __name__ == "__main__":
    main()
