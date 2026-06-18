# 폐쇄망 SQL 에이전트 프로젝트

## 프로젝트 개요
완전 폐쇄망(에어갭) 환경에서 Oracle DB에 자연어로 질의하는 SQL 에이전트 구축.
외부 API 통신 불가, 로컬 LLM 기반으로 모든 것을 자체 구성.

---

## 1. 인프라 환경

| 항목 | 내용 |
|---|---|
| VRAM | 40GB |
| Python | 3.10 |
| OS | Linux (Ubuntu) |
| 개발환경 | 내부 플랫폼 포털 → VS Code 또는 Jupyter 선택 접속 |
| 작업 경로 | `/notebooks/datajeonpart/files/` |
| 모델 경로 | `/notebooks/datajeonpart/qwen/` |
| 네트워크 | 완전 폐쇄망 (외부 API 통신 불가, 반입 프로그램만 가능) |

### 반입 프로그램 제약
- 파일 형식: `.tar.gz` 만 허용
- 단일 파일 최대 크기: 1.9GB
- 일일 최대 반입량: 20GB
- 반출: 부서장 결재 필요 (사실상 불가)

---

## 2. LLM 환경

- **모델**: Qwen3.6-27B Q4_K_M (VRAM 약 17GB)
- **GGUF 경로**: `/notebooks/datajeonpart/qwen/Qwen3.6-27B-Q4_K_M.gguf`
- **Ollama 버전**: 0.30.10
- **모델 등록명**: `qwen3.6-27b`

### Modelfile
```
FROM /notebooks/datajeonpart/qwen/Qwen3.6-27B-Q4_K_M.gguf
PARAMETER temperature 0.7
PARAMETER repeat_penalty 1.1
PARAMETER num_ctx 32768
SYSTEM "한국어로 답변해줘"
```

---

## 3. 패키지 환경

전체 패키지 목록: `dhduo22kk/server-env/server_env_v2.txt` 기준

### 주요 패키지
```
langchain-core
langchain
langchain-ollama
langchain-chroma
langgraph
langgraph-checkpoint-sqlite
ollama
chromadb
cx-Oracle==8.3.0
pandas==2.2.3
numpy==1.26.4
sqlalchemy==1.4.54
torch==2.6.0+cu124
transformers==4.51.3
```

### 패키지 반입 프로세스
번들링 코드: `dhduo22kk/server-env/colab_bundle.py` 참조
```
외부 Colab에서 번들링 → tar.gz 분할 → 반입 프로그램 → 내부 설치
설치 성공 후 server_env_v2.txt 수동 업데이트
```

---

## 4. Oracle DB

| 항목 | 내용 |
|---|---|
| 접근 패키지 | cx_Oracle (기설치) |
| 인증 | 인증키 보유 |
| 권한 | ALL_TAB_COLUMNS 조회 가능 |
| 실무 SQL | 다수 보유 (.sql 파일) |

```python
import cx_Oracle
conn = cx_Oracle.connect("user/password@host/sid")
cur = conn.cursor()
cur.execute("SELECT * FROM ALL_TAB_COLUMNS WHERE ROWNUM = 1")
```

---

## 5. 메타 데이터 (컬럼 설명)

### 메타 사이트
- URL: `https://meta.hwgeneralins.com`
- 인증: Cookie 기반 (브라우저 로그인 세션)
- 크롤링: 브라우저 Console JavaScript로 수행

### 크롤링 API
```
POST https://meta.hwgeneralins.com/jsonData.action

# 테이블 목록
bizArea=hanwha.catalog / sqlId=getTableList

# 컬럼 목록
bizArea=hanwha.catalog / sqlId=getTableColumnList / OBJ_ID={테이블 OBJ_ID}
```

### 크롤링 결과
- 전체 테이블: 33,452개
- CD 포함 테이블 제외 후: 약 20,000개
- 총 컬럼 수: 약 35만건
- 저장 파일: `meta_columns.csv`
- 컬럼 구조: `table_nm, table_cmnt, col_nm, col_cmnt`

### 메타 DB 전략
35만건을 벡터DB에 넣지 않고 **SQLite로 변환 후 조회** 방식 채택
```python
import sqlite3
conn = sqlite3.connect("meta.db")
conn.execute("""
    CREATE TABLE IF NOT EXISTS meta_columns (
        table_nm TEXT,
        table_cmnt TEXT,
        col_nm TEXT,
        col_cmnt TEXT
    )
""")
conn.execute("CREATE INDEX IF NOT EXISTS idx_table ON meta_columns(table_nm)")
```

---

## 6. 에이전트 아키텍처

```
사용자 자연어 질문
    ↓
[1단계] LLM이 관련 테이블명 추출
    ↓
[2단계] SQLite(meta.db)에서 해당 테이블 컬럼/설명 조회
    ↓
[3단계] Chroma에서 유사 과거 질문/쿼리 쌍 검색
    ↓
[4단계] LLM (Qwen3.6-27B) SQL 생성
        모르면 사용자에게 쿼리 요청 (Drill-me 패턴)
    ↓
[5단계] cx_Oracle로 쿼리 실행 → 결과 반환
    ↓
[6단계] 질문/쿼리 쌍 Chroma에 저장 → 축적
```

### Drill-me 패턴
```
LLM이 확신 없을 때
    ↓
"혹시 관련 쿼리 있으신가요?" 질문
    ↓
사용자가 쿼리 제공
    ↓
LLM이 참고해서 응용 생성
    ↓
질문/쿼리 쌍 저장 → 다음엔 RAG로 자동 검색
```

### RAG 구성
- **Chroma 벡터DB**: 과거 질문/쿼리 쌍 저장 (쓸수록 축적)
- **SQLite**: 메타 컬럼 설명 조회
- **실무 SQL 필터링**: 자주 쓰이는 테이블만 추려서 우선 인덱싱

---

## 7. 컨텍스트 관리 전략

```
대화 10턴 초과 시 → 오래된 대화 요약
요약본만 컨텍스트 상단 유지
질문/쿼리 쌍은 Chroma에 영구 저장
새 세션 시작
```
- `num_ctx=32768` 고정 (Qwen3.6 최대 256K지만 실용적으로 32K 유지)
- 같은 Ollama 모델을 여러 에이전트가 공유 가능 (순차 처리)

---

## 8. 다음 할 일

```
[ ] 1. 메타 크롤링 완료 → meta_columns.csv 내부 반입
[ ] 2. meta_columns.csv → SQLite(meta.db) 변환
[ ] 3. 실무 SQL에서 테이블명 추출 → 교집합 필터링
[ ] 4. Oracle DB 연결 테스트
[ ] 5. Chroma 벡터DB 구성 (과거 질문/쿼리 쌍용)
[ ] 6. LangGraph 에이전트 구현
[ ] 7. Drill-me 패턴 구현
[ ] 8. 컨텍스트 요약/리프레시 구현
[ ] 9. UI 구성 (Gradio)
```
