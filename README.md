# 👕 스파오 세일 PWA (SPAO 남성·공용 40%↑)

스파오(SPAO) 공홈 **남성·공용 세일 상품 중 즉시할인율 40% 이상**이면서, 아우터·니트·상의 **L(100)**, 하의 **32·82**(S/M/L 체계 하의는 **M·L**), 잡화는 재고 있는 사이즈가 있는 상품만 모아, 안드로이드 폰 홈 화면에 앱처럼 설치해 보는 웹앱(PWA)입니다.
여성 스파오는 `디그샷 ANA` 앱에서 따로 추적하므로 여기서는 **여성·키즈를 제외**합니다.

- 상단 고정 헤더: 맨 왼쪽 위 **`👕 스파오 세일` 제목을 누르면 필터·정렬 초기화 + 맨 위로**
- **검색**: 모델명·품번 검색 (예: `셔츠`, `SPYJG49C90`)
- **카테고리 칩**: 전체 · 아우터 · 니트 · 상의 · 하의 · 잡화(있을 때만)
- **할인율 구간 칩**: 전체 · 40% · 50% · 60%↑ (40~49 / 50~59 / 60~100)
- **정렬 버튼**: `최근 할인순 ↕`(기본) → `할인율 높은순` → `할인율 낮은순` → `가격 낮은순` → `가격 높은순` (`sessionStorage`에 기억)
  - 최근 할인순 = 스파오 공홈 `sellStartTs`(할인 시작) 최신순, 동률은 할인율 높은순 → 가격 낮은순
- 맨 위 **`📌 *특이사항`** (변동이 없어도 항상 한 줄 표시): 전일 최종 스냅샷(`prev_day_snapshot.json`) 대비 **신규 40%↑ 진입 · 추가 가격 인하 · 품절·내려감**
  - 새 항목이 생긴 날만 `🕒 M/D HH:MM 추가됨`
  - 품절(내려감)은 기본 접힘 토글 `📦 품절 (내려감) · N건` — `sale_ended`(40% 미만으로 빠짐: `이전가격 → 현재가격`) · `sold_out`(품절·보유 사이즈 품절)
- 카드: 사진 · 할인율 배지 · 제목+품번 · 즉시할인가 · ~~정가~~ · 할인율 · 재고 있는 사이즈 칩 · `성별 · 카테고리 · 품번 · YY.MM.DD부터`
  - 카드 전체를 누르면 `https://www.spao.com/i/item?itemNo=…&lowerVendNo=…` 상품 페이지로 바로 이동
  - **`🎟️ 쿠폰가 OO원 (OO%)`**: 공홈 `finalDcPrice`(쿠폰·즉시할인 반영 최적가)가 판매가보다 낮을 때만 보조 표기
  - **이랜드몰·지마켓 더 싼 가격**: 같은 품번(`SP[A-Z0-9]{8}`) 상품이 **스파오 공홈 가격보다 싼 경우만** 작은 초록 링크 `이랜드몰 OO원` / `지마켓 OO원`으로 표시 (누르면 그 상품 페이지로 이동)
- 헤더의 **`🏷️ 이랜드몰·지마켓 더 싼 것만 표기 (M/D HH:MM 확인)`** 배지를 누르면 채널별 확인 개수·매칭·더 싼 상품 수를 볼 수 있습니다.
- 라이트/다크 모드 자동 대응(`<meta name="color-scheme" content="light dark">`), 삼성 인터넷 정사각형 칩 버그를 피하는 직사각형 사이즈 칩(32×22, compact 28×20), 오프라인에서도 마지막 데이터 표시(Service Worker, `CACHE_NAME = 'spao-sale-pwa-v1'`)
- 사진 위 `가격인하` 문구 배지 없음 · 후기·별점 없음 · 재고 수량 숫자 없음

## 파일 구성

| 파일 | 설명 |
|---|---|
| `index.html` | PWA 본체 (화면·필터·정렬·렌더링) |
| `manifest.json` | 앱 이름(`스파오 세일` / `SPAO 40%↑`)/아이콘/standalone 설정 |
| `sw.js` | Service Worker (`data.json` 네트워크 우선, 정적 파일·썸네일 캐시) |
| `icon-192.png` · `icon-512.png` | 앱 아이콘 (SPAO 40%↑) |
| `data.json` | 현재 40%↑ 재고 보유 카드 목록 + `*특이사항` + 외부몰 비교 정보 |
| `prev_day_snapshot.json` | 전일 최종 기준 스냅샷 (19:00 최종 실행에서만 갱신) |
| `thumbs/` | 상품 썸네일 (160×160 JPEG, `{itemNo}.jpg`) |
| `scrape.py` · `requirements.txt` | 수집 스크립트와 의존성 |
| `.github/workflows/update.yml` | 11:10·19:00 KST 자동 수집 → 커밋 → GitHub Pages 배포 |
| `.github/workflows/deploy-ui.yml` | 화면 파일(`index.html`·`manifest.json`·`sw.js`·아이콘)만 바뀌면 ~20초 빠른 배포 |

## 수집 범위

- 스파오 공홈 세일 API `https://www.spao.com/api/item/sale?size=100&dispLctgNo=2605000008&sort=40&page=N` (남성·공용)
  - `orgSellprice`(정가) 대비 `sellprice`(판매가) **즉시할인율 40% 이상**만
  - `우먼` 플래그·키즈 상품 제외
- 상품 페이지 JSON-LD로 카테고리·성별 확인 → 화면 카테고리(아우터·니트·상의·하의·잡화)로 분류
- 옵션 API(`/api/i/items/{itemNo}/lowervends/{lowerVendNo}/options`)로 색상별 사이즈 실재고(`sellPossQty > 0`) 확인
  - 아우터·니트·상의: **L(100)**
  - 하의: **32·82** (숫자 사이즈가 없는 S/M/L 체계 하의는 **M 또는 L**)
  - 잡화: 재고 있는 아무 사이즈
- 타깃 사이즈 재고가 없는 상품은 목록에서 빠지고, 전일 스냅샷에 있었다면 `*특이사항`의 **품절·내려감**에 올라갑니다.
- `sellStartTs`를 할인 시작일(`sale_date`)로 저장해 `최근 할인순` 정렬과 카드 메타(`YY.MM.DD부터`)에 씁니다.

### 이랜드몰 · 지마켓 비교

- **이랜드몰** `spao.elandmall.co.kr` MEN(`1711332978`)·WOMEN(`1711333016`) 카테고리 전체를 60개씩 페이지 순회(현재 약 1,980개) → 상품명의 품번(`SP[A-Z0-9]{8}`)으로 매칭, **최종할인가**(`data-saleprice`, 쿠폰·즉시할인 반영)를 비교
- **지마켓 공식 미니샵 `ELANDSPAO1`** 목록을 60개씩 페이지 순회(현재 293개/5페이지) → 품번 매칭, **판매가**(`box__price`)를 비교
- 두 채널 모두 `curl_cffi`(Chrome 지문)로 요청하고, 스파오 공홈 가격보다 **엄격히 싼 경우만** 카드에 링크를 답니다.
- 어느 채널이 막히거나 실패해도 스파오 공홈 목록은 그대로 저장됩니다(해당 채널 `ok: false`로 기록, 헤더 배지에 `미확인` 표시).
- 응답은 로컬 재실행용으로 `.cache/ext_*.json`에 30분간 캐시하며 저장소에는 올리지 않습니다.

## GitHub Pages로 배포하기

주소: https://thisisforautube-max.github.io/spao-sale/ (저장소 `thisisforautube-max/spao-sale`)

1. 저장소의 **Settings → Pages → Build and deployment → Source**를 **GitHub Actions**로 선택합니다.
2. 저장소 웹 UI에서 **Add file → Create new file** → 파일 이름 칸에 `.github/workflows/update.yml` 전체를 입력하고 아래 내용을 붙여 넣습니다. 같은 방법으로 `.github/workflows/deploy-ui.yml`도 만듭니다.
   > Pickle GitHub App에는 `workflows` 권한이 없어 워크플로 파일은 앱 푸시에 포함되지 않습니다. 빈 저장소에서 파일을 만들 때는 `https://github.com/thisisforautube-max/spao-sale/new/main` 링크로 바로 들어가면 빠릅니다. (파일 이름 칸에 `.github/workflows/update.yml`을 그대로 넣어야 하고, 경로를 폴더로 잘못 넣으면 `Commit changes` 버튼이 반응하지 않습니다)
3. 저장소의 **Actions** 탭 → `스파오 40%↑ 자동 갱신` → **Run workflow**를 한 번 실행합니다. (1~3분)
   - 끝나면 `https://thisisforautube-max.github.io/spao-sale/` 주소로 열립니다.
4. Actions 실행 중 `git push`가 권한 오류로 실패하면 **Settings → Actions → General → Workflow permissions**를 **Read and write permissions**로 바꿔 주세요.

이후에는 매일 **11:10 · 19:00 KST**에 자동으로 돌아갑니다. (GitHub Actions 스케줄은 몇 분 늦게 시작될 수 있습니다)
- 11:10 실행: `data.json`만 갱신 (전일 최종 스냅샷은 어제 19:00 기준 유지)
- 19:00 실행: `data.json` 갱신 + `--finalize-day`로 `prev_day_snapshot.json`을 오늘 19:00 수집본으로 갱신
- 수동 실행 시 `finalize_day`를 켜면 19시 최종 실행처럼 스냅샷까지 갱신합니다.

## 안드로이드 '홈 화면에 추가' (3줄)

1. 크롬에서 배포 주소를 엽니다.
2. 오른쪽 위 **⋮ 메뉴 → 홈 화면에 추가**(또는 **앱 설치**) → **설치**를 누릅니다.
3. 홈 화면의 **SPAO 40%↑** 아이콘을 눌러 앱처럼 엽니다.

## 로컬에서 테스트하기

```bash
cd spao-sale-pwa
python3 -m http.server 8000
# 브라우저에서 http://localhost:8000 열기
```

> `index.html`을 파일로 직접 열면(`file://`) 브라우저 보안 때문에 `data.json`을 못 읽습니다. 위처럼 간단한 정적 서버로 열어 주세요.

## 수동으로 수집하기

```bash
pip install -r requirements.txt
python3 scrape.py                # 11:10용: data.json만 갱신
python3 scrape.py --finalize-day # 19:00 최종용: data.json + prev_day_snapshot.json 갱신
python3 scrape.py --no-ext       # (디버그) 이랜드몰·지마켓 비교 생략
```

- 스파오 세일 목록(4페이지 내외) + 40%↑ 후보의 상품 메타·옵션 확인(동시 6개) + 이랜드몰(약 38페이지)·지마켓(5페이지) 순회로 **1분 30초~2분** 정도 걸립니다. `timeout-minutes`는 30분으로 잡아 두었습니다.
- `thumbs/{itemNo}.jpg`가 없는 새 상품은 이미지를 내려받아 가운데 정사각형 크롭 160×160 JPEG로 저장하고, 현재 목록·내려간 상품에 없는 오래된 썸네일은 정리합니다.
- 옵션 확인이 일시적으로 실패한 상품은 직전 `data.json`의 사이즈 정보로 보완해 품절로 오인하지 않습니다.

## GitHub 없이 쓰기

이 폴더를 그대로 정적 호스팅(또는 로컬 서버)에 올려도 앱은 똑같이 동작합니다. 다만 자동 갱신은 GitHub Actions가 하므로, GitHub에 올리지 않으면 데이터 갱신은 `python3 scrape.py`를 직접 실행해야 합니다.
