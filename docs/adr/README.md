# adr — 설계 결정 기록 (Architecture Decision Records)

- [0025. 관리자 원본 PDF 재처리](0025-offline-pdf-reprocessing.md) · 채택

- [0015 업무 스킬과 선택 LLM](0015-optional-model-workflow-skills.md): 고정 서버 실행기와 런타임 지침 · 채택 · 2026-10-15.

나중에 바꾸기 어려운 선택을 **왜** 그렇게 했는지 남깁니다. 새로 합류한 사람이나 에이전트가 "이건 왜 이렇게 되어 있지?"라는 질문에 답을 찾는 곳이고, 같은 논의를 반복하지 않게 해 줍니다.

추가 제안: [0013 - 제원 후보 별도 보존·MRV 참고 집약도 API](0013-mrv-reference-intensity.md) · 2026-10-13. 팀 PR #11의 0012와 번호를 구분합니다.

## 언제 쓰나

- 기술 스택, 저장소, 실행 구조, 인증·권한 방식, 모듈 경계, 외부 서비스 선택
- 대안이 여럿이었고 팀이 하나를 골랐을 때
- 기존 ADR의 결정을 뒤집을 때 (새 ADR로)

단순한 구현 세부, 일정, 작업 기록은 ADR이 아닙니다(→ `plans/`).

## 규칙

- 파일: `NNNN-주제.md` (4자리 번호, 마지막 번호 + 1, 영문 kebab-case). [`_template.md`](_template.md)를 복사합니다.
- 상태: `제안 → 채택 → 대체됨(NNNN) / 폐기`.
- **채택된 ADR의 본문은 고치지 않습니다.** 결정을 바꾸려면 새 ADR을 쓰고, 이전 ADR에는 상태 줄만 `대체됨(NNNN)`으로 바꿉니다. (오타 수정은 예외)
- 짧게 씁니다. 한 ADR에 결정 하나.

## 목록

- [0020 Chroma 전용 이미지](0020-dedicated-chroma-image.md): 대체됨(0021). 전용 서버 분리는 유지.
- [0019 로컬 E5·Chroma 검색](0019-local-vector-retrieval.md): 대체됨(0020).

| 번호 | 결정 | 상태 | 날짜 |
|---|---|---|---|
| [0017](0017-bounded-chunk-token-reuse.md) | 권한 인덱스는 매번 만들고 내용별 토큰만 크기 제한 메모리에서 재사용 | 대체됨(0023) | 2026-10-28 |
| [0001](0001-docs-directory.md) | 문서를 최상위 `docs/`에 모으고 AGENTS.md를 공통 지침으로 사용 | 채택 | 2026-10-08 |
| [0002](0002-single-gateway-next-and-node-api.md) | Node API 게이트웨이 하나 뒤에 Next.js를 루프백으로 둠 | 대체됨(0006) | 2026-10-05 |
| [0003](0003-sqlite-fts5-local-storage.md) | 내장 SQLite + FTS5로 로컬 저장·검색 | 대체됨(0009) | 2026-09-30 |
| [0004](0004-public-access-admin-only-writes.md) | 로그인 없는 일반 사용 + 관리자만 원본 자료 변경 | 대체됨(0016) | 2026-09-30 |
| [0005](0005-dev-mode-direct-processes.md) | 개발 모드는 백엔드·프론트를 각각 직접 실행 (Docker는 운영·테스트 환경용) | 채택 (접속 주소·프록시 방향은 0006, Docker 개발 오버레이는 0009로 일부 대체) | 2026-10-08 |
| [0006](0006-nextjs-entry-rewrites-to-api.md) | Next.js를 공개 진입점으로, `/api/*`는 rewrites로 내부 API에 전달 | 채택 (전달 수단은 0007로 대체) | 2026-10-08 |
| [0007](0007-runtime-api-origin-via-proxy.md) | `/api/*` 전달 주소를 빌드가 아닌 실행 시점에 결정(`proxy.js`) | 채택 | 2026-10-08 |
| [0008](0008-tools-query-and-calculation-boundary.md) | 해사 데이터 Tool의 독립 실행과 내부 API 연결 경계 | 제안 (실행 위치는 0009로 대체) | 2026-10-08 |
| [0009](0009-split-packages-and-compose.md) | frontend·backend 독립 패키지 + 최상위 docker compose + `e2e/` | 채택 (DB 초기화는 0010으로 대체) | 2026-10-13 |
| [0010](0010-dbmate-migrations.md) | DB 스키마를 최상위 `migrations/` SQL 파일 + dbmate로 관리 | 채택 | 2026-10-13 |
| [0011](0011-tools-runtime-and-data-preparation.md) | 해사 runtime·준비 작업 분리와 공통 마이그레이션·명시적 선박 연결 | 제안 | 2026-10-13 |
| [0012](0012-openai-compatible-chat-completions.md) | OpenAI 호환 Chat Completions 공통 호출과 로컬 인용 검증 | 대체됨(0013) | 2026-10-13 |
| [0013](0013-provider-credential-isolation.md) | 공통 LLM 설정과 URL 호스트에 따른 공급자별 인증키 격리 | 채택 | 2026-10-14 |
| [0014](0014-mindlogic-gateway-host.md) | 동국 AI Chat API 게이트웨이(Mindlogic) 호스트 계약 추가 | 제안 | 2026-10-14 |
| [0016](0016-crew-admin-authentication.md) | 개인 계정·최소 권한·업무 API 인증 | 채택 | 2026-10-21 |

0002~0004는 이미 구현된 결정을 2026-10-08에 소급 기록한 것입니다. 날짜는 해당 결정이 들어간 버전의 날짜입니다.

- [0021 PostgreSQL 작업 큐와 이미지 모델](0021-durable-index-jobs.md) — 대체됨(0022, 큐·모델 결정 계승)
- [0022 문서별 벡터 준비 상태](0022-document-vector-readiness.md) — 채택 (0021의 작업 큐 유지)

2026-10-29 통합 시 팀 main의 인증/토큰 캐시 ADR 번호를 보존하기 위해 RAG의 기존
0016/0017/0018을 0019/0020/0021로 재번호화했다. 결정 내용은 바꾸지 않았다.

- [0023 OpenSearch/Nori 키워드 검색](0023-opensearch-lexical-index.md) — 채택

- [0024 LLM 도구 선택과 서버 검증](0024-llm-tool-selection.md) — 제안
