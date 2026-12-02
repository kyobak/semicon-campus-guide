# SemiCon Campus Guide

반도체 계열 학생(신소재·반도체공학, 반도체·디스플레이공학, 반도체 다중전공 희망자)을 위한
**학사 정보 종합 + 대외활동·교육 안내 RAG 챗봇** 프로젝트입니다.
한양대 ERICA 클라우드아키텍처 수업의 주차별 실습 과제로 진행합니다.

## 3주차 범위: RAG 챗봇 MVP

질문 → **검색**(S3 지식 베이스 12건에서 BM25로 관련 문서 상위 3건) → **생성**(Amazon Bedrock이 검색된 문서만 근거로 답변) → **출처 표시**

| 구분 | 구성 |
|---|---|
| 실행 환경 | AWS Lambda (Python 3.12, 256MB, 30초, 서울 리전 ap-northeast-2) + Lambda Function URL |
| 저장소 | Amazon S3 `semicon-campus-guide-<계정ID>` (퍼블릭 차단, SSE-S3 암호화) — 챗봇 지식 베이스 JSON |
| 검색 | BM25 (단어 + 한글 2-gram 토큰, 외부 패키지 없음) |
| 생성 | Amazon Bedrock Converse API, 기본 모델 `apac.amazon.nova-lite-v1:0` (환경 변수 `MODEL_ID`) |
| 접근 권한 | IAM 역할 `SemiconGuide-LambdaRole` — CloudWatch Logs + 버킷 `data/*` 읽기 + 지정 모델 `bedrock:InvokeModel`만 허용 |
| 장애 대응 | Bedrock 호출 실패 시 검색 결과 요약으로 응답(`mode: fallback`), 오류는 CloudWatch Logs에 JSON으로 기록 |

## 구조

```
src/app.py           Lambda 핸들러 (검색·생성·웹 화면)
tests/local_test.py  가짜 S3·Bedrock으로 로컬 동작 확인
data/academics.json  학사 정보 지식 베이스
data/activities.json 대외활동·교육 지식 베이스
scripts/deploy.sh    AWS 배포 (S3 → IAM → Lambda → Function URL → 동작 확인)
scripts/cleanup.sh   리소스 정리
docs/DEBUGGING.md    디버깅 이력
```

## API

| 경로 | 설명 |
|---|---|
| `GET /` | 챗봇 웹 화면 (질문 입력, 답변, 출처) |
| `POST /chat` | `{"question": "..."}` → `answer`, `sources`, `mode`, `latency_ms` |
| `GET /chat?q=질문` | 같은 기능 (브라우저·curl 확인용) |
| `GET /search?q=키워드` | 검색 단계만 실행 (BM25 점수 포함) |
| `GET /health` · `/academics` · `/activities` | 상태 확인 · 지식 베이스 조회 |

## 배포 방법 (AWS CloudShell)

```bash
git clone https://github.com/kyobak/semicon-campus-guide.git
cd semicon-campus-guide
./scripts/deploy.sh      # 마지막 줄에 Function URL 출력
./scripts/cleanup.sh     # 실습 후 정리
python3 tests/local_test.py   # (로컬) 가짜 S3·Bedrock으로 확인
```

## 다음 단계 (4주차~)

- 학교 학사 공지·대외활동 공고 수집 파이프라인 (EventBridge 스케줄 + Lambda)
- Amazon Bedrock 임베딩 + 벡터 검색으로 BM25 검색 보강 (동의어·문장 의미 검색)
- API Gateway 요청 제한(스로틀링) 적용

> 데이터는 2026년 공고 기준 예시이며, 실제 일정은 학교·주최 측 공식 공지를 확인하세요.
