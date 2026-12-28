# 음성 파이프라인 대체안 (CoreML → 리눅스 CPU)

Mac은 `MoMoMacSpeech`가 CoreML/ANE로 네 가지 모델을 돌린다. 리눅스 허브는 이 모델들을 그대로 쓸 수 없으므로, **같은 loopback HTTP 계약을 유지하는 별도 프로세스**로 대체한다. Python 런타임(`Apps/MacApp/Context/audio_pipeline.py`, `context_server.py`)은 수정할 필요가 없다.

이번 스파이크는 BuzzASR + 에너지 VAD 브리지(`Scripts/linux-port/speech_bridge_buzz.py`)로 계약과 end-to-end 경로를 검증했다. 이 문서는 그 계약과 다음 단계 선택지를 정리한다.

## 1. 현재 Mac 음성 구성

`MacSpeechHost`가 `MacSpeechHTTPServer`를 `127.0.0.1:<P+4>`(기본 8769)에 띄운다.

| 모델 | 역할 | 출력 |
| --- | --- | --- |
| Silero VAD (CoreML) | 60초 청크 발화/무음 판별, 발화 구간 | `has_speech`, `speech_seconds`, `intervals` |
| MOSS-Transcribe-Diarize 0.9B (CoreML) | 한국어 포함 다국어 전사 + 타임스탬프 + 화자 태그 + hotwords | `segments[{start_sec,end_sec,speaker_tag,text}]` |
| ReDimNet2+ LMFT B6 (CoreML) | 192차원 화자 임베딩 | 화자 프로필 등록/매칭, `speaker_embeddings` |
| AudioSet AST (CoreML) / Apple SoundAnalysis | 60초 청크의 소리 이벤트/음악/장면 태그 | `AcousticAnalysisResult` |

Context 서버의 흐름:

1. `POST /context/v1/audio/chunks` → `AudioPipeline`이 저장, VAD 요청
2. `has_speech=true`면 전사 큐에 넣고, 근처 청크를 하나의 창으로 합쳐 `/internal/v1/transcribe-window` 호출 (최대 60초 live window 등 설정)
3. 화자 임베딩으로 `VoiceprintStore`가 화자 라벨 결정 후 `sources/spans`에 저장
4. 별도 스레드가 `/internal/v1/acoustic`으로 음향 태그를 붙임(없으면 `skipped`)

## 2. 브리지 HTTP 계약

`MacSpeechBridgeClient`(`audio_pipeline.py`)가 기대하는 것. 모든 JSON 키는 snake_case다.

- 주소: `MOMO_SPEECH_URL`이 있으면 그 값, 없으면 `http://127.0.0.1:<P+4>`
- 인증: inference 요청은 `Authorization: Bearer <runtime api-key>`. health만 예외
- 오류: 4xx는 영구 실패, 5xx는 재시도. 503 응답에 `{"preempted": true}`가 있으면 재시도 큐로 돌림
- 오디오 인자는 로컬 파일 경로. Mac은 `AudioDecoder`로 디코드, 리눅스 브리지는 `ffmpeg`로 디코드

| 경로 | 요청 | 응답 (필요 필드) |
| --- | --- | --- |
| `GET /internal/v1/health` | — | `SpeechBundleStatus`: `models_root`, `silero_available`, `moss_available`, `redimnet_available`, `audio_set_available`, `sound_analysis_available`, `*_loaded`, `moss_accelerator_mask`, `redimnet_accelerator_mask`, `idle_eviction_seconds`, `last_used_unix`, `thermal_state` |
| `POST /internal/v1/vad` | `{audio_path, threshold?, min_speech_sec?, min_silence_sec?, analyze_acoustic?, acoustic_engine?}` | `{duration_sec, speech_seconds, intervals:[{start_sec,end_sec}], has_speech, rms_db, snr_db, engine, acoustic?}` |
| `POST /internal/v1/transcribe-window` | `{audio_paths:[...], hotwords?, language_hint?, extract_speaker_embeddings?, allow_bisect_retry?, lane?}` | `{segments:[{start_sec,end_sec,speaker_tag,text}], speaker_embeddings:[{speaker_tag,embedding,clean_seconds,snr_db,sample_start_sec,sample_end_sec}], raw_text, duration_sec, encode_sec, decode_sec, total_sec, generated_tokens, possibly_truncated, retried_with_bisection, accelerator_mask}` |
| `POST /internal/v1/embed` | `{audio_path, start_sec?, end_sec?, apply_vad?, min_seconds?}` | `{embedding: [192 floats L2], clean_seconds, snr_db, rms_db, bucket_frames, latency_ms}` |
| `POST /internal/v1/dictate` | `{audio_path, hotwords?, language_hint?}` | `{text, duration_sec, elapsed_sec}` |
| `POST /internal/v1/acoustic` | `{audio_path, engine?}` | `AcousticAnalysisResult`: `engine, duration_sec, total_windows, elapsed_ms, speech_ratio, music_ratio, bgm_dominant, media_likely, tags:[...], scene_hints:[...]` |
| `POST /internal/v1/unload` | `{}` | `{ok: true}` |

주의:

- `segments`의 `start_sec`/`end_sec`는 전달한 `audio_paths`를 **이어 붙인 창 기준**이다. Context 서버가 원래 청크/벽시계로 다시 매핑한다.
- `speaker_embeddings`가 비어 있어도 Context 서버가 세그먼트의 모든 `speaker_tag`에 `embedding: null` 항목을 보충한다. 다만 화자 프로필/음성 지문 기능은 제대로 동작하지 않는다.
- 모델별 타임아웃은 클라이언트에 고정되어 있다: VAD 45초, transcribe 300초, dictate 120초, embed 60초. CPU MOSS가 60초 창을 300초 안에 못 끝내면 창 크기를 줄이거나 브리지 큐/모델을 바꿔야 한다.
- `silero_available`/`moss_available` 등은 상태 표시용이다. Context 서버는 현재 이 값으로 요청을 건너뛰지 않는다.

## 3. 대안 A: BuzzASR (이번 스파이크)

BuzzASR 서비스: `POST http://10.8.1.70:12301/v1/transcribe` (한국어 전용으로 알려짐)

실측으로 확인한 요청 형식:

- **raw 오디오 바디**를 그대로 보낸다. 16kHz mono 16-bit WAV를 `Content-Type: audio/wav`로 보냈을 때 동작했다.
- multipart `file=`나 JSON `audio_base64`는 이 구현에서 빈 결과를 돌려줬다.
- 응답: `{"segments":[{"text","start","end","duration"}], "text":"..."}`. 화자 정보 없음.

장점:

- 이미 떠 있고, 추가 모델 다운로드/CPU 부담이 허브 밖(10.8.1.70)에 있다.
- 한국어 단일 화자 개인 녹음에서는 품질 기대치가 높다.
- 인터페이스가 단순해 브리지를 빠르게 만들 수 있다.

한계와 대응:

| 한계 | 이번 스파이크 | 다음 단계 |
| --- | --- | --- |
| VAD가 없음 | 30ms RMS + 바닥 대비 임계값 + gap merge 에너지 VAD | Silero VAD ONNX(`snakers4/silero-vad`, CPU)로 교체. `min_speech_sec=0.25`, `min_silence_sec=0.50` 등 기존 파라미터에 맞춤 |
| 화자 분리 없음 | 모든 구간 `S01` | 아래 3.1 참고 |
| 화자 임베딩 없음 | `/embed`가 501 | ReDimNet2+ ONNX 또는 대체 임베딩 모델 |
| hotwords/언어 힌트 없음 | 무시 | MOSS 또는 BuzzASR의 지원 형식이 확인되면 전달 |
| 원본 다화자/시간 정밀도 | `segments`의 시작/끝만 사용 | MOSS가 더 정확할 수 있음 |
| 한국어 외 언어 | 서비스 특성에 따름 | 다국어 필요 시 MOSS |

### 3.1 BuzzASR 사용 시 화자 분리 방안

1. **MVP: 단일 화자 `S01`** — 개인 일상 녹음은 대부분 한 명이 말한다는 가정. 구현이 가장 작고, 스파이크와 동일. 통화/회의/가족 대화에서는 라벨이 뭉개짐.
2. **sherpa-onnx 화자 분리 (권장 후보)** — pyannote segmentation ONNX + speaker embedding ONNX + clustering을 CPU로 실행. 이미 iPhone 쪽에 `Vendor/SherpaOnnx`가 있어 모델/접근이 익숙하고 C++/Python 라이브러리로 Linux에서 쓸 수 있다. 다만 세그먼트 경계와 ASR 세그먼트를 다시 정렬해야 한다.
3. **ReDimNet2+ 임베딩 + 클러스터링** — 각 전사 세그먼트의 오디오 구간에서 임베딩을 뽑고 세션 내에서 클러스터링해 `S01`/`S02`를 만든다. VAD/전사 경계를 그대로 쓰므로 별도 segmentation 모델은 덜 필요하지만, 겹치는 발화/짧은 발화에서 품질이 제한된다.
4. **pyannote.audio** — 품질은 기대할 수 있지만 모델 라이선스/토큰과 CPU 비용, 추가 의존성이 크다. 라이선스 확인 후 선택.

어느 경우든 세그먼트별 `speaker_tag`와 `speaker_embeddings`를 만들어 Context 서버에 돌려주면 `VoiceprintStore`가 기존처럼 동작한다.

## 4. 대안 B: MOSS-Transcribe-Diarize 0.9B (PyTorch/ONNX CPU)

원본: `OpenMOSS-Team/MOSS-Transcribe-Diarize` (Hugging Face, Apache-2.0, 0.9B ≈ 1.82GB BF16). Whisper-medium encoder + VQ adaptor + Qwen3 0.6B decoder. 한 번의 추론으로 타임스탬프 + `[S01]` 화자 태그 + hotwords를 출력한다. 즉 **별도 화자분리 모델이 필요 없다**는 것이 가장 큰 장점이다. 다만 화자 임베딩은 출력하지 않으므로 음성 지문용 `/embed`는 별도 모델이 필요하다.

CPU 후보:

1. **ONNX Runtime CPU (권장 조사 대상)** — `moonbox-dev/MOSS-Transcribe-Diarize-ONNX`는 `fp16`/`int8`/`int4` 번들과 `pipeline.py`를 제공하고 CPU/CUDA/DirectML을 지원한다. int8 기준 audio encoder 319.5MB + decoder 666.9MB + embed 155.9MB + tokenizer로 약 1.14GB다. CUDA에서의 RTF 0.12만 카드에 있으므로 이 x86 CPU에서 실측이 필요하다.
2. **GGUF + CrispASR** — `cstr/MOSS-Transcribe-Diarize-GGUF`(q4_k 1.2GB 등)을 `crispasr --backend moss-diarize`로 실행. Linux CPU에서 llama.cpp 계열로 돌릴 수 있는 후보지만 별도 바이너리/백엔드 통합이 필요하다.
3. **PyTorch CPU** — 공식 `transformers` + `trust_remote_code` + `torch`(CPU). 모델 카드에 CPU 벤치마크가 없고, 0.9B를 float32로 돌리므로 라이브 지연은 느릴 가능성이 크다. 백필/배치 용도로만 권장.
4. **SGLang/vLLM** — 모델 카드의 권장 서빙 경로는 CUDA 중심. GPU 없는 이 머신에는 부적절하다.
5. **soniqo ONNX INT8** — decoder를 WebGPU용 MatMulNBits로 변환한 번들. 서버 CPU ONNX Runtime에는 moonbox 쪽이 더 자연스럽다.

ONNX/MOSS 브리지에서 처리할 일:

- 16kHz mono로 디코드 → 30초 창으로 encoder 실행 → 기존 MOSS 프롬프트(`[start][Sxx]text[end]`)로 greedy decode → Context 서버가 원하는 `start_sec/end_sec/speaker_tag/text` JSON으로 파싱
- `hotwords`/`language_hint` 전달(모델 카드의 프롬프트 레시피 사용)
- 60초 창이 300초 타임아웃 안에 끝나는지 벤치마크. 느리면 `window_max_seconds`를 낮추거나 live/backfill 우선순위 큐를 구현(현재 Swift 서버에는 dictate > live > backfill preemption이 있음. Python 브리지는 별도 큐가 필요)
- 긴 창은 `allow_bisect_retry`처럼 실패 시 분할 재시도( Context 서버가 다중 청크 실패 시 단일 청크로 isolate retry를 이미 함)

## 5. 화자 임베딩(ReDimNet2+) 대체

Mac은 ReDimNet2+ LMFT B6 192차원 임베딩을 쓴다. `/internal/v1/embed` 응답은 `embedding` 192 floats(L2 정규화), `clean_seconds`, `snr_db`, `rms_db`, `bucket_frames`, `latency_ms`다.

선택지:

- Hugging Face에 ReDimNet2+ 계열 ONNX/가중치 후보가 있다: `suprim/redimnet2-plus-onnx`, `lab260/redimnet2-plus`, `Wespeaker/wespeaker-voxceleb-redimnet2-B6-LMFT` 등. **Mac 번들과 동일한 모델(특히 LMFT B6)의 ONNX export인지 확인**하고, 192차원·입력 전처리(mel/window)를 맞춰야 한다.
- MOSS 화자 태그(`S01`, `S02`)만으로 UI 라벨을 만들고, 음성 지문 등록/매칭은 임베딩 모델이 준비될 때까지 비활성화할 수 있다. 이 경우 기존 Mac에서 등록한 프로필과 비교하지 않는 편이 안전하다.
- 임베딩 모델을 바꾸면 벡터 공간이 바뀐다. 기존 `voiceprints`의 프로필 임베딩과의 코사인 유사도를 그대로 쓰면 안 되고, 재등록이 필요하다. 새 리눅스 허브를 처음부터 시작하면 이 문제가 없다.

## 6. 음향 태그(AudioSet AST)

CoreML `AcousticContextAnalyzer`는 527개 AudioSet 라벨을 정규화해 중국어 `label`/`scene_hints`로 매핑한다(`AcousticContextAnalyzer.swift`). 리눅스에서 같은 기능을 하려면:

- `MIT/ast-finetuned-audioset-10-10-0.4593` 같은 AST 모델을 PyTorch/ONNX CPU로 돌리고
- 527 라벨 → 정규화 태그/장면 힌트 매핑을 Swift에서 포팅해야 한다

우선순위는 낮다. `/internal/v1/acoustic`이 `total_windows=0` 또는 404를 돌려주면 Context 서버는 `acoustic_status=skipped`로 두고 전사/메모리는 계속 진행한다. 스파이크 브리지는 0 windows 응답을 돌려준다.

## 7. 이번 스파이크 브리지 구현 요약

`Scripts/linux-port/speech_bridge_buzz.py`:

- `--port`(기본 8769), `--data-dir`로 `api-key` 읽기, `--token` 또는 `MOMO_SPEECH_TOKEN`, `--buzz-url`(기본 `http://10.8.1.70:12301/v1/transcribe`)
- `ffmpeg -v error -nostdin -i <path> -f s16le -ac 1 -ar 16000 -`로 디코드
- VAD: 30ms RMS, 10번째 백분위 바닥 +10dB(최소 -50dBFS) 임계값, 0.4초 gap merge, 0.25초 minimum
- 전사: 파일들을 PCM으로 이어 붙여 16k mono WAV로 만들어 BuzzASR에 raw POST, 응답의 `segments`를 `start_sec/end_sec/speaker_tag:"S01"/text`로 변환. 세그먼트가 없고 `text`만 있으면 전체 구간 1개로 반환
- `/embed`: 501, `/acoustic`: `total_windows=0`, `/unload`: `{ok:true}`
- 동시 요청은 `ThreadingHTTPServer`로 처리하지만 우선순위/preemption은 없음(스파이크 한계)

실측:

- `--selftest`: `{"ffmpeg": true, "buzz_ok": true}`
- `/usr/share/sounds/alsa/Front_Left.wav` → 16k WAV 변환 후 VAD `has_speech=true`, 전사 `front left`
- 허브 오디오 업로드 → 12초 뒤 `transcription_status`의 `done=1`, `sources`에 `[说话人 1] front left` 스팬 저장

## 8. 권장 순서

1. **지금**: BuzzASR 브리지 + 에너지 VAD + `S01`로 한국어 단일 화자 경로를 먼저 안정화(같은 계약 유지). Silero VAD ONNX를 같은 브리지에 추가.
2. **다화자 필요 시**: MOSS ONNX(int8) CPU를 별도 벤치마크해 60초 창이 300초 안에 드는지 확인. 들어가면 `/transcribe-window` 백엔드만 교체(BuzzASR에서 MOSS로 또는 병행).
3. **화자 프로필/음성 지문**: ReDimNet2+ ONNX 포팅 및 기존 프로필 재등록 정책 결정.
4. **음향 태그**: AST ONNX + 라벨 정규화 포팅 (선택).
5. **사전 로딩/우선순위**: 라이브 지연이 문제면 브리지에 우선순위 큐와 모델 keep-alive 추가.
