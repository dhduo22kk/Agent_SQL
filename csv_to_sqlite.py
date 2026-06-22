import sqlite3
import pandas as pd
import sys
from pathlib import Path

CSV_PATH = Path("/notebooks/datajeonpart/meta_columns.csv")
DB_PATH = Path("/notebooks/datajeonpart/meta.db")


def main():
    if not CSV_PATH.exists():
        print(f"[ERROR] {CSV_PATH} 파일이 없습니다.")
        sys.exit(1)

    print(f"[1/4] CSV 로딩: {CSV_PATH}")
    df = pd.read_csv(CSV_PATH, sep="|", dtype=str, on_bad_lines="warn").fillna("")
    print(f"      → {len(df):,}행, 컬럼: {list(df.columns)}")

    required = {"table_nm", "table_cmnt", "col_nm", "col_cmnt"}
    missing = required - set(df.columns)
    if missing:
        print(f"[ERROR] 필수 컬럼 누락: {missing}")
        sys.exit(1)

    print(f"[2/4] SQLite 생성: {DB_PATH}")
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS meta_columns (
            table_nm   TEXT,
            table_cmnt TEXT,
            col_nm     TEXT,
            col_cmnt   TEXT
        )
    """)
    conn.execute("DELETE FROM meta_columns")

    print("[3/4] 데이터 삽입 중...")
    df[["table_nm", "table_cmnt", "col_nm", "col_cmnt"]].to_sql(
        "meta_columns", conn, if_exists="replace", index=False
    )

    print("[4/4] 인덱스 생성")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_table ON meta_columns(table_nm)")
    conn.commit()

    count = conn.execute("SELECT COUNT(*) FROM meta_columns").fetchone()[0]
    tables = conn.execute("SELECT COUNT(DISTINCT table_nm) FROM meta_columns").fetchone()[0]
    conn.close()

    print(f"\n완료: {DB_PATH}")
    print(f"  - 총 컬럼 수  : {count:,}건")
    print(f"  - 고유 테이블 : {tables:,}개")


if __name__ == "__main__":
    main()
