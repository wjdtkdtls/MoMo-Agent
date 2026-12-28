# 리눅스 실행 기록 (스파이크)

이 문서는 `10.8.1.69`에서 2026-12-28에 실제로 실행한 내용만 기록한다. 데이터 디렉터리는 `~/workspace/momo-data`.

## 1. 환경

| 항목 | 값 |
| --- | --- |
| OS/arch | Ubuntu 24.04.5 LTS, Linux 7.0.0-44-generic, x86_64 |
| CPU/RAM/GPU | 8 vCPU, 23 GiB, GPU 없음 |
| Swift | `/tmp/swift/usr/bin/swift`, Swift 6.0 (swift-6.0-RELEASE), `x86_64-unknown-linux-gnu` |
| Python | runtime venv `python 3.14.9`; `uv 0.11.8` (`~/.local/bin/uv`) |
| Node / pnpm | Node v24.22.0; prepare가 사용한 pnpm은 `~/.hermes/tools/pnpm-12.15.0-linux-x64/pnpm` |
| dsh | `@deepseek-ai/dsh` 0.2.2-rc.5 (runtime에 준비됨) |
| 모델 엔드포인트 | `http://10.8.1.70:8011/v1`, `deepseek-v4.1-flash`, Bearer 키는 `profile/.env` |
| STT | BuzzASR `http://10.8.1.70:12301/v1/transcribe` (한국어) |
| 화자 임베딩 | **cmp170hx(10.8.1.70):12302** `momo-embed.service` (sherpa-onnx 2.0.4 + CAM++ ONNX 192-d). `.69` 로컬 모델은 fallback |
| ffmpeg | `/usr/bin/ffmpeg` (오디오 디코드) |
| qrencode | `/usr/bin/qrencode` (초대 QR PNG) |
| socat | `/usr/bin/socat` (`expose-tailnet.sh`) |

`uv`는 PATH에 없어서 셸에서 `~/.local/bin`을 먼저 넣었다. `uv run --no-project --python 3.14 ...`의 첫 실행은 래퍼용 CPython 3.14.4를 내려받았고, 실제 게이트웨이는 미리 준비된 venv의 Python 3.14.9로 실행됐다.

runtime venv에는 Access가 필요로 하는 패키지가 이미 들어 있었다: `aiohttp 3.14.3`, `aiortc 1.15.0`, `cryptography 50.0.1`. `momo_agent.py prepare`만으로 Access 서버까지 실행 가능했다. 화자 임베딩용 `sherpa-onnx==2.0.4`는 `setup-speaker-embedding.sh`로 별도 설치했다(requirements.lock은 변경하지 않음).

## 2. 포트와 프로세스

| 포트 | 프로세스 | 실행 방법 |
| --- | --- | --- |
| `P` = 8765 | `momo_agent.py _gateway` (dsh superagent) | `start-hub.sh` → 준비된 venv Python으로 `momo_agent.py serve` |
| `P+1` = 8766 | Context/데이터 HTTP 서버 | 게이트웨이 `ContextService`가 같은 프로세스 안에서 시작 |
| `P+2` = 8767 | Access public API | `access_server.py --data-dir ...` |
| `P+3` = 8768 | Access control API (api-key) | Access가 같은 프로세스 안에서 시작 |
| `P+4` = 8769 | Linux 음성 브리지 | `speech_bridge_buzz.py` |

`P`는 `connection.json`의 `port`에서 읽는다. 단 tailscale 초대 엔드포인트는 코드에 `8767`이 하드코딩되어 있으므로 기본값 8765를 유지해야 한다.

로그/PID는 `<data-dir>/runtime/linux-port/`에 있다.

## 3. 실행한 명령과 결과

### 3.1 사전 준비 (사용자가 이미 확인한 것)

```sh
cd ~/workspace/momo-agent
uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py init --data-dir ~/workspace/momo-data
# config.yaml / .env 설정
uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py prepare --data-dir ~/workspace/momo-data
```

`profile/config.yaml`은 `custom` provider / `deepseek-v4.1-flash` / `http://10.8.1.70:8011/v1`, `profile/.env`에 `OPENAI_API_KEY`가 있는 상태였다.

### 3.2 허브 기동

```sh
Scripts/linux-port/start-hub.sh
```

출력(요약):

```text
gateway started on :8765
access server started on :8767 / control :8768
speech bridge started on :8769 (BuzzASR http://10.8.1.70:12301/v1/transcribe)
```

게이트웨이 로그에서 dsh 시작/준비 완료 확인:

```text
dsh.started ... provider=momo-custom model=deepseek-v4.1-flash host=10.8.1.70:8011 ...
dsh.ready ... elapsed_ms=1545
```

`start-hub.sh`는 이미 정상인 프로세스를 다시 띄우지 않는다. `stop-hub.sh`로 시작한 프로세스만 PID 파일로 종료하고, 종료를 최대 15초 기다린다. 실제로 stop → 포트 5개 비움 → start 재기동을 확인했다.

WireGuard VPN용 HTTPS 인그레스(Caddy `10.8.1.69:443`)와 Access external tunnel은 별도로 `Scripts/linux-port/https-ingress.sh up`으로 올린다. Caddyfile과 Access provider가 `external`+enabled로 저장되어 있으면 `start-hub.sh`가 재시작 시 Caddy도 함께 다시 띄운다. 내용은 [vpn-https.md](vpn-https.md) 참고.

### 3.3 기본 API

```sh
curl http://127.0.0.1:8765/health
# {"status": "ok", "engine": "superagent", "dsh_ready": true}

curl -H "Authorization: Bearer $(cat ~/workspace/momo-data/api-key)" \
  http://127.0.0.1:8765/v1/capabilities
```

`/v1/capabilities`에서 `features.run_submission=true`, `features.runs_idempotency.durable=true`를 확인했다.

### 3.4 Access(페어링/검증/채팅)

```sh
Scripts/linux-port/pair_check.py
```

출력:

```text
PASS: invite payload, pairing approved, capabilities, context/v1/status, conversation snapshot, context/v1/sources, pair/revoke
device_id=<uuid> (revoked)
```

별도로 수동 검증한 내용:

- Access control `/status`: `agent_online=true`
- 초대 payload → `POST /pair/requests` → `/pair/decide` 승인 → `GET /pair/requests/{id}`의 `connection` 확인
- 승인된 기기 토큰으로 Access public 경유:
  - `GET /v1/capabilities` 200
  - `GET /context/v1/status` 200, `workspace_id` 일치, `source_sync=true`, `memory_writer="SuperAgent"`
  - `GET /momo/v1/conversation/snapshot` 200
  - `GET /context/v1/sources?limit=2` 200
  - `GET /context/v1/transcription/status` 200
  - `GET /context/v1/memories`, `/context/v1/health` 200
  - `GET /momo/v1/conversation/subscribe?after=0` → `text/event-stream`으로 `ready`/`work.updated` 수신
- `POST /momo/v1/conversation/messages` (`Accept: text/event-stream`)로 한국어 메시지 전송 → `run.accepted` → `message.committed`(어시스턴트 응답) → `run.completed`. 실제 vLLM 모델 응답이 돌아옴.

### 3.5 음성 파이프라인 end-to-end

```sh
RUNTIME=~/workspace/momo-data/runtime/venv/bin/python
$RUNTIME Scripts/linux-port/speech_bridge_buzz.py --selftest
# {"ffmpeg": true, "buzz_ok": true, "buzz_url": "http://10.8.1.70:12301/v1/transcribe"}
```

브리지 단독 호출(1.48초 16kHz mono WAV):

- `GET /internal/v1/health` → `silero_available=true`, `moss_available=true`, `redimnet_available=true`, `engine="buzzasr+energy-vad"`
- `POST /internal/v1/vad` → `has_speech=true`, `speech_seconds=1.23`, `intervals=[{start_sec:0.03,end_sec:1.26}]`, `engine="energy-vad"`
- `POST /internal/v1/transcribe-window` → `segments=[{start_sec:0.0,end_sec:0.86,speaker_tag:"S01",text:"front left"}]`, `raw_text="front left"`
- `POST /internal/v1/dictate` → `text="front left"`
- `POST /internal/v1/embed` (실제 음성 `fangjun-sr-1.wav`, 2.3s) → 192차원, L2 norm `1.0`, `clean_seconds=1.89`, `bucket_frames=200`
- `POST /internal/v1/embed` (다른 화자 `leijun-sr-1.wav`) → 192차원, norm `1.0`, 두 화자 간 코사인 ~0.19, 같은 화자 다른 구간 ~0.9965
- 허브 `POST /v1/voiceprints/profiles/{id}/samples` → HTTP 200, `sample_count=1`, `quality.latency_ms≈20ms` (테스트 프로파일은 삭제)
- 원격 오프로드: `.69` 브리지 `/internal/v1/embed` 3회 HTTP 전체 60~66ms, 추론 `latency_ms` 19.7~24.6ms, 로그 `source=remote remote_ms=18.1~22.8`
- `.70` 원격 `/embed` 직접: 2.3s 샘플 20~29ms, 4.2s 샘플 33~43ms (로컬 이전 추론 대비 약 2~10배 빠름; 첫 로컬 호출은 모델 로드로 ~260ms였다)
- `.70` `momo-embed.service`: active, `0.0.0.0:12302` 리스닝, ufw inactive, 토큰 없이 401

허브 경유(오디오 업로드 → 비동기 처리):

1. `POST http://127.0.0.1:8766/v1/audio/chunks`에 WAV와 메타데이터(`source_kind=watch`, `codec=wav`, `recorded_at=now`, `duration_sec=1.48`)를 올림 → `accepted=true`
2. 약 12초 후 `GET /context/v1/transcription/status` → `queue.done=1`, `latest_window.status="done"`, `engine.reachable=true`
3. `GET /context/v1/source` → `text="[说话人 1] front left"`, `spans` 1건, `event_windows` 1건

12초 지연은 오디오가 더 들어오지 않을 때 창을 닫는 `window_flush_silence_seconds=12` 설정과 ASR 호출 시간 때문이다. 실제 시계/폰이 지속적으로 청크를 보내는 경우와 별개다.

### 3.6 systemd --user 자동 기동

- 유닛: `~/.config/systemd/user/momo-hub.service` (저장소 `Scripts/linux-port/momo-hub.service`)
- 설치: `Scripts/linux-port/install-systemd-user.sh --now`
- `enabled`, `active (running)`, `Linger=yes`
- cgroup에 gateway/dsh/Access/speech bridge/Caddy/슈퍼바이저가 모두 포함됨
- `systemctl --user stop` → 443/8765~8769 모두 내려가고 `inactive`; `systemctl --user start` → 8765/8769 health, HTTPS `/pair/identity`, Access `agent_online=true`/tunnel `connected` 모두 정상
- speech bridge 프로세스를 kill → 5초 내 슈퍼바이저 감지 → systemd `Restart=always`(RestartSec=3)로 새 MainPID 기동 → 전체 서비스 정상
- 실제 재부팅은 아직 미실시(enable+linger+stop/start+장애 재기동으로 검증). 상세는 [systemd-user.md](systemd-user.md).

## 4. Swift 툴체인 조사

허브에는 Swift가 필요 없지만, 향후 리눅스 네이티브 도구를 만들 때의 제약을 확인하기 위해 `/tmp/swift/usr/bin/swift` 6.0으로 패키지를 프로브했다. 기존 파일은 건드리지 않고 `/tmp` 사본에서 실험했다.

| 패키지 | 선언 | 결과 |
| --- | --- | --- |
| `MoMoAgentWeb` | `swift-tools-version: 6.2`, platforms `.iOS(.v18)`, `.macOS(.v14)` | Swift 6.0이 매니페스트를 읽지 못함(`tools version 6.2.0` 오류). tools 6.0으로 바꾸고 platforms를 지우면 컴파일 시작. 그러나 모든 소스에 `import FoundationNetworking`이 없어 `URLSession`/`URLRequest` 오류, 추가 후에도 Linux Swift 6.0에는 `URLSession.bytes(for:)`가 없어 실패 |
| `MoMoMacSpeech` | `swift-tools-version: 6.0`, platforms `.macOS(.v15)` | Linux Swift 6.0의 PackageDescription이 `.macOS(.v15)`를 모름(`reference to member 'v15' cannot be resolved`). 코드도 CoreML/Accelerate/AVFoundation/AudioToolbox/SoundAnalysis/Network, ObjC++ CoreML 래퍼라 Apple 전용 |
| `MoMoAgentKit` | `swift-tools-version: 6.2`, `.iOS(.v18)/.macOS(.v14)/.watchOS(.v10)` | tools version 오류. `MoMoLink`의 `LocalSyncServer`는 `#if canImport(Network)`로 Linux에서 빈 모듈이 됨. `Vendor/SherpaOnnx`도 6.2 + xcframework 바이너리 |
| `MoMoAgentAgentClient` | `swift-tools-version: 6.2`, WebRTC·CryptoKit·Network·Vision 등 | tools version 오류. Apple 전용 API 다수 |

정리:

- 리눅스 Swift 6.0만으로 현재 패키지를 그대로 빌드하는 것은 불가능하다. 필요하면 **Swift 6.2 툴체인**을 설치하거나, 작은 Linux 전용 Swift 패키지를 별도로 두는 편이 낫다.
- `MoMoAgentWeb`은 "웹 검색/읽기" 라이브러리이지 웹 UI가 아니다. 리눅스 허브는 Python `web_search.py`를 쓰므로 이 패키지가 없어도 된다.
- 리눅스 허브 실행 경로에는 Swift 빌드 산출물이 전혀 필요 없다.

## 5. 리눅스에서 아직 확인하지 않은 것

- 실제 TestFlight iPhone 페어링·승인·tunnel 연결은 성공(사용자 확인). 화자 등록은 `/embed` 구현 후 서버측 enroll 200 확인, 실기기 재시도 대기
- m4a/AAC 등 실제 Watch/iPhone 오디오 청크 디코드 (ffmpeg가 있으므로 가능할 것으로 보지만 실청크 미검증)
- 한국어 음성 품질, 다화자 분리, 전사 `speaker_embeddings`와 CAM++ 등록 프로필의 자동 매칭
- iPhone 앱이 `capabilities`의 `momo_connection.direct_endpoints`를 받아 실제 경로 전환에 쓰는지 (external HTTPS에서 `base_url`/`data_url`이 채워지는 것 자체는 확인)
- APNs 푸시, 커넥터(메일/Feishu), life illustrations, 예약 작업의 실제 실행
- liveness/재시작 후 자동 복구(재페어링 없이 reconnect)
- 실제 재부팅 후 자동 기동(유닛 enable+linger 및 stop/start/장애 재기동은 검증, 리부트는 미실시)

## 6. 테스트 후 데이터 상태

`~/workspace/momo-data`에는 이번 검증으로 소스 1건, 대화 1턴, revoked 테스트 기기 여러 개가 남아 있다. 운영 데이터로 쓰기 전에 새 디렉터리로 다시 init하거나 `context/context.sqlite`, `runtime/conversation.sqlite`, `access/devices.sqlite3`를 정리하면 된다.
