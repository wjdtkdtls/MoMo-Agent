# 화자 라벨 한글화 마이그레이션

날짜: 2026-12-28
증상: iPhone 전사 화면에서 익명 화자 라벨이 중국어 `说话人 1 / 说话人 3`로 표시됨. 허브가 `span.speaker`와 `sources.text`에 중국어 리터럴을 저장하고 있었기 때문.

## 코드 변경

- `Apps/MacApp/Context/voiceprint_store.py`
  - 새 익명 라벨 생성: `f"화자 {next_num}"` (기존 `说话人 N` → `화자 N`)
  - 프로필 삭제/기본 라벨: `"화자"` (기존 `"说话人"`)
  - `matched_name` 정규식/정렬/삭제 SQL/빈 값 목록: `화자`와 기존 `说话人` 둘 다 허용
- `Apps/MacApp/Context/audio_pipeline.py`
  - fallback 기본 라벨 `"화자 1"` (기존 `"说话人 1"`)
- `Apps/MacApp/Context/transcript_speakers.py`
  - `_ANONYMOUS_SPEAKER_RE`에 `화자` 추가, 기존 `说话人`도 계속 매칭
- `Apps/MacApp/Context/speaker_proposals.py`
  - 익명 클러스터 `from_speaker` 검증이 `화자 N`과 기존 `说话人 N` 둘 다 통과
- `Apps/MacApp/Context/memory_graph.py`, `memory_review.py`
  - generic speaker regex에 `화자` 추가(기존 `说话人` 유지)
- `Apps/MacApp/Context/life_context.py`, `chat_feedback_sources.py`
  - 스톱워드/키워드 목록에 `화자` 추가
- 프롬프트·툴 설명의 `[说话人 N]` 예시를 `[화자 N]`로 변경
  - `Apps/MacApp/Runtime/momo_cli.py`
  - `Apps/MacApp/Runtime/superagent_gateway.py` (`relabel_recording_speakers` 설명/`from_speaker` 예시, legacy `说话人 1`도 허용된다고 명시)
  - `Apps/MacApp/Runtime/superagent_runtime.py` (`from_speaker="화자 1"` 예시)
  - `Vendor/SuperAgent/src/app/tools/momo-pim.ts`, `src/app/sessions.ts`, `lib/index.js`
- SuperAgent 런타임 재준비:
  - `momo_agent.py prepare --data-dir ~/workspace/momo-data` 실행
  - 설치된 `dsh-superagent/lib/index.js`에도 `[화자 N]` 반영, `runtime/superagent/prepared.json` bundle sha 갱신

일반 중국어 산문/시스템 프롬프트의 `说话人` 단어는 화자 라벨이 아니므로 전부 번역하지 않았다. 라벨 패턴과 명시적 예시만 변경했다.

## 기존 데이터 마이그레이션

스크립트: [migrate_speaker_labels.py](../../Scripts/linux-port/migrate_speaker_labels.py)

```sh
systemctl --user stop momo-hub.service
/home/wjdtkdtls/workspace/momo-data/runtime/venv/bin/python \
  Scripts/linux-port/migrate_speaker_labels.py --data-dir /home/wjdtkdtls/workspace/momo-data
systemctl --user start momo-hub.service
```

동작:

1. 백업 생성: `<data-dir>/backups/speaker-labels-ko-<timestamp>/context.sqlite` + `memory-search.sqlite`
   - 이번 실행 백업: `/home/wjdtkdtls/workspace/momo-data/backups/speaker-labels-ko-20261228-174202/`
2. `context.sqlite` 전 테이블의 텍스트 컬럼에서 라벨 패턴 치환
   - `说话人\s*\d+` → `화자\s*\d+`
   - `[说话人]`/인용된 bare `说话人` 같은 bare 라벨도 `화자`로 처리
   - `sources.text`는 `ContextStore.refresh_mac_source_speakers()`가 payload spans에서 다시 만들고 `version`/`revision`을 bump하도록 남겨 둠
   - 결과: `sources`, `source_spans`, `session_speaker_clusters`, `jobs`, `memory_reviews`, `source_event_boundaries`가 갱신되고, iPhone이 변경된 소스를 다시 받을 수 있도록 source revision이 올라감
3. 메모리 볼트 `.md`(`<data-dir>/memories/**/*.md`)도 같은 라벨 패턴만 치환(현재 파일에는 해당 라벨이 없어 0건)
4. 파생 검색 인덱스 `runtime/memory-search.sqlite`는 백업 후 삭제(다음 검색 시 변경된 소스/노트에서 재구축)
5. `--dry-run`은 DB를 변경하지 않고 개수만 출력

이번 실행 결과:

- 변경 테이블: `jobs`, `memory_reviews`, `session_speaker_clusters`, `source_event_boundaries`, `source_spans`, `sources`
- source revision bump: 3건
- `context.sqlite` 내 `说话人` 잔여: 0
- 메모리 볼트 md 변경: 0 (해당 라벨 없음)
- 백업: 위 경로

## 검증

`systemctl --user stop` → 마이그레이션 → `systemctl --user start momo-hub.service` 후 확인:

| 확인 | 결과 |
| --- | --- |
| gateway `/health` | `{"status":"ok","engine":"superagent","dsh_ready":true}` |
| speech `/internal/v1/health` | `buzzasr+energy-vad`, `embed_mode=remote` |
| Context `/v1/status` | `source_sync=true`, `memory_writer="SuperAgent"` |
| 기존 소스 API 응답 | 빈 소스/`[화자 1] 안녕`/긴 전사 모두 `[화자 1]`, `[화자 3]` 등으로 표시, `说话人` 없음 |
| DB 잔여 문자열 | `context.sqlite` 전 테이블 `说话人` 0건 |
| 허브 재시작 후 | systemd 재시작 뒤에도 `[화자 N]` 유지 |
| 새 라벨 생성 | 새 익명 화자 분석 시 `resolve_window_speakers`가 `화자 1` 반환(임시 DB로 확인) |
| 기존 라벨 호환 | 기존 `test_voiceprint_store.py`, `test_timeline_events.py`, `test_personal_context.py`, `test_memory_review.py`, `test_superagent_runtime.py`, `test_agy_backend.py` 등 통과 |

## 주의

- 아이폰 앱(Swift)은 아직 `hasPrefix("说话人 ")` 체크가 있어, `화자 1` 라벨에 대해 일부 피커/동작에서 "`不是「화자 1」`" 같은 버튼이 보일 수 있다. 앱 바이너리는 이번에 수정하지 않았고 허용된 동작이다.
- 기존 `说话人 N` 데이터가 새로 들어와도 regex/검증은 계속 허용하지만, 새로 생성되는 라벨은 `화자 N`이다.
