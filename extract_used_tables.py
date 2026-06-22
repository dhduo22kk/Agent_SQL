import re
import sqlite3
from pathlib import Path

SQL_DIR = Path("/notebooks/datajeonpart/sqls")
DB_PATH = Path("/notebooks/datajeonpart/meta.db")


def extract_tables_from_sql(sql_text: str) -> set[str]:
    sql = re.sub(r"--[^\n]*", " ", sql_text)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    pattern = r"(?:FROM|JOIN)\s+([\w$#]+(?:\.[\w$#]+)?)"
    matches = re.findall(pattern, sql, flags=re.IGNORECASE)
    # schema.table 형태면 테이블명만 추출
    return {m.split(".")[-1].upper() for m in matches}


def main():
    if not SQL_DIR.exists():
        print(f"[ERROR] SQL 디렉토리 없음: {SQL_DIR}")
        return

    sql_files = list(SQL_DIR.glob("**/*.sql"))
    print(f"[1/3] SQL 파일 {len(sql_files)}개 파싱 중...")

    used_tables: set[str] = set()
    for f in sql_files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
            used_tables |= extract_tables_from_sql(text)
        except Exception as e:
            print(f"  [WARN] {f.name}: {e}")

    print(f"      → 추출된 테이블명: {len(used_tables):,}개")

    conn = sqlite3.connect(DB_PATH)

    meta_tables = {
        row[0].upper()
        for row in conn.execute("SELECT DISTINCT table_nm FROM meta_columns")
    }
    print(f"[2/3] meta.db 테이블 수: {len(meta_tables):,}개")

    matched = used_tables & meta_tables
    print(f"      → 교집합(실무 사용 테이블): {len(matched):,}개")

    conn.execute("DROP TABLE IF EXISTS used_tables")
    conn.execute("CREATE TABLE used_tables (table_nm TEXT PRIMARY KEY)")
    conn.executemany(
        "INSERT INTO used_tables VALUES (?)", [(t,) for t in sorted(matched)]
    )
    conn.execute("""
        CREATE VIEW IF NOT EXISTS meta_used AS
        SELECT m.*
        FROM meta_columns m
        JOIN used_tables u ON UPPER(m.table_nm) = u.table_nm
    """)
    conn.commit()
    conn.close()

    print(f"[3/3] meta.db에 used_tables 테이블 + meta_used 뷰 생성 완료")
    print(f"\n완료! 에이전트에서 meta_used 뷰로 조회하세요.")


if __name__ == "__main__":
    main()
