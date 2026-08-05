# BL Studio 콘텐츠 계약 v6 구현 증거

- 기준 문서 SHA-256: `938E8656083EDE520FC5DF760DC4B5FB347538F312E2980A9C014E3AA2F11C2D`
- 앱 버전: `1.8.1-local`
- 검증일: 2026-07-21 (Asia/Seoul)

이 문서는 “구현했다”는 설명이 아니라 코드·테스트·실제 로컬 데이터·실행 파일 검증 위치를 연결하는 인수인계 표입니다.

## 항목별 구현 상태

| 명세 영역 | 구현 위치 | 자동 검증 | 상태 |
|---|---|---|---|
| SourceRecord 정규화 | `pipeline_v2.normalize_source_records` | 명세 14, 15, 20~23 | 완료 |
| EvidenceItem 및 역방향 supports | `pipeline_v2.extract_evidence_items`, `build_claim_ledger` | `test_evidence_items_receive_reverse_claim_links` | 완료 |
| 수치·효능·진단·가격·자격 claim 단위 근거 | `pipeline_v2.audit_claim_ledger`, `audit_document_claims` | 명세 16~23, 25~26, 31~36 | 완료 |
| 관할·유효기간·공식자료 충돌 | `pipeline_v2.audit_claim_ledger` | 명세 20~22 | 완료 |
| 구조화 문서 블록 | `pipeline_v2.build_article_document` | 명세 1~6 | 완료 |
| 구조화 FAQ·표·인용·references | `pipeline_v2`의 block validator와 renderer | 명세 7~13, 23~24 | 완료 |
| 결정적 로컬 structure repair | `pipeline_v2.repair_article_document` | 명세 29~30 | 완료 |
| 4단계 품질 상태 | `pipeline_v2.quality_state` | 명세 50~55 | 완료 |
| revision 단위 사람 승인 | `job_store.save_human_review`, `create_publish_job`, `transition_publish_job` | 명세 51~55 + `test_revision_change_after_queue_creation_blocks_publish` | 완료 |
| 네이버·티스토리 독립 outline/문서 | `pipeline_v2.platform_contract`, `audit_platform_independence` | 명세 37~42 | 완료 |
| sectionId 기반 이미지 배치 | `pipeline_v2.build_image_contract`, `render_platform_document` | 명세 43~44 | 완료 |
| 실제 픽셀 내용·OCR·결함 검수 | `app._vision_analyze_generated_image`, `pipeline_v2.image_fit_score` | 명세 45~49 + 픽셀 적합도 테스트 | 완료 |
| 실제/의미 중복 이미지 검출 | `pipeline_v2.perceptual_distance`, `job_store.find_semantic_duplicate_images` | 명세 47 + cross-article 테스트 | 완료 |
| 이미지 실패 시 정확히 1회 재생성 | `app.generate_image_asset` | `test_generated_image_pixel_failure_gets_exactly_one_retry` | 완료 |
| 비전 장애 시 무검수 재생성 금지 | `app._generated_image_retry_reasons` | `test_vision_outage_never_spends_on_blind_regeneration` | 완료 |
| SQLite 발행 상태 머신·lease·복구 | `job_store.py` publish state machine | 명세 56~65 | 완료 |
| 멱등 키·원격 게시물 중복 방지 | `job_store.create_publish_job`, `reconcile_publish_job` | 명세 56~59 | 완료 |
| 공개 페이지·제목·가시성 원격 증명 | `app.verify_remote_public_post` | private/deleted/identity 테스트 | 완료 |
| 구조 매니페스트·대표 이미지 후조건 | `desktop_shell.finish_auto_publish_verification`, `job_store.transition_publish_job` | `test_exact_manifest_and_representative_postconditions_are_required` | 완료 |
| 사람 검토 화면의 주장·근거·이미지·플랫폼 독립성 표시 | `static/app.js`, `static/local.css` | `test_review_workspace_exposes_contract_evidence_and_actual_image_audit` | 완료 |
| Search Console URL Inspection 공식 API | `app.inspect_search_console_url`, `/api/search-console/inspect` | mocked 공식 응답 + 미연결 테스트 | 코드 완료 |
| JSON→SQLite/문서 계약 마이그레이션·백업 | `app.migrate_content_contract_v6_evidence_image_v2` | 실제 재실행 `alreadyApplied=true`, DB integrity `ok` | 완료 |
| 명세 고정 회귀 | `tests/test_pipeline_v2_spec.py` | 정확히 65개, 65/65 통과 | 완료 |
| 전체 회귀 | `tests/` | 190/190 통과 | 완료 |
| 무창 EXE 빌드 | `build-exe.ps1`, `BLStudio.exe` | launcher check 0, editor-host check 0 | 완료 |
| EXE 내장 서버 스모크 | `BLStudio.exe --server` | health 1.8.1-local, posts 4, DB integrity ok | 완료 |

## 실제 로컬 데이터 검사

- SQLite `PRAGMA integrity_check`: `ok`
- articles: 4
- source_records: 62
- evidence_items: 62
- claims: 81
- claim_evidence: 65
- document revision history: 16
- image_assets: 13
- image_placements: 13
- publish_jobs: 0
- publish_attempts: 0
- 현재 문서 품질 상태: 기존 원고는 모두 `hard_block`
- EXE SHA-256: `E64864E718E255B9C91FB1E72F1570F24218C10736B2F29B38695A2EF4EBCB64`
- EXE 크기: 5,848,232 bytes

기존 원고를 자동 통과시키지 않은 이유는 근거 없는 수치·효능·진단 주장과 실제 픽셀 미검수 이미지가 남아 있기 때문입니다. 이는 데이터 손실이 아니라 새 품질 계약이 의도대로 작동한 결과입니다. 해당 원고는 최신 공식 근거 재수집과 이미지 재검수 후 새 revision으로 다시 승인해야 합니다.

## 외부 상태가 있어야 끝나는 실환경 검증

다음 두 항목은 코드나 테스트를 더 작성한다고 실제 성공으로 만들 수 없습니다.

1. **Google Search Console 실계정 검사**
   - 현재 런타임 결과: `not_connected`
   - 이유: 로컬 암호화 저장소에 Google OAuth client/refresh token이 없음
   - 연결 도구: `configure-search-console.ps1`
   - Search Console에 사이트를 등록한 것과 API OAuth 연결은 별개입니다.

2. **네이버·티스토리 실발행 후속 검증**
   - 코드 조건: 공개 URL 재조회, 제목 확인, 비공개/삭제 페이지 차단, 입력 매니페스트, 대표 이미지 확인
   - 실제 검증 조건: 각 보존 브라우저 프로필에 유효한 로그인 세션과 사용자가 승인한 `publish_ready` revision이 최소 1건 필요
   - 로그인/CAPTCHA는 자동 우회하지 않고 `FAILED_MANUAL`로 멈춥니다.

외부 자격 정보가 없는 상태에서 이 두 항목을 “실환경 통과”라고 기록하지 않습니다.

## 재현 명령

```powershell
python -m py_compile app.py pipeline_v2.py job_store.py desktop_shell.py
node --check static\app.js
python -m unittest tests.test_pipeline_v2_spec
python -m unittest discover -s tests
.\build-exe.ps1
```

EXE 빌드 후 `BLStudio.exe`를 실행하고 `/api/health`의 버전이 `1.8.1-local`인지 확인합니다. 빌드 결과는 `BLStudio.exe`와 `_runtime`이며 `data` 폴더를 교체하지 않습니다.
