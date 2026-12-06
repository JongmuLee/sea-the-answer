# 해답 — SEA THE ANSWER

현재 버전 **1.4.0** · 마지막 업데이트 **2026-11-11** (자료 현황·질문 경로·Qwen 생성 실패 처리 보완)

선내 문서 근거와 운항 기록을 함께 보여 주는 선박 업무 지원 앱입니다. 화면은 Next.js, `/api/*`는 Python FastAPI, 저장소는 PostgreSQL이며, 저장소 최상위에서 `docker compose` 하나로 셋을 함께 실행합니다.

통합 질문에서 선택 양식 없이 선박·기간을 문장으로 지정하고, 필요한 순간에만 후보를 눌러 조회를 이어갈 수 있습니다. “AIS 데이터 있어?”는 실제 연결된 수집본의 건수·출처·시점을 확인합니다. [질문 방법과 제한](docs/user-guide.md#자연어-조회비교와-후속-질문)을 참고하세요.

“MRV 관련 데이터 있어?”·“AIS 관련 정보를 알려줘”도 실제 등록 현황으로 확인합니다. 기존 경로가 해석하지 못한 AI 모드 질문에는 제한된 작업 분류를 사용하며 모호하면 되묻습니다. 모델 답변은 완성된 JSON 표시·인용 줄바꿈을 처리한 뒤 검증하고, 실패 시 연결·시간·형식·인용 사유를 구분합니다. [이번 보완 범위와 실제 모델 시험의 한계](docs/plans/2026-11-11-question-routing-coverage.md), [모델 설정](docs/specs/llm-provider.md#qwen-호환성과-실패-원인-2026-11-11)을 확인하세요.

| 화면 | 기능 |
|---|---|
| 통합 질문 | 문서 근거·운항 수치·추이, 자연어 선박/기간·되묻기·MRV 참고/운항 비교·후속 질문, 근거 페이지·원문 PDF 열기, 입력 기준 비교, 보고서에 담기 |
| 업무 스킬 | MRV 참고 분석·선택 문서 답변·운항 요약·보고서 초안·점검표·내 응답 평가. 기본 동작은 LLM 불필요 |
| 문서 | 텍스트 PDF 등록·추출 검토, 메타데이터·열람 범위, 개정 버전 관리 |
| 운항 정보 | 선박·일별 기록 관리, 일별/MRV/Noon/DWT·AIS 참조 CSV·ZIP·JSON 판별 등록, 지표 차트·선박 비교, 배출량·항해 시간 계산 |
| 보고서 | 보고서 5종·자유 작성, 예시·빈 양식 조회, 초안 이어 작성·PDF 다운로드, 검토 요청 → 관리자 승인 |
| 관리 | 계정·역할, 승인, 질의·변경·오류 로그, 백업·복구 |

업무 기능은 개인 계정으로 로그인한 뒤 사용합니다. 일반 선원은 문서·운항 조회와 자기 보고서 업무를, 관리자는 계정 발급과 원본 자료 변경·승인·백업을 수행합니다. 공용 기본 비밀번호는 없으며 최초 관리자 설정과 기존 버전 전환은 [계정 운영 안내](docs/user-guide.md#2-역할과-승인)를 따릅니다.

**현재 구현 범위**: 문서 검색은 열람 가능한 PostgreSQL 청크의 BM25·로컬 E5 벡터 결과를 RRF로 결합하며, 한 검색 엔진만 준비되면 해당 방식으로 검색하고 둘 다 불가하면 검색 불가를 알립니다. 키워드 검색은 OpenSearch/Nori 역인덱스를 사용합니다. Docker 이미지에 고정 E5 모델이 포함되며, 저장 후 worker가 자동 색인하고 기존 문서는 명시적 초기 색인이 필요합니다. 모델 미설정 시 답변은 원문 발췌이며, 설정된 경우 통합 질문의 기본 방식은 AI 답변입니다. 입력창의 **답변 방식**에서 원문 발췌를 직접 고를 수 있습니다. 선택적 LLM은 OpenAI 호환 Chat Completions로 연결하며 주소·모델·키 설정으로 OpenAI·동국 AI Chat·로컬 Ollama를 전환할 수 있습니다. 동국 AI Chat 실제 호출은 2026-10-14에 검증했고 로컬 Ollama 실제 검증 결과와 품질 한계는 [변경 이력](docs/changelog.md)에 기록합니다. 공식 CII 계산, 규정 적용 자동 판정, DOCX·PPT 등록은 아직 연결 전입니다. 범위와 연결 계획은 [`docs/plans/2026-10-08-team-module-integration.md`](docs/plans/2026-10-08-team-module-integration.md)를 보세요.

## 프로젝트 구조

`frontend/`와 `backend/`는 각자 패키지 매니저를 가진 독립 프로젝트입니다. 최상위에는 패키지 매니저가 없고, 실행·테스트를 묶는 compose 파일만 있습니다([ADR 0009](docs/adr/0009-split-packages-and-compose.md)).

```text
sea-the-answer/
├─ compose.yaml          db + migrate + backend + frontend + rag-worker + chroma + lexical-worker + opensearch, profile "e2e"
├─ compose.dev.yaml      개발 오버레이: 소스 마운트, 핫 리로드, DB·API 포트를 127.0.0.1에 공개
├─ compose.navigation.yaml 선택 기능: 설치된 항구 참조 디렉터리의 읽기 전용 연결
├─ .env.example          설정 예시 → .env 로 복사
├─ frontend/             Next.js 16 + React 19 — 사용자가 접속하는 유일한 진입점   [npm]
│  ├─ package.json, package-lock.json, Dockerfile, next.config.mjs
│  ├─ src/app/           페이지 라우트: /chat, /documents, /operations, /reports, /admin
│  ├─ src/views/ src/workspace/ src/lib/ src/styles/
│  ├─ src/proxy.js       /api/* 를 backend로 전달 (HAEDAP_API_ORIGIN)
│  ├─ public/            글꼴, PDF.js, Leaflet 등 오프라인 정적 리소스
│  └─ tests/             단위 테스트 (npm test)
├─ backend/              FastAPI + PostgreSQL                                       [uv]
│  ├─ pyproject.toml, uv.lock, .python-version, Dockerfile
│  ├─ api/               FastAPI 앱 — main.py(진입점), web/(보안·동시성), routes/(도메인별 경로), store/(DB·업무 로직)
│  ├─ tools/ (선택) 해사 데이터 조회·계산 Tool (서비스 런타임)
│  ├─ knowledge/         seed.json(기본 문서), documents/(기본 문서 원본 PDF), sample-data.json(가상 운항 예시)
│  └─ tests/             pytest
├─ migrations/           DB 스키마 마이그레이션 (SQL, up/down)                        [dbmate]
├─ scripts/ 오프라인 자료 준비·적재·선박 매핑, 읽기 전용 BM25 진단 (backend uv 환경)
├─ e2e/                  Playwright 브라우저 테스트 (화면 → API → DB)                [npm]
├─ docs/                 설계·명세·계획·ADR 등 모든 프로젝트 문서
└─ AGENTS.md             사람·에이전트 공통 작업 지침
```

구조와 요청 흐름은 [`docs/architecture.md`](docs/architecture.md)에 있습니다.

해사 질문 평가셋으로 현재 검색을 측정하는 방법과 범위는 [검색 평가 안내](docs/retrieval-evaluation.md)를 참고하세요. 운영 DB·LLM 연결 없이 기본 문서 스냅샷으로 실행합니다.
문서 토큰화·역인덱스는 OpenSearch에 저장해 재사용합니다. 권한·선택 문서 확인은 매 요청 수행합니다. 상세 규칙은 [검색 계약](docs/specs/api.md#문서-검색-bm25)을 따릅니다.

항구·선석 참조 비교는 선택 기능입니다. [자료 준비·오프라인 묶음 설치](docs/specs/port-references.md)를 마친 뒤 `.env`의 `MARITIME_PORT_REFERENCES_DIR`에 설치 디렉터리를 지정하고 `docker compose -f compose.yaml -f compose.navigation.yaml up --build -d`로 읽기 전용 연결합니다. 런타임 다운로드나 LLM은 필요하지 않습니다. 기존 선박 명시 매핑과 앱 로그인을 사용하며, 결과는 입항 허가가 아닌 공개 수치의 부분 비교입니다.

준비 후 **통합 질문**에서 “우리 배가 입항 가능한 항구가 어디야?”라고 질문하면 기존 선택 선박으로 제공 항구 전체를 비교합니다. IMO를 명시할 수도 있으며, 답변에서 항구별 건수·선석 수치·출처·부족 항목을 확인합니다. 운항 화면의 상세 비교 패널도 사용할 수 있습니다. [사용 방법과 한계](docs/user-guide.md#항구선석-참조-비교-선택-설정)를 확인하세요.

선택 snapshot 1.2는 핀란드·노르웨이 공개 AIS와 스웨덴·핀란드·덴마크의 검토된 선석 자료를 연결합니다. 원문 조건의 일부 예선/선저 여유 규칙과 입항 전 추가 확인 항목을 표시하며, 운항 화면에서 별도 가정 조건 비교도 가능합니다. 위치 보고 시각·단위 미확인 치수를 현재 실측 흘수로 바꾸지 않으며 실제 입항 승인은 산정하지 않습니다. [다국가 자료 준비와 범위](docs/specs/port-references.md#다국가-수신자료입항-검토-조건-확장-2026-11-05).

선택 snapshot 1.3은 과거 등록 제원과 Gothenburg 지역 풍속·수위를 별도 참고 카드로 제공합니다. 등록 후보의 일치 여부·관측 시각·품질·수위 기준면을 표시하며 현재 AIS 값·입항 판정·가정 조건을 자동으로 바꾸지 않습니다. [등록 제원·관측 준비와 범위](docs/specs/port-references.md#등록-제원지역-관측-참조-확장-2026-11-05-확정).

참조 snapshot 1.4는 Gothenburg/Helsinki의 검토한 공식 지침을 항구 상세에 추가합니다. 접근 수로·선종·입출항·지정 선석 범위와 개정일/수집일을 구분합니다. 관리자 수집 → 본문 변경 보고 → 정확한 검토 해시 지정 → 새 묶음 반입으로 갱신하며 기존 수치·가정 조건·입항 상태에 자동 적용하지 않습니다. [공식 지침 수집·갱신 계약](docs/specs/port-references.md#공식-항만-지침변경-검토-확장-2026-11-06-확정).

## 실행하기 (Docker)

준비물: **Docker Desktop**(Windows·macOS) 또는 **Docker Engine + Compose 플러그인**(Ubuntu). 첫 빌드에는 인터넷이 필요합니다. 모든 명령은 **저장소 최상위**에서 실행합니다.

1. 설정 파일을 만듭니다. `HAEDAP_BOOTSTRAP_USERNAME`에 개인 관리자 아이디, `HAEDAP_BOOTSTRAP_NAME`에 표시 이름, `HAEDAP_BOOTSTRAP_PASSWORD`에 본인이 정한 12~128자 초기 비밀번호를 입력하세요. 공유 서버라면 `POSTGRES_PASSWORD`도 **처음 시작하기 전에** 바꾸세요. 초기 관리자 설정은 빈 사용자 테이블에서만 적용됩니다.

   ```bash
   cp .env.example .env            # Windows PowerShell: Copy-Item .env.example .env
   ```

2. 실행합니다. 처음에는 이미지 빌드로 몇 분 걸립니다. `migrate` 서비스가 DB 마이그레이션을 적용한 뒤 backend가 시작하고, DB가 비어 있으면 기본 문서와 명시적으로 설정한 관리자 계정이 만들어집니다.

   ```bash
   docker compose up --build -d
   ```

3. 브라우저에서 <http://localhost:5173>을 열어 설정한 개인 계정으로 로그인하고 비밀번호를 변경합니다. 관리 화면에서 선원 계정을 발급하세요. 최초 설정 후 `.env`의 `HAEDAP_BOOTSTRAP_PASSWORD`를 비우고 backend를 재생성합니다. 이미 저장된 비밀번호는 바뀌지 않습니다.

기본 Compose의 `docling-worker`는 파일당 최대 100MB·1,000쪽의 PDF를 CPU에서 비동기로 추출합니다. NVIDIA GPU가 있는 서버에서는 `compose.docling-gpu.yaml`을 함께 지정해 작업자만 CUDA로 바꿀 수 있습니다. 첫 빌드에서 Docling 레이아웃·표·수식과 한영 OCR 모델을 준비합니다. 등록·재등록은 검색 청크를 자동으로 저장하고 OpenSearch와 Chroma 색인이 끝나면 검색에 반영합니다. [PDF 작업자의 CPU·GPU 전환](docs/user-guide.md#pdf-작업자의-cpugpu-전환)

| 하려는 일 | 명령 |
|---|---|
| 상태 확인 (세 서비스가 `healthy`인지) | `docker compose ps` |
| 로그 보기 | `docker compose logs -f backend` (또는 `frontend`, `db`) |
| 중지 (데이터 유지) | `docker compose down` |
| 코드 변경 후 다시 띄우기 | `docker compose up --build -d` |
| **모든 데이터 삭제** 후 처음부터 | `docker compose down -v` |
| 마이그레이션 상태 보기 | `docker compose run --rm migrate status` |

데이터는 Docker 볼륨(`haedap_db-data`, 백업 파일은 `haedap_backups`)에 남습니다. 다른 PC·서버에서 접속하게 하려면 `.env`의 `HAEDAP_BIND`·`HAEDAP_ALLOWED_HOSTS`를 설정합니다([사용 안내 7절](docs/user-guide.md#7-같은-네트워크의-팀원이-접속하기--서버에-올리기)). 새 버전으로 바꾸는 방법은 [사용 안내 8절](docs/user-guide.md#8-새-버전으로-바꾸기)에 있습니다.

## 개발하기

### Docker로 (권장)

```bash
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

`frontend/`와 `backend/` 소스가 컨테이너에 마운트되어 저장하면 바로 반영됩니다(`next dev`, `uvicorn --reload`). 화면은 <http://localhost:5173>, API 문서는 <http://127.0.0.1:8000/docs>, DB는 `127.0.0.1:5432`(사용자·비밀번호는 `.env`)로 열립니다. 의존성 파일(`package-lock.json`, `uv.lock`)을 바꾸면 `--build`로 이미지를 다시 만듭니다.

### Docker 없이

PostgreSQL을 직접 준비하거나 DB만 compose로 띄웁니다(`docker compose -f compose.yaml -f compose.dev.yaml up -d db`). 최상위 `.env`에 `DATABASE_URL=postgresql://haedap:<POSTGRES_PASSWORD>@127.0.0.1:5432/haedap?sslmode=disable`을 넣습니다. 이 값 하나를 dbmate와 backend가 함께 씁니다.

```bash
# 마이그레이션 적용 (최상위에서, Node.js 필요 — dbmate가 .env의 DATABASE_URL을 읽음)
npx --yes dbmate@2.36.0 -d migrations --no-dump-schema up

# 터미널 1 — backend (Python 3.13, uv 필요: https://docs.astral.sh/uv/)
cd backend
uv sync
uv run --env-file ../.env uvicorn api.main:app --reload

# 터미널 2 — frontend (Node.js 24 + npm)
cd frontend
npm ci
npm run dev
```

새 의존성은 해당 폴더에서만 추가합니다: `cd backend && uv add <패키지>`, `cd frontend && npm install <패키지>`.

### DB 스키마 바꾸기

스키마는 최상위 `migrations/`의 SQL 파일로 관리하고 [dbmate](https://github.com/amacneil/dbmate)로 적용합니다([ADR 0010](docs/adr/0010-dbmate-migrations.md)).

```bash
docker compose run --rm migrate new add_ship_flag    # migrations/<시각>_add_ship_flag.sql 생성
# 파일의 -- migrate:up / -- migrate:down 아래에 SQL 작성
docker compose run --rm migrate up                   # 적용 (docker compose up 때도 자동 적용)
docker compose run --rm migrate rollback             # 마지막 파일 되돌리기
```

이미 커밋된 마이그레이션 파일은 고치지 말고 항상 새 파일을 추가합니다. Docker 없이 하려면 `docker compose run --rm migrate` 대신 `npx --yes dbmate@2.36.0 -d migrations --no-dump-schema`를 씁니다. Linux에서 컨테이너로 만든 파일은 root 소유일 수 있으니 필요하면 `sudo chown`으로 바꾸세요.

## 테스트

BM25는 내부 OpenSearch 3.9.0/Nori를 사용합니다. 플러그인은 전용 이미지 빌드에 포함되고 PostgreSQL·Chroma 이미지와 원본 데이터는 유지합니다. 기존 문서는 아래 초기 색인이 필요하며 검색 중 전체 문서를 분석하지 않습니다. 분석·동기화·장애 정책은 [계약](docs/specs/rag-lexical.md)을 따릅니다.

목차 항목 묶음과 연속 제목 청킹 개선은 새 문서·새 내용의 개정에 적용됩니다. **기존 DB 청크는 자동으로 바뀌지 않으며, 같은 입력을 다시 저장해도 `unchanged`이면 재청킹하지 않습니다.** 정보만 수정하면 기존 청크를 유지하고, 본문·버전 개정에는 PDF 재추출 또는 원문 전체 입력이 필요합니다. 기존 조회 청크를 원본 페이지 추출본으로 재사용하지 않습니다. 벡터 재색인은 저장된 청크를 사용하며 재청킹과는 별개입니다.

| 범위 | 위치 | 명령 |
|---|---|---|
| backend 단위·API | `backend/` | `uv run pytest` |
| frontend 단위 | `frontend/` | `npm test` |
| e2e (화면 → API → DB 전체 흐름) | 최상위 | 아래 두 줄 |

```bash
docker compose --profile e2e up --build --force-recreate --exit-code-from e2e e2e   # 테스트 (종료 코드 = 결과)
docker compose --profile e2e down                                                      # 테스트 스택 정리
```

e2e는 앱과 분리된 테스트 스택(`e2e-db`·`e2e-migrate`·`e2e-backend`·`e2e-frontend`·`e2e-opensearch`·키워드 준비/worker)을 띄웁니다. DB·검색 색인은 메모리(tmpfs)에 있어 앱 데이터에 영향이 없고, 호스트에 포트를 열지 않으므로 앱이 실행 중이어도 됩니다. 초기 키워드 작업 완료 후 브라우저 검사를 시작합니다. 실패 시 스크린샷·trace는 `e2e/test-results/`, HTML 보고서는 `e2e/playwright-report/`에 생깁니다.

외부 서비스 없는 새 검색 단위 검사는 `uv run --project backend pytest backend/tests/test_rag_lexical.py -k "not real"`입니다. 실제 Nori/동기화 검사는 **폐기 가능한 테스트 전용** `HAEDAP_TEST_OPENSEARCH_URL`·`HAEDAP_TEST_DATABASE_URL`을 지정하고 `backend/`에서 `uv run pytest`로 실행합니다. 테스트는 임시 색인·스키마를 만들고 정리하므로 실제 앱 주소를 넣지 마세요. 미지정 시 해당 통합 검사는 건너뜁니다.

- **종료 후 `down` 정리를 빠뜨리지 마세요.** 테스트가 끝나도 Compose는 `e2e` 컨테이너만 멈추고 의존 서비스(`e2e-db` 등)는 계속 실행합니다. `--force-recreate`만으로 의존 DB까지 재생성되지 않는 환경이 확인됐습니다. 이전 테스트 스택을 정리한 후 실행해야 빈 DB가 보장됩니다. 앱을 켜 둔 채 테스트하려면 위 `up`과 `down` 명령 모두 `docker compose -p haedap-e2e-check --profile e2e ...`처럼 별도 프로젝트 이름을 사용하세요.
- 의존 서비스까지 자동으로 멈추는 Compose 옵션은 없어서, 끝나면 `down`으로 정리합니다. `--attach-dependencies`는 쓰지 마세요. `e2e-migrate`가 끝나는 순간 중단되어 **테스트를 돌리지 않고도 종료 코드 0**이 나옵니다(2026-10-13 확인).

Docker 없이 e2e를 돌리려면 **빈 DB로 띄운 스택**에 대고 `e2e/`에서 `npm ci`, `npx playwright install chromium`, `npx playwright test`를 실행합니다(주소는 `E2E_BASE_URL`, 기본 `http://127.0.0.1:5173`). 시나리오가 예시 데이터를 넣고 건수를 확인하므로 데이터가 있는 DB에서는 실패합니다.

### BM25 개발자 디버그

OpenSearch는 기본 Compose에 내부 서비스로 포함됩니다(512MiB JVM 힙, 컨테이너 상한 2GiB). 호스트의 `vm.max_map_count`는 262144 이상이 필요합니다. 공개 포트·Dashboards는 없고, 인증 없는 로컬 엔진은 backend/lexical-worker 전용 내부 네트워크에서만 접근합니다. 외부 서버를 연결할 때는 TLS·인증과 접근 통제를 별도로 구성하세요. 기존 DB·Chroma 볼륨은 유지하며 새 `lexical-data` 볼륨에 역인덱스를 보존합니다.

프로젝트 최상위에서 실행합니다. `up`은 실행 중인 서비스에 변경을 적용하므로 작업 시점을 정하고 실행하세요.

```powershell
docker compose up -d --build
# 기존 문서: dry-run 확인 후 명시적으로 초기 색인 요청 (기본 limit 100문서)
docker compose exec lexical-worker python -m api.rag_lexical_worker enqueue --limit 10000
docker compose exec lexical-worker python -m api.rag_lexical_worker enqueue --limit 10000 --apply
docker compose exec lexical-worker python -m api.rag_lexical_worker status --limit 100
# 실패한 작업 재시도. 원본 PostgreSQL 문서·청크는 변경하지 않음.
docker compose exec lexical-worker python -m api.rag_lexical_worker retry --apply
# 읽기 전용 정합성 검사; --apply를 붙이면 복구 작업 enqueue
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/lexical_index.py verify
# 소량 준비: --limit은 청크 수. 문서 일부만 처리하면 전체 완료로 인증하지 않음.
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/lexical_index.py index --document-title "Part-5D" --limit 10 --dry-run
```

신규 저장·개정·메타데이터·권한·비활성화·삭제는 커밋 후 `lexical-worker`가 자동 동기화합니다. pending → processing → done/failed이며, 5회까지 지수 간격으로 재시도합니다. 중단된 processing 작업은 세션 잠금 해제 후 다른 worker가 복구합니다. done은 bulk의 refresh와 문서 전체 확인·완료 receipt 발행 이후입니다. `verify --apply`나 enqueue는 누락·저장소 교체에도 사용할 수 있습니다. 삭제된 항목은 검색의 PG 필터에서 즉시 제외되고 worker가 원격 record를 정리합니다.

분석기·사전 계약이 바뀌면 새 색인이 필요합니다. 재청킹·PDF 재등록은 필요 없습니다. 아래 명령은 먼저 새 물리 색인에 전체 자료를 준비하고 검증한 후 alias를 원자적으로 전환합니다. 기존 색인·볼륨은 자동 삭제하지 않습니다.

전환 직후 현재 문서와 삭제 작업을 다시 enqueue하여 검증 도중의 변경도 재확인합니다. alias 전환과 PG enqueue는 단일 트랜잭션이 아니므로 전환 명령이 중단되면 `enqueue --limit 10000 --apply`와 `verify`로 복구하세요. 확인 중 최신 snapshot이 없는 문서는 해당 엔진에서 제외됩니다.

```powershell
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/lexical_index.py index --index haedap-lexical-rebuild-20261111 --apply
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/lexical_index.py promote --index haedap-lexical-rebuild-20261111 --apply
```

호스트에서 실행할 때는 `uv sync --locked --project backend` 후 `HAEDAP_OPENSEARCH_URL`과 DB 주소를 지정하고 같은 스크립트를 `uv run --project backend python scripts/lexical_index.py ...`로 실행합니다. Docker 내부 엔진에는 호스트 공개 포트가 없으므로 위 일회성 컨테이너 사용을 권장합니다.

등록된 문서를 다시 업로드하지 않고 PostgreSQL 청크의 질의 토큰·Top-K·점수·일치 토큰·문서명·페이지·본문 미리보기를 확인합니다. **검색 품질을 바꾸는 기능은 아니며 DB에 쓰지 않습니다.** LLM이나 UI도 호출하지 않습니다.

Docker 앱이 실행 중이면 저장소 루트의 PowerShell에서 다음을 실행하세요. 첫 줄은 최초 적용/백엔드 코드 변경 때만 필요하고, 실행 중인 웹앱·DB를 재시작하지 않습니다. 두 번째 줄은 같은 Compose DB에 연결하는 일회성 컨테이너이며 종료 후 자동 삭제됩니다. PC에 Python·uv를 추가 설치할 필요는 없습니다.

```powershell
docker compose build backend
docker compose run --rm --no-deps -T -v "${PWD}/scripts:/app/scripts:ro" backend python scripts/debug_bm25.py "선급이 자동으로 정지되는 경우는?" --top-k 5
```

특정 문서만 대상으로 확인하려면 끝에 `--document-title "선급 및 강선규칙"` 또는 `--document-id "출력에 나온 document_id"`를 추가합니다. ID는 논리 ID가 아닌 **현재 개정의 전체 ID**입니다. 두 옵션을 함께 쓰면 모두 만족해야 합니다. 제목은 대소문자를 무시한 부분 일치입니다.

- 기본은 guest(공개 문서)입니다. 관리자로 로그인한 화면과 비교하려면 `--username admin`처럼 **기존 활성 계정**을 지정합니다. 이는 DB 접근 권한을 가진 개발자의 열람 범위 시뮬레이션이며 웹 로그인 대체 기능이 아닙니다.
- `--kind all|imo|manual`: 기존 UI 종류 필터. 기본 `all`.
- `--preview-chars 0`: 본문 출력 생략. 기본 240자. `--json`: 기계가 읽을 수 있는 JSON 출력.
- 일치 토큰은 **제목·참조명·heading·본문**의 Nori 분석 토큰 교집합이며, 소수·조항 식별자와 질의 별칭을 반영합니다. **토큰별 점수 기여도가 아닙니다**.
- 점수는 OpenSearch의 `_score`이며 전체 색인 통계를 사용합니다. 문서 필터는 결과 후보를 제한합니다. 점수는 신뢰 확률이 아니며 일치가 없으면 `No matching chunks`를 표시합니다.
- 출력에 문서 내용이 포함될 수 있으므로 공유·로그 저장 전에 확인하세요. 이 도구 자체는 결과 파일을 저장하지 않습니다.

Docker 없이 실행하려면 Python·uv와 호스트에서 접근 가능한 DB의 `DATABASE_URL`이 필요합니다. 환경변수가 루트 `.env`보다 우선합니다. 운영 Compose는 DB 포트를 공개하지 않으므로 위 Docker 명령이 가장 간단합니다.

```powershell
uv run --project backend python scripts/debug_bm25.py "heavy deck cargo" --top-k 5
uv run --project backend pytest backend/tests/test_debug_bm25.py backend/tests/test_rag_retrieval.py -q
```

DB 연결 실패 시 실행 중인 Compose 프로젝트·DB 상태 및 `DATABASE_URL`을 확인하세요. `활성 사용자 계정을 찾을 수 없습니다`는 계정명/활성 상태를 확인해야 합니다. 기존 이미지에서 import 오류가 나면 첫 줄의 backend 빌드를 다시 실행합니다. 상세 [진단 계약](docs/specs/api.md#개발자-진단-cli-계약-2026-10-15-확정).

### 한국어 답변 고정 근거 평가

준비물은 backend 의존성을 설치한 Python·uv이며, 명령은 **저장소 최상위 PowerShell**에서 실행합니다. 기본 문서의 고정 근거와 한국어 질문 16개를 사용합니다. 기본 모드는 DB·모델을 호출하지 않고 원문을 복사하므로 평가 도구와 자료 연결을 확인하는 용도입니다.

```powershell
New-Item -ItemType Directory -Force .verification | Out-Null
uv run --project backend python scripts/evaluate_llm.py --output .verification/korean-extractive.json
```

실제 Ollama가 설치·실행되고 `ollama list`에서 모델을 확인한 뒤 아래를 실행합니다. 설정은 해당 터미널 프로세스에 적용되며 평가 도구는 개인 `.env`를 자동으로 읽거나 수정하지 않습니다.

```powershell
$env:LLM_API_BASE_URL = "http://127.0.0.1:11434/v1"
$env:OPENAI_MODEL = "qwen2.5:3b"
$env:LLM_RESPONSE_FORMAT = "json_schema"
uv run --project backend python scripts/evaluate_llm.py --mode llm --output .verification/korean-model.json
```

`--case sulphur-limits --case english-lookout-korean-answer`를 붙이면 일부 사례만 실행합니다. 출력 파일은 새 이름을 사용하세요. 기존 파일은 덮어쓰지 않습니다. 결과의 `execution=real_model`, 사례별 `outcome`·`duration_seconds`·`citation_valid`와 기대 답변 요지를 확인합니다. 모델 요청·응답 검증 오류는 결과에 남기고 종료 코드 1을 반환합니다. 설정·자료·출력 경로 오류도 코드 1이며, 정상적인 근거 부족 응답은 실행 오류가 아닙니다.

한글 포함·원문 인용 일치는 의미적 정답이나 한국어 품질 합격을 뜻하지 않습니다. `semantic_review=pending`인 답변은 사람이 근거와 대조해야 합니다. 이 평가는 검색·권한·Docker·브라우저 검증을 포함하지 않습니다. 상세 [평가 계약](docs/specs/llm-provider.md#7-한국어-생성고정-근거-평가-계약-2026-10-28-확정), [실제 검증 기록](docs/changelog.md)을 참고하세요.

저장된 평가에서 원문 문맥과 기대 사실을 함께 보는 사람 검토표를 만들 수 있습니다. 아래 명령은 모델·DB를 호출하지 않습니다. `korean-model.json`은 위 실제 모델 평가에서 생성한 파일이며, 도구 동작만 확인하려면 앞서 생성한 `korean-extractive.json`을 사용하세요.

```powershell
uv run --project backend python scripts/review_llm.py prepare --report .verification/korean-model.json --output .verification/korean-review.json
# korean-review.json의 각 cases 항목에서 verdict, reviewer, reviewed_at, notes만 편집
uv run --project backend python scripts/review_llm.py summarize --report .verification/korean-model.json --review .verification/korean-review.json --output .verification/korean-summary.json
```

각 사례의 `input.expected.facts`·`input.evidence`를 `result.statements`와 대조합니다. 수치·단위·조건과 누락·모순, 한국어 설명의 이해 가능성, 근거 부족 판단을 확인해 `verdict`를 `pending`에서 `pass` 또는 `fail`로 바꾸고, `reviewer`(검토자)·`reviewed_at`(`2026-11-03` 같은 ISO 날짜)·`notes`(판정 근거)를 채우세요. 아직 판단할 수 없으면 `pending`을 유지합니다. 나머지 원본·문맥·해시는 편집하지 않습니다.

요약의 `status`는 실제 모델 결과에서 `pass`/`fail`/`pending`이며, 발췌 실행은 항상 `extractive`로 구분합니다. 모델 실행 오류는 합격으로 기록할 수 없고, 미검토가 남으면 전체 합격이 되지 않습니다. 종료 코드 0은 요약 처리 성공으로, 품질 합격 여부는 JSON의 `status`를 확인하세요. 원본 평가 파일을 다시 저장해 바이트가 바뀌거나 고정 입력이 달라지면 무결성 오류로 종료 코드 1을 반환합니다. 과거 자료는 `prepare --cases <과거-평가셋.json> --seed <과거-seed.json>`으로 지정할 수 있고, 한 번 만든 검토표의 요약은 저장된 문맥을 사용합니다. 새 출력 경로를 사용하세요. 상세 [사람 검토 계약](docs/specs/llm-provider.md#저장된-평가의-사람-검토-cli-2026-11-03-확정).

### 표·차트 답변과 입력량 검증

통합 질문에서 `GT와 DWT 차이를 표로 정리해줘`처럼 요청하면 행별 원문 근거를 가진 표를 표시합니다. AI 모드에서 표를 생성하지 못하면 원문 발췌 표와 안내를 표시합니다. 선박·기간과 운항 분석을 선택하고 `CO₂ 배출량을 막대그래프로 보여줘` 또는 `연료 사용량 추이를 그래프로 보여줘`라고 요청하면 실제 저장된 기록의 차트를 표시합니다. 차트의 축·단위·정확한 값은 데이터 표에서 확인합니다. 새 그림 생성과 PDF 그림 자동 추출은 지원하지 않으며 원문 그림은 PDF 열람을 사용합니다.

많은 자료는 전체 집계와 표시 범위를 구분합니다. 요청 표는 최대 50행, 차트는 100점, 운항 요약의 원본 기록 미리보기는 200건입니다. 문서 근거를 생성 입력에 모두 넣지 못했거나 남은 생성 시간이 부족하면 안내와 원문 발췌로 전환합니다. 자세한 [지원 범위와 계약](docs/specs/answer-presentation.md)을 참고하세요.

입력량별 진단 명령은 저장소 최상위에서 실행합니다. 기본은 실제 seed 절을 추가하는 오프라인 발췌 시험이며 실제 문서 검색 규모 시험과 구분합니다. 실제 모델은 앞 절의 프로세스 모델 설정 후 `--mode llm`을 명시합니다. 새 출력 파일명을 사용하세요.

```powershell
uv run --project backend python scripts/evaluate_llm_load.py --output .verification/llm-load-offline.json
uv run --project backend python scripts/evaluate_llm_load.py --mode llm --case sulphur-limits --scenario one --scenario five --scenario five-long --output .verification/llm-load-model.json
```

결과에서 공급/선택 근거 수·바이트·생략된 ID·정답 근거 포함 여부, 실행 시간과 오류를 확인합니다. 바이트는 토큰 수가 아니며, 인용 검사 통과를 의미 정답으로 집계하지 않습니다. API의 단계별 계산 시간과 클라이언트가 측정한 전체 응답 시간도 구분합니다.

### 응답 지연 구간별 측정

질문 응답이 느릴 때 어느 구간이 오래 걸리는지 확인합니다. `model`은 DB·검색 없이 앱과 같은 도구 선택·답변 생성 요청을 스트리밍으로 다시 보내 첫 토큰·추론(thinking)·본문 시간을 나누고, `reasoning_effort=none` 변형과 비교합니다. Ollama이면 GPU 적재 비율과 문맥 길이도 표시합니다. `api`는 실행 중인 앱에 로그인해 `/api/ask`의 검색·도구 선택·생성 시간과 P95(목표 15초)를 집계하며, 일반 질문처럼 질의 이력이 남습니다. 스크립트는 `.env`를 읽지 않으므로 먼저 환경변수로 불러옵니다.

```bash
set -a; . ./.env; set +a
# 호스트에서 실행하고 .env 주소가 host.docker.internal이면 덮어씀
LLM_API_BASE_URL=http://127.0.0.1:11434/v1 uv run --project backend python scripts/benchmark_latency.py model --repeats 3
uv run --project backend python scripts/benchmark_latency.py api --base-url http://127.0.0.1:5173 --username <계정>
```

비밀번호는 실행 후 입력하거나 `HAEDAP_BENCH_PASSWORD`로 전달합니다. `--output <새 파일>.json`으로 결과를 저장합니다.

## 설정 (`.env`)

| 변수 | 기본값 | 설명 |
|---|---|---|
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | `haedap` / `haedap` / `haedap-local` | compose DB. 비밀번호는 DB 볼륨을 처음 만들 때만 적용됨 |
| `PORT` | `5173` | 화면 포트 |
| `HAEDAP_BIND` | `127.0.0.1` | `0.0.0.0`이면 LAN·서버 접속 허용 |
| `HAEDAP_ALLOWED_HOSTS` | (비움) | localhost 외에 접속에 쓰는 호스트 이름·IP(쉼표 구분) |
| `OPENAI_MODEL` | (비움) | 모델 서버의 정확한 모델 ID. 비우면 모델 답변 비활성 |
| `OPENAI_API_KEY` | (비움) | `api.openai.com`의 OpenAI 서버에만 전송. 해당 호스트에서 필수 |
| `DONGUK_AI_CHAT_API_KEY` | (비움) | `dongguk.edu`·하위 도메인 또는 동국 AI Chat 게이트웨이 `factchat-cloud.mindlogic.ai`에만 전송. 해당 호스트에서 필수 |
| `LLM_API_BASE_URL` | `https://api.openai.com/v1` | OpenAI 호환 API 접두 주소. `/chat/completions`는 앱에서 붙임. backend에만 전달 |
| `LLM_RESPONSE_FORMAT` | `text` | 기본은 JSON 출력 지시와 앱 내부 검증. 지원 서버·모델에서 `json_object` 또는 `json_schema` 선택 |
| `LLM_REASONING_EFFORT` | (비움) | 모든 모델 호출에 `reasoning_effort` 전송. Ollama의 Qwen3 추론을 끄려면 `none` ([공급자 계약](docs/specs/llm-provider.md)) |
| `MARITIME_DATA_API_TOKEN`, `MARITIME_DATA_DATABASE_URL` | (비움) | 해사 데이터 Tool 라우트(`/api/maritime-data/*`) 활성화 |
| `DATABASE_URL`, `HAEDAP_API_ORIGIN` | — | Docker 없이 실행할 때만 사용 (`DATABASE_URL`은 dbmate도 사용) |

### 모델 서버 연결

준비물은 실행 중인 OpenAI 호환 Chat Completions 서버와 그 서버의 모델 ID입니다. 루트 `.env`의 기존 DB 설정을 보존하고 모델 항목만 수정하세요. Docker Desktop에서 PC의 Ollama를 사용할 때 예시는 다음과 같습니다. 모델 자리표시는 `ollama list`에서 확인한 실제 설치 모델 ID로 바꿉니다.

서버 재시작 전에 기존 설정의 `OPENAI_BASE_URL` → `LLM_API_BASE_URL`, `OPENAI_RESPONSE_FORMAT` → `LLM_RESPONSE_FORMAT`으로 이름을 바꿉니다. 이전 두 이름은 더 이상 읽지 않으므로 이전 URL만 남겨 두면 기본 OpenAI 주소가 선택됩니다. `OPENAI_MODEL`·`OPENAI_API_KEY`는 유지하며, 기존 OpenAI 키 변수에 동국 키를 넣었다면 `DONGUK_AI_CHAT_API_KEY`로 옮깁니다. 두 키가 함께 있어도 대상 호스트의 키만 선택하며 로컬 Ollama·기타 호환 서버에는 두 키를 모두 보내지 않습니다. 자세한 호스트 규칙은 [공급자 계약](docs/specs/llm-provider.md#서버-설정)에 있습니다.

```dotenv
LLM_API_BASE_URL=http://host.docker.internal:11434/v1
OPENAI_MODEL=replace-with-installed-model-id
OPENAI_API_KEY=
DONGUK_AI_CHAT_API_KEY=
LLM_RESPONSE_FORMAT=text
```

루트에서 `docker compose up -d --build backend frontend`로 코드와 환경변수를 반영합니다. 직접 실행하는 백엔드에서는 URL을 `http://127.0.0.1:11434/v1`로 바꾸고 재시작하세요. 컨테이너 안의 `localhost`는 컨테이너 자신입니다. 호스트의 Ollama 바인딩·방화벽 설정과 Linux 안내는 [공급자 계약](docs/specs/llm-provider.md#접속-위치별-기본-url)을 따릅니다.

예상 결과: `/api/health`의 `llmConfigured`가 true가 되면 통합 질문에서 **AI 답변**이 기본 선택됩니다. 원문 발췌를 명시적으로 고르면 현재 계정 세션의 재연결에도 유지됩니다. 설정 유효성과 실제 생성 성공은 다릅니다. 일반 문서 질문에서 `generation=llm`, 유효 인용, 모델 실패 경고 없음까지 확인하고 답변의 의미·조건도 원문과 대조해야 합니다. 업무 workflow는 내부 생성 단계의 실제 공급자 응답도 확인해야 하며 `generation=workflow`만으로 모델 성공을 뜻하지 않습니다. 실패·잘린 응답·위조 인용은 `MODEL_FAILED_EXTRACTIVE_FALLBACK`과 원문 발췌로 전환됩니다. 설정이 잘못되면 `MODEL_NOT_CONFIGURED`입니다. 동국은 공식 API 주소·모델·인증 정보를 사용하며 웹 채팅 주소(`/dashboard/chat`)를 API 주소로 넣지 않습니다.

앱의 생성 대기는 기본 60초이며 `LLM_GENERATION_TIMEOUT_SECONDS`로 1–90초를 지정합니다. 로컬 모델을 미리 적재하고 서버 앞단 프록시 제한도 함께 확인하세요. 기본 호환 요청은 공급자별 선택 필드와 출력 토큰 한도를 보내지 않으며, 지원이 확인된 서버에만 `LLM_MAX_TOKENS`를 지정합니다. 앱은 최대 5개 답변 문장과 인용을 검증합니다. 상태 확인의 `llmConfigured=true`는 설정 유무이며 실제 모델 응답 성공을 보증하지 않습니다. 상세 형식·제약은 [공급자 계약](docs/specs/llm-provider.md)에 있습니다.

2026-11-12 초안부터 통합 질문의 자동 작업 선택에 모델이 필요합니다. 서버는 질문마다 문서를 검색하고, 모델이 OpenAI 호환 `tools`(tool calling)로 고른 데이터 도구를 검증해 실행합니다([ADR 0024](docs/adr/0024-llm-tool-selection.md)). 사용하는 모델 서버가 `tools` 파라미터를 지원해야 하며, 도구 선택 대기는 `HAEDAP_PLANNER_TIMEOUT_SECONDS`(기본 20초)로 조정합니다. 모델 없이 이전 규칙 경로를 쓰려면 `HAEDAP_QUESTION_ROUTER=legacy`를 설정합니다. 모델이 tool calling 형식을 안정적으로 지키지 못하면 `HAEDAP_PLANNER_FORMAT=json`으로 구조화 출력(`response_format` JSON 스키마) 방식을 쓸 수 있고, 추론 모델은 `HAEDAP_PLANNER_REASONING_EFFORT=none`(Ollama)으로 도구 선택 단계의 추론을 끌 수 있습니다. 실제 모델의 도구 선택 정확도는 `cd backend && uv run python ../scripts/evaluate_tool_selection.py [--format json] [--cases ../scripts/fixtures/tool-selection-holdout.json]`로 측정합니다.

push·PR에는 [GitHub Actions 검증](.github/workflows/verify.yaml)이 연결됩니다. backend 테스트(임시 PostgreSQL 포함), frontend 단위 테스트·빌드, Compose 구성 검사와 격리 브라우저 E2E를 실행합니다. 실제 외부 모델 키는 사용하지 않습니다. CI PR #14의 워크플로를 이 브랜치에도 통합했으며 실제 수행한 검증은 [변경 이력](docs/changelog.md)에 기록합니다.

## API

화면이 호출하는 경로는 모두 `/api/*`이며 Next.js가 backend로 전달합니다. 계약은 [`docs/specs/api.md`](docs/specs/api.md)에 있습니다.

| 경로 | 주요 기능 |
|---|---|
| `GET /api/health` | DB 연결·기능 상태와 CSRF 토큰 확인 |
| `POST /api/ask`, `/api/search` | 통합 답변과 문서 근거 검색 |
| `GET /api/documents`, `/api/operations`, `/api/reports` | 문서·운항·보고서 조회 |
| `POST /api/changes`, `/api/changes/review` | 관리자 변경과 승인 |
| `POST /api/tools/calculate_emissions`, `/api/tools/voyage_time` | 배출량·항해 시간 계산 |
| `/api/auth/*`, `/api/users`, `/api/history`, `/api/logs`, `/api/backups*` | 인증·사용자·이력·백업 |

변경 요청(POST)은 `GET /api/health` 응답의 `csrfToken`을 `X-Haedap-Token` 헤더에 넣어야 합니다.

## 해사 데이터 Tool (선택)

공개 DWT 후보를 별도로 연결해 MRV 보고 CO₂·추정 거리 기반 **참고 탄소집약도**를 제공한다. 참고값의 출처·시점/거리/DCS 범위 미검증과 계산 차단 사유를 함께 반환하며 공식 CII나 등급이 아니다. 참조 적재와 호출은 [사용 안내](docs/user-guide.md#dwt-후보를-참고-지표에-연결하기-선택), 계약은 [tools.md](docs/specs/tools.md)를 따른다. 이 기능은 서버 API이며 화면 자동 연결은 포함하지 않는다.

읽기 전용 조회·CO₂ 계산은 [`backend/tools/`](backend/tools/), 자료 정규화·전처리·적재는 [`scripts/`](scripts/)에 있습니다. backend와 같은 uv 환경을 사용하고, 해사 DDL도 루트 `migrations/`에서 앱 DDL과 함께 적용합니다. 기본은 앱과 같은 DB입니다. 기존 `ships`와의 연결은 검토한 명시적 매핑만 허용하며, 연간 MRV를 일별 `operations`로 바꾸거나 외부 선박을 대량 자동 등록하지 않습니다.

자료 준비 명령은 호스트 PC에서 실행하므로 Python·uv가 필요합니다. 먼저 [사용 안내의 DB 연결·migration 준비](docs/user-guide.md#마이그레이션전처리적재검증)를 따르세요. Docker DB를 쓸 때도 로컬 DB 포트와 호스트용 `DATABASE_URL`이 필요합니다.

```powershell
# 마이그레이션·호스트 DB 연결 준비 후, 저장소 최상위에서 실행합니다.
uv sync --project backend --group data
uv run --locked --project backend --group data python -m scripts.prepare_maritime_data --source D:/Data --out data/maritime-data/new-run
uv run --locked --project backend python -m scripts.load_data --data-dir data/maritime-data/new-run
# 미리보기에서 입력 파일·건수를 확인한 뒤 적용
uv run --locked --project backend python -m scripts.load_data --data-dir data/maritime-data/new-run --apply
```

적재기는 기본 미리보기에서는 DB에 연결하지 않으며 `--apply`에서만 migration 이력을 확인하고 이미 생성된 빈 해사 테이블에 CSV를 넣습니다. DDL은 실행하지 않습니다. `MARITIME_DATA_API_TOKEN`을 설정하면 같은 backend에 `/api/maritime-data/*`가 마운트됩니다(서버 전용 Bearer 토큰 필요, 화면 어댑터는 아직 없음). 별도 해사 DB를 선택한 경우에는 해당 DB에도 기본 init과 해사 마이그레이션이 필요합니다. 자세한 설정·검증·기존 스키마 채택 및 선박 연결은 [사용 안내 10절](docs/user-guide.md#10-해사-데이터-tool-선택), 호출 형식은 [API 명세](docs/specs/tools.md), 이번 변경 범위는 [ADR 0011 제안](docs/adr/0011-tools-runtime-and-data-preparation.md)을 보세요.

## 로컬 벡터·하이브리드 검색

웹 검색은 BM25·벡터 결과를 RRF로 결합합니다. `intfloat/multilingual-e5-small`(고정 revision, 384차원,
CPU, 약 1.18억 파라미터)은 Docker 빌드 시 다운로드·검증해 이미지에 포함합니다.
문서 저장과 함께 PostgreSQL에 작업을 기록하고 `rag-worker`가 커밋 후 자동 색인합니다.
검색 요청과 독립적으로 실행되며 기존 문서 전체를 소급해서 자동 색인하지는 않습니다.
모델 파일 약 0.5GB 외에 PyTorch 등 설치 공간과 실행 RAM이 필요합니다. 개발 PC는 여유 RAM
2~4GB 이상부터 검증하세요(동시 요청·청크 길이·프로세스 수에 따라 증가, 보장 최소값 아님).
문서 본문은 외부 임베딩 API로 보내지 않습니다. 모델 다운로드만 인터넷을 사용합니다.

임베딩은 backend에서 실행하고 Chroma 서버는 공식 `chromadb/chroma:1.5.9` 기반의
`backend/Dockerfile.chroma`로 별도 빌드합니다. 이 서버 이미지에는 앱 코드·PyTorch를 추가하지 않습니다.
`rag-vectors:/data/chroma`와 비 root UID 10001을 유지하며, 서버 포트는 호스트에 공개하지 않습니다.

프로젝트 루트 PowerShell에서 실행합니다. `up`은 새 migration 적용과 서비스 재생성을 포함하므로
실제 앱에 적용할 시점을 정해 실행하세요. 빌드만으로 실행 중인 서비스는 바뀌지 않습니다.

```powershell
# 모델 포함 이미지 빌드 (처음에는 인터넷·추가 약 0.5GB 필요)
docker compose build backend rag-worker chroma
# 사용자가 적용할 시점에: migration + backend/worker/Chroma + frontend
docker compose up -d
# 새 문서는 UI 저장 후 자동 처리. 작업 상태/실패 코드 확인
docker compose run --rm --no-deps rag-worker python -m api.rag_worker status --limit 20
# 기존 문서 초기 색인 또는 모델 변경/색인 누락 복구: 먼저 미리보기
docker compose run --rm --no-deps rag-worker python -m api.rag_worker enqueue --limit 10000
# 위 미리보기에서 확인한 문서를 작업 큐에 등록 (청크 원문은 수정하지 않음)
docker compose run --rm --no-deps rag-worker python -m api.rag_worker enqueue --limit 10000 --apply
# 실패 작업 수동 재시도 (기본 100건, 필요하면 --limit 조정)
docker compose run --rm --no-deps rag-worker python -m api.rag_worker retry --apply
# worker 중지/재시작 (웹앱은 유지, 미완료 작업은 재개)
docker compose stop rag-worker
docker compose up -d --no-deps rag-worker
docker compose logs -f rag-worker

# 기존 수동 일괄 색인·비교 CLI도 유지. scripts는 읽기 전용 마운트.
# DB 읽기 전용 미리보기 (guest 공개 문서 범위)
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/rag_index.py index --dry-run
# 먼저 제한된 문서로 검증. 전체 준비 시 필터/limit를 빼고 실행.
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/rag_index.py index --document-title "Part-5D" --limit 20 --apply
# 전체 문서가 준비되어야 벡터 검색에 참여. 위 --limit은 배치 처리 점검용.
# 기존 벡터 전체 검증 후 완료 확인 정보 등록 (재임베딩·PG 쓰기 없음)
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/rag_index.py verify --document-title "Part-5D" --apply
# 문서별 세 방식 비교 (본문은 출력 안 함)
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/debug_retrieval.py "heavy deck cargo" --document-title "Part-5D" --top-k 5
# 모든 사용자 범위를 준비하려면 실제 활성 관리자 계정 지정. PostgreSQL에는 쓰지 않음.
docker compose run --rm --no-deps -v ./scripts:/app/scripts:ro backend python scripts/rag_index.py index --username "관리자아이디" --apply --batch-size 16
```

웹 검색은 하이브리드 Top-5를 사용하고, 방식별 비교는 위 개발자 CLI에서 합니다.
BM25·벡터 각각에서 색인 준비된 허용 문서만 참여합니다. `lexical_coverage`와 `coverage`로 각 엔진의 준비·제외 범위를 확인합니다.
한 엔진만 사용 가능하면 해당 엔진 결과를 사용하고, 둘 다 불가하면 검색 불가(503)를 반환합니다. Kiwi/Python BM25 대체 경로는 없습니다.
`docker compose logs backend`의 `rag_fallback` 또는 비교 CLI의 `effective_mode`/`fallback_reason`으로 확인합니다.
비교 CLI의 `coverage.status`는 `full`/`partial`/`fallback`을 구분하고 허용·준비·제외 건수와 사유를 보여 줍니다.
기존 벡터는 `verify --apply`로 확인 정보를 준비하세요. 손상이 보고되면 같은 문서의 `index --apply` 또는 worker enqueue로 복구합니다.
`verify`만 실행하면 읽기 전용 검사입니다. 검색은 전체 record를 감사하지 않으므로 저장소 변경·장애 후에는 이 검사를 실행하세요.

호스트에서 작업할 때는 `uv sync --locked --project backend` 후
`uv run --locked --project backend python scripts/rag_index.py prepare`로 모델을 준비하고
`uv run --locked --project backend python scripts/rag_index.py ...`로 일괄 색인을 실행합니다.
자동 worker는 backend 폴더에서 `uv run --env-file ../.env python -m api.rag_worker run`으로 실행합니다.
호스트에서는 `HAEDAP_EMBED_MODEL_DIR`을 준비한 모델의 절대 경로로 지정하세요.
자동 worker와 CLI를 동시에 쓰려면 같은 Chroma HTTP 서버에 연결하세요(PersistentClient 파일 공유 금지).
Docker 개발은 `docker compose -f compose.yaml -f compose.dev.yaml up --build`이며 worker도 소스를 마운트합니다.
worker는 핫 리로드하지 않으므로 코드 변경 후 `docker compose restart rag-worker`가 필요합니다.
호스트의 `DATABASE_URL`이 실제 읽을 DB를 가리켜야 합니다. 기본 Docker DB는 외부 포트를 공개하지 않으므로
위의 일회성 컨테이너 명령을 권장합니다. 모델/Chroma 경로 및 동기화·복구 정책은
[운영 안내](docs/user-guide.md#로컬-벡터-색인-운영), [검색 계약](docs/specs/rag-vector.md)을 보세요.

## 문서

오프라인에서 기존 문서 한 건을 Docling으로 다시 추출하고 검토하는 절차는 [원본 PDF 재처리](docs/user-guide.md#원본-pdf-한-건-재처리)를 따른다.

| 문서 | 내용 |
|---|---|
| [`docs/README.md`](docs/README.md) | 전체 문서 목록과 작성 규칙 |
| [`docs/architecture.md`](docs/architecture.md) | 시스템 구조, 요청 흐름, 모듈 경계, 보안 경계 |
| [`docs/data-model.md`](docs/data-model.md) | PostgreSQL 테이블, 상태 값, 백업 형식 |
| [`docs/user-guide.md`](docs/user-guide.md) | 사용·운영 안내, 버전 교체, 문제 해결 |
| [`docs/specs/`](docs/specs/) | API·통합 답변 등 구현 계약 |
| [`docs/plans/`](docs/plans/) | 작업 계획과 진행 상태 |
| [`docs/adr/`](docs/adr/) | 주요 설계 결정 기록 |
| [`docs/changelog.md`](docs/changelog.md) | 변경 이력과 검증 기록 |
| [`AGENTS.md`](AGENTS.md) | 사람·코딩 에이전트 공통 작업 지침 |

팀 보고서는 Notion에서 관리합니다: <https://app.notion.com/p/dudco/3dc1cb63e55380e98972eda1ce1040b5>
