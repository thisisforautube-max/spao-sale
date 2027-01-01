#!/usr/bin/env python3
"""스파오(SPAO) 남성·공용 40%↑ PWA용 data.json 생성 스크립트.

동작
----
1. 스파오 공홈 세일 목록(spao.com /api/item/sale, dispLctgNo=2605000008 남성·공용)을 끝까지
   순회해, 키즈·여성(우먼)을 제외한 **즉시할인율 40% 이상** 후보를 모은다.
   (여성 스파오는 `디그샷 ANA` 앱에서 따로 추적한다.)
2. 후보 상품의 상품 페이지(JSON-LD)로 카테고리·성별을 확인하고, 옵션 API로 색상별 사이즈
   실재고(sellPossQty > 0)를 확인한다.
   - 상의·아우터·니트: L(100)
   - 하의: 32 / 82 (숫자 사이즈가 없는 S/M/L 체계 하의는 M·L)
   - 잡화: 재고 있는 아무 사이즈나
3. 이랜드몰(SPAO 공식 이랜드몰)과 지마켓 공식 미니샵(ELANDSPAO1)의 상품을 같은 품번
   (SP[A-Z0-9]{8})으로 맞춰, **스파오 공홈 가격보다 더 싼 경우만** 카드에 보조 링크로 단다.
4. 전일 최종 스냅샷(prev_day_snapshot.json)과 비교해 *특이사항
   (신규 40%↑ 진입 / 추가 가격 인하 / 품절·내려감)을 계산한다.
5. data.json 저장.
   - 11:10 KST 실행: data.json만 갱신 (prev_day_snapshot.json은 그대로 = 전일 최종)
   - 19:00 KST 최종 실행(--finalize-day): data.json 갱신 + prev_day_snapshot.json 갱신

사용
----
    python3 scrape.py                # 11:10 KST 용 (비최종)
    python3 scrape.py --finalize-day # 19:00 KST 용 (전일 최종 스냅샷 갱신)
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as cr
from PIL import Image

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
KST = ZoneInfo("Asia/Seoul")
OUT_DIR = Path(__file__).resolve().parent

SPAO_BASE = "https://www.spao.com"
SALE_API = (
    f"{SPAO_BASE}/api/item/sale?size=100&dispLctgNo=2605000008&sort=40&page={{page}}"
)
OPTIONS_API = f"{SPAO_BASE}/api/i/items/{{item_no}}/lowervends/{{lower_vend_no}}/options"
ITEM_PAGE = f"{SPAO_BASE}/i/item?itemNo={{item_no}}&lowerVendNo={{lower_vend_no}}"
IMG_BASE = "https://spao-item.elandrs.com/"

MIN_SALE_RATE = 40          # 수집·포함·구간 필터 기준(즉시할인율)
SALE_MAX_PAGES = 15
CATS = ["아우터", "니트", "상의", "하의", "잡화"]
GENDER_KR = {"MEN": "남성", "UNISEX": "공용", "WOMEN": "여성"}

THUMB_SIZE = 160
THUMB_QUALITY = 76
THUMB_WORKERS = 4

STOCK_WORKERS = 6           # 스파오 옵션 API 동시 요청 수
META_WORKERS = 6            # 상품 페이지(JSON-LD) 동시 요청 수
CACHE_TTL = 1800            # 30분 내 로컬 캐시 재사용

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
JSON_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9",
}
HTML_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9",
}

# 이랜드몰 스파오 공식몰 (MEN · WOMEN 카테고리)
ELAND_HOME = "https://spao.elandmall.co.kr"
ELAND_CATS = [("MEN", "1711332978"), ("WOMEN", "1711333016")]
ELAND_MAX_PAGES = 40
ELAND_DELAY = 0.45

# 지마켓 공식 미니샵 ELANDSPAO1
GMARKET_LIST_URL = (
    "https://minishop.gmarket.co.kr/ELANDSPAO1/List?DisplayType=None&SortType=MostPopular"
    "&CategoryType=General&Page={page}&PageSize=60&IsOversea=False&IsDeliveryFee="
    "&IsGmarketBest=False&IsGmileage=False&IsDiscount=False&IsGstamp=False&IsBookCash=False"
    "&DelFee=&TradableYN=&Keyword=&CustCtgrGbn=&CustCtgrNo=&SearchType=&Type=All"
)
GMARKET_MAX_PAGES = 12
GMARKET_DELAY = 0.55

STYLE_CODE_RE = re.compile(r"SP[A-Z0-9]{8}")
KIDS_RE = re.compile(r"키즈|아동|유아|베이비|걸즈|주니어|초등|\bkids\b", re.I)
WOMEN_NAME_RE = re.compile(r"여성|우먼|\bwomen\b", re.I)

LETTER_SIZE_ORDER = [
    "3XS", "XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "5XL",
]
FREE_SIZE_WORDS = ("FREE", "ONESIZE", "NOSIZE", "ONE SIZE")

_tls = threading.local()
_print_lock = threading.Lock()


def log(*a: Any, **kw: Any) -> None:
    with _print_lock:
        print(*a, flush=True, **kw)


# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------
def clean(s: Any) -> str:
    if s is None:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip()


def to_int(v: Any) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def norm_size(s: Any) -> str:
    return re.sub(r"\s+", "", str(s or "")).upper()


def size_sort_key(s: Any) -> Tuple[int, float, str]:
    raw = str(s or "").strip()
    n = norm_size(raw)
    if n in LETTER_SIZE_ORDER:
        return (0, float(LETTER_SIZE_ORDER.index(n)), "")
    if n in ("FREE", "ONESIZE", "NOSIZE"):
        return (0, float(len(LETTER_SIZE_ORDER)), "")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(CM|MM|IN|INCH|인치)?$", raw, re.I)
    if m:
        return (1, float(m.group(1)), (m.group(2) or "").upper())
    return (2, 0.0, n)


def json_session() -> requests.Session:
    s = getattr(_tls, "js", None)
    if s is None:
        s = requests.Session()
        s.headers.update(JSON_HEADERS)
        _tls.js = s
    return s


def html_session() -> requests.Session:
    s = getattr(_tls, "hs", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HTML_HEADERS)
        _tls.hs = s
    return s


def extract_code(name: str) -> str:
    """상품명 끝의 `_SPXXXXXXXX`(현재 품번) 우선, 없으면 첫 품번."""
    s = clean(name)
    m = re.search(r"_\s*(SP[A-Z0-9]{8})\s*$", s)
    if m:
        return m.group(1)
    m = STYLE_CODE_RE.search(s)
    return m.group(0) if m else ""


def extract_codes(name: str) -> List[str]:
    """상품명에서 매칭 후보 품번 목록. 끝 품번을 우선하고, 다른 품번도 함께 후보로 둔다."""
    s = clean(name)
    out: List[str] = []
    m = re.search(r"_\s*(SP[A-Z0-9]{8})\s*$", s)
    if m:
        out.append(m.group(1))
    for c in STYLE_CODE_RE.findall(s):
        if c not in out:
            out.append(c)
    return out


def base_name(name: str) -> str:
    s = clean(name)
    b = re.sub(r"\s*_\s*SP[A-Z0-9]{8}\s*$", "", s).strip()
    return b or s


def clean_color(name: Any) -> str:
    s = clean(name)
    s = re.sub(r"^[\(\[](?:[0-9A-Za-z]{2}|[^\)\]]{1,4})[\)\]]\s*", "", s).strip()
    return s or clean(name)


def sale_rate(org: int, price: int) -> float:
    if org <= 0 or price <= 0 or price >= org:
        return 0.0
    return (org - price) / org * 100.0


def category_bucket(cat1: str, cat2: str, name: str) -> str:
    """화면 필터용 카테고리: 아우터 / 니트 / 상의 / 하의 / 잡화."""
    c1, c2 = (cat1 or "").strip(), (cat2 or "").strip()
    if c1 == "아우터":
        return "아우터"
    if c1 == "팬츠":
        return "하의"
    if c1 == "액세서리":
        return "잡화"
    if "니트" in c1:
        return "니트"
    if c1 in ("셔츠", "티셔츠", "맨투맨/후드", "이너웨어", "홈웨어"):
        if "니트" in c2 or any(k in c2 for k in ("스웨터", "가디건", "카디건")):
            return "니트"
        return "상의"
    # 카테고리 정보가 없을 때만 상품명으로 보조 판별
    nm = name or ""
    if any(k in nm for k in ("니트", "스웨터", "가디건", "카디건", "풀오버")):
        return "니트"
    if any(k in nm for k in ("팬츠", "쇼츠", "슬랙스", "레깅스", "타이즈")):
        return "하의"
    if any(k in nm for k in ("재킷", "자켓", "코트", "점퍼", "패딩", "파카", "블루종", "베스트", "윈드브레이커")):
        return "아우터"
    if any(k in nm for k in ("백팩", "숄더백", "크로스백", "토트백", "더플백", "호보백", "가방",
                             "모자", "볼캡", "햇", "벨트", "양말", "삭스", "장갑", "워머")):
        return "잡화"
    return "상의"


def gender_code(flags: List[str], ld_gender: str, name: str) -> str:
    fl = [str(x) for x in (flags or [])]
    if "우먼" in fl:
        return "WOMEN"
    if "맨" in fl:
        return "MEN"
    if "공용" in fl:
        return "UNISEX"
    g = (ld_gender or "").strip()
    if g in ("맨", "남성"):
        return "MEN"
    if g in ("공용", "남녀공용"):
        return "UNISEX"
    if g in ("우먼", "여성"):
        return "WOMEN"
    if WOMEN_NAME_RE.search(name or ""):
        return "WOMEN"
    if "남성" in (name or ""):
        return "MEN"
    return "UNISEX"


def is_kids(row: Dict[str, Any]) -> bool:
    flags = row.get("itemFlags") or []
    if any("키즈" in str(f) for f in flags):
        return True
    return bool(KIDS_RE.search(row.get("itemName") or ""))


def target_match(bucket: str, sizes: List[str]) -> bool:
    """타깃 사이즈 실재고 여부. sizes 는 재고 있는 사이즈 라벨 목록."""
    keys = [norm_size(s) for s in sizes if norm_size(s)]
    if not keys:
        return False
    if bucket == "잡화":
        return True
    if bucket == "하의":
        numeric = [k for k in keys if re.match(r"^\d+(CM|IN|INCH|인치)?$", k)]
        if numeric:
            # 허리 둘레 cm 표기(74·78·82·86·90…) → 82(32인치) 허용, 32 표기도 허용
            return any(re.match(r"^(32|82)(CM|IN|INCH|인치)?$", k) for k in keys)
        # S/M/L 체계 하의 → M 또는 L
        return any(k in ("M", "L") for k in keys)
    # 상의·아우터·니트 → L 또는 100
    for k in keys:
        if k in ("L", "100", "라지"):
            return True
        if re.match(r"^L\(?100\)?$", k) or re.match(r"^100\(?L\)?$", k):
            return True
    return False


# ---------------------------------------------------------------------------
# 스파오 공홈: 세일 목록 · 상품 메타(JSON-LD) · 옵션 재고
# ---------------------------------------------------------------------------
def fetch_sale_rows() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for page in range(1, SALE_MAX_PAGES + 1):
        url = SALE_API.format(page=page)
        data = None
        for attempt in range(3):
            try:
                r = json_session().get(url, timeout=25)
                if r.status_code == 200:
                    data = r.json()
                    break
            except Exception as e:  # noqa: BLE001
                log(f"  [sale] page {page} err {e!r}"[:160], file=sys.stderr)
            time.sleep(0.8 + attempt * 1.2)
        if not isinstance(data, dict):
            log(f"  [sale] page {page} 실패 — 수집 중단", file=sys.stderr)
            break
        part = data.get("data") or []
        if not isinstance(part, list) or not part:
            break
        rows.extend([x for x in part if isinstance(x, dict)])
        log(f"  sale page {page} +{len(part)} (total {len(rows)})")
        if len(part) < 100:
            break
        time.sleep(0.25)
    return rows


def fetch_item_meta(item_no: str, lower_vend_no: str) -> Optional[Dict[str, str]]:
    """상품 페이지 JSON-LD에서 카테고리·성별·품번을 읽는다."""
    url = ITEM_PAGE.format(item_no=item_no, lower_vend_no=lower_vend_no)
    for attempt in range(3):
        try:
            r = html_session().get(url, timeout=25)
            if r.status_code == 200:
                m = re.search(r'<script type="application/ld\+json">(.*?)</script>', r.text, re.S)
                if m:
                    d = json.loads(m.group(1))
                    graph = d.get("@graph") or [d]
                    node = next(
                        (n for n in graph if isinstance(n, dict) and n.get("@type") != "Organization"),
                        {},
                    )
                    raw_cat = clean(node.get("category") or "")
                    parts = [p.strip() for p in raw_cat.split(",") if p.strip()]
                    if len(parts) >= 2:
                        cat1 = parts[1]
                        cat2 = parts[2] if len(parts) >= 3 else ""
                    elif parts:
                        cat1 = parts[0]
                        cat2 = ""
                    else:
                        cat1, cat2 = "", ""
                    return {
                        "cat1": cat1,
                        "cat2": cat2,
                        "ld_gender": clean(node.get("gender") or ""),
                        "sku": clean(node.get("sku") or ""),
                    }
                return {"cat1": "", "cat2": "", "ld_gender": "", "sku": ""}
            if r.status_code in (404, 410):
                return {"cat1": "", "cat2": "", "ld_gender": "", "sku": ""}
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.7 + attempt * 1.2)
    return None


def _get_options(item_no: str, lower_vend_no: str, color_no: Optional[str] = None) -> Optional[Dict[str, Any]]:
    url = OPTIONS_API.format(item_no=item_no, lower_vend_no=lower_vend_no)
    if color_no:
        url += f"?colorOptionNo={color_no}"
    for attempt in range(3):
        try:
            r = json_session().get(url, timeout=20)
            if r.status_code == 200:
                d = r.json()
                if str(d.get("resultCode")) == "200":
                    return d.get("data") or {}
            elif r.status_code == 429:
                time.sleep(2.0 + attempt * 2.0)
                continue
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5 + attempt * 0.9)
    return None


def collect_option_sizes(item_no: str, lower_vend_no: str) -> Optional[Tuple[List[str], List[Dict[str, Any]]]]:
    """옵션 API → (재고 있는 전체 사이즈 목록, 색상별 {name, sizes}). 실패 시 None."""
    first = _get_options(item_no, lower_vend_no)
    if first is None:
        return None
    otype = str(first.get("optionType") or "").upper()
    union: Dict[str, str] = {}
    colors: List[Dict[str, Any]] = []

    def held_sizes(opts: Any) -> List[str]:
        held: Dict[str, int] = {}
        for o in opts or []:
            if not isinstance(o, dict):
                continue
            nm = clean(o.get("itemOptionName"))
            if not nm:
                continue
            q = to_int(o.get("sellPossQty"))
            if q > 0:
                held[nm] = held.get(nm, 0) + q
        out = sorted(held.keys(), key=size_sort_key)
        for s in out:
            union[norm_size(s)] = s
        return out

    if otype == "SIZE":
        sizes = held_sizes(first.get("options"))
        colors.append({"name": "단일", "sizes": sizes})
    else:
        opts = [o for o in (first.get("options") or []) if isinstance(o, dict)]
        for c in opts:
            cno = str(c.get("itemOptionNo") or "")
            lv2 = str(c.get("lowerVendNo") or lower_vend_no)
            cname = clean_color(c.get("itemOptionName"))
            if not cno:
                continue
            second = _get_options(item_no, lv2, cno)
            if second is None:
                return None
            st = str(second.get("optionType") or "").upper()
            if st == "SIZE":
                sizes = held_sizes(second.get("options"))
            else:
                # 사이즈 옵션이 없는 단품(색상 자체가 단품) — 재고는 색상 옵션의 수량으로 판단
                sizes = []
                if to_int(c.get("sellPossQty")) > 0:
                    for s in ("FREE",):
                        union[s] = s
                    sizes = ["FREE"]
            colors.append({"name": cname, "sizes": sizes})
    union_sizes = sorted(union.values(), key=size_sort_key)
    return union_sizes, colors


# ---------------------------------------------------------------------------
# 이랜드몰 · 지마켓 공식 미니샵 가격 비교
# ---------------------------------------------------------------------------
def _cache_path(cache_dir: Path, key: str) -> Path:
    return cache_dir / f"ext_{key}.json"


def _ext_cache_get(cache_dir: Path, key: str) -> Optional[Dict[str, Any]]:
    p = _cache_path(cache_dir, key)
    try:
        if p.exists() and time.time() - p.stat().st_mtime < CACHE_TTL:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("codes"), dict):
                return d
    except Exception:  # noqa: BLE001
        pass
    return None


def _ext_cache_put(cache_dir: Path, key: str, data: Dict[str, Any]) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _cache_path(cache_dir, key).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _cf_get(s: Any, url: str, tries: int = 3, timeout: int = 25) -> Any:
    for attempt in range(tries):
        try:
            r = s.get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code in (403, 429, 503):
                time.sleep(2.0 + attempt * 2.0)
                continue
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.8 + attempt * 1.2)
    return None


def parse_eland_page(t: str, into: Dict[str, Dict[str, Any]]) -> None:
    rows: Dict[str, Dict[str, Any]] = {}
    for m in re.finditer(r'data-product-cttn="([^"]+)"', t):
        raw = html.unescape(m.group(1))
        parts = raw.split("|^|")
        if len(parts) < 4:
            continue
        no = parts[2].strip()
        nm = clean(parts[1])
        try:
            p = int(re.sub(r"[^\d]", "", parts[3]))
        except (TypeError, ValueError):
            p = 0
        if no and nm:
            rec = rows.setdefault(no, {"itemNo": no, "name": nm})
            rec["name"] = nm
            if p > 0:
                rec.setdefault("price", p)
    for m in re.finditer(
        r'data-item-no="(\d+)"\s+data-sellprice="(\d+)"\s+data-saleprice="(\d+)"\s+data-item-name="([^"]*)"',
        t,
    ):
        no, sp, sa, nm = m.groups()
        rec = rows.setdefault(no, {"itemNo": no, "name": clean(html.unescape(nm))})
        rec["sellprice"] = int(sp)
        rec["saleprice"] = int(sa)
    urls: Dict[str, str] = {}
    for m in re.finditer(r'href="/i/item\?itemNo=(\d+)&(?:amp;)?lowerVendNo=([^"]+)"', t):
        urls[m.group(1)] = m.group(2)
    for no, rec in rows.items():
        eff = rec.get("saleprice") or rec.get("price") or 0
        if eff <= 0:
            continue
        rec["eff"] = int(eff)
        rec["list"] = int(rec.get("sellprice") or 0)
        lv = urls.get(no, "")
        rec["url"] = f"{ELAND_HOME}/i/item?itemNo={no}" + (f"&lowerVendNo={lv}" if lv else "")
        old = into.get(no)
        if old is None or eff < old.get("eff", 0):
            into[no] = rec


def fetch_elandmall(cache_dir: Path) -> Dict[str, Any]:
    """이랜드몰 스파오 공식몰 MEN·WOMEN 카테고리 전체 → 품번별 최저 최종할인가."""
    cached = _ext_cache_get(cache_dir, "elandmall")
    if cached is not None:
        return cached
    s = cr.Session(impersonate="chrome110")
    items: Dict[str, Dict[str, Any]] = {}
    pages_ok = 0
    for label, disp in ELAND_CATS:
        base = f"{ELAND_HOME}/c/ctg?dispCategoryNo={disp}"
        r = _cf_get(s, base)
        if r is None:
            raise RuntimeError(f"elandmall {label} 첫 페이지 실패")
        pages_ok += 1
        tm = re.search(r"total:\s*(\d+),\s*size:\s*(\d+)", r.text)
        total = int(tm.group(1)) if tm else 0
        size = int(tm.group(2)) if tm else 60
        pages = max(1, min(ELAND_MAX_PAGES, (total + size - 1) // size)) if (total and size) else 1
        parse_eland_page(r.text, items)
        log(f"  [이랜드몰] {label} 1/{pages} (total {total})")
        for p in range(2, pages + 1):
            time.sleep(ELAND_DELAY)
            rp = _cf_get(s, f"{base}&page={p}&from={(p - 1) * size}")
            if rp is None:
                log(f"  [이랜드몰] {label} {p}/{pages} 실패 — 건너뜀", file=sys.stderr)
                continue
            pages_ok += 1
            parse_eland_page(rp.text, items)
            if p % 5 == 0:
                log(f"  [이랜드몰] {label} {p}/{pages} (누적 {len(items)}개)")

    codes: Dict[str, Dict[str, Any]] = {}
    for rec in items.values():
        for code in extract_codes(rec.get("name") or ""):
            prev = codes.get(code)
            if prev is None or rec["eff"] < prev["price"]:
                codes[code] = {
                    "name": rec.get("name") or "",
                    "price": rec["eff"],
                    "list": rec.get("list") or 0,
                    "url": rec.get("url") or "",
                    "no": rec.get("itemNo") or "",
                }
    out = {
        "fetched_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "items": len(items),
        "pages": pages_ok,
        "codes": codes,
    }
    _ext_cache_put(cache_dir, "elandmall", out)
    return out


def fetch_gmarket(cache_dir: Path) -> Dict[str, Any]:
    """지마켓 공식 미니샵 ELANDSPAO1 전체 목록 → 품번별 최저 판매가."""
    cached = _ext_cache_get(cache_dir, "gmarket")
    if cached is not None:
        return cached
    s = cr.Session(impersonate="chrome110")
    items: Dict[str, Dict[str, Any]] = {}
    pages_ok = 0
    for page in range(1, GMARKET_MAX_PAGES + 1):
        if page > 1:
            time.sleep(GMARKET_DELAY)
        r = _cf_get(s, GMARKET_LIST_URL.format(page=page))
        if r is None:
            if page == 1:
                raise RuntimeError("gmarket 첫 페이지 실패")
            break
        pages_ok += 1
        soup = BeautifulSoup(r.text, "html.parser")
        lis = soup.select(".prod_list ul.type2 > li")
        if not lis:
            break
        added = 0
        for li in lis:
            a = li.find("a", class_="link__item")
            if not a:
                continue
            m = re.search(r"goodsCode=(\d+)", a.get("href") or "", re.I)
            if not m:
                continue
            gcode = m.group(1)
            nm_el = li.select_one(".text__name")
            nm = clean(nm_el.get_text(" ", strip=True)) if nm_el else ""
            pw = li.select_one(".box__price .text__value")
            price = to_int(re.sub(r"[^\d]", "", pw.get_text())) if pw else 0
            ow = li.select_one(".box__price-original .text__value")
            orig = to_int(re.sub(r"[^\d]", "", ow.get_text())) if ow else 0
            if not nm or price <= 0:
                continue
            if gcode not in items:
                added += 1
                items[gcode] = {
                    "goodsCode": gcode,
                    "name": nm,
                    "price": price,
                    "list": orig,
                    "url": f"https://item.gmarket.co.kr/Item?goodsCode={gcode}",
                }
        log(f"  [지마켓] page {page} +{len(lis)} (new {added}, 누적 {len(items)})")
        if len(lis) < 60:
            break

    codes: Dict[str, Dict[str, Any]] = {}
    for rec in items.values():
        for code in extract_codes(rec.get("name") or ""):
            prev = codes.get(code)
            if prev is None or rec["price"] < prev["price"]:
                codes[code] = {
                    "name": rec.get("name") or "",
                    "price": rec["price"],
                    "list": rec.get("list") or 0,
                    "url": rec.get("url") or "",
                    "no": rec.get("goodsCode") or "",
                }
    out = {
        "fetched_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "items": len(items),
        "pages": pages_ok,
        "codes": codes,
    }
    _ext_cache_put(cache_dir, "gmarket", out)
    return out


def attach_external(rows: List[Dict[str, Any]], eland: Optional[Dict[str, Any]],
                    gmarket: Optional[Dict[str, Any]]) -> Tuple[int, int, int, int]:
    """행마다 더 싼 외부몰 링크만 행['ext']에 붙인다. (eland_matched, eland_cheaper, gm_matched, gm_cheaper)"""
    ecodes = (eland or {}).get("codes") or {}
    gcodes = (gmarket or {}).get("codes") or {}
    em = ec = gm = gc = 0
    for r in rows:
        code = r.get("code") or ""
        ext: Dict[str, Any] = {}
        if code and code in ecodes:
            em += 1
            e = ecodes[code]
            if e.get("price") and e["price"] < r["price"]:
                ec += 1
                ext["eland"] = {
                    "name": "이랜드몰",
                    "price": int(e["price"]),
                    "list": int(e.get("list") or 0),
                    "url": e.get("url") or "",
                    "item": e.get("name") or "",
                }
        if code and code in gcodes:
            gm += 1
            g = gcodes[code]
            if g.get("price") and g["price"] < r["price"]:
                gc += 1
                ext["gmarket"] = {
                    "name": "지마켓",
                    "price": int(g["price"]),
                    "list": int(g.get("list") or 0),
                    "url": g.get("url") or "",
                    "item": g.get("name") or "",
                }
        if ext:
            r["ext_prices"] = ext
    return em, ec, gm, gc


# ---------------------------------------------------------------------------
# 썸네일
# ---------------------------------------------------------------------------
def make_thumb(raw: bytes) -> Optional[bytes]:
    try:
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        w, h = im.size
        side = min(w, h)
        if side > 0 and w != h:
            # 카드 썸네일(정사각형, object-fit: cover)과 같은 가운데 정사각형 크롭 → 160×160
            im = im.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side))
        im = im.resize((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=THUMB_QUALITY, optimize=True)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def fetch_image(url: str, tries: int = 3, timeout: int = 25) -> Optional[bytes]:
    for attempt in range(tries):
        try:
            r = json_session().get(url, timeout=timeout, headers={"Accept": "image/*,*/*;q=0.8"})
            if r.status_code == 200 and len(r.content) > 300:
                return r.content
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.6 + attempt * 1.0)
    return None


def ensure_thumbs(entries: List[Tuple[str, str]], out_dir: Path, label: str) -> None:
    tdir = out_dir / "thumbs"
    tdir.mkdir(parents=True, exist_ok=True)
    todo: List[Tuple[str, str]] = []
    seen = set()
    for key, url in entries:
        if not key or not url or key in seen:
            continue
        seen.add(key)
        p = tdir / f"{key}.jpg"
        if p.exists() and p.stat().st_size > 400:
            continue
        todo.append((key, url))
    if not todo:
        log(f"  {label}: 새로 받을 썸네일 없음")
        return
    ok = 0

    def work(item: Tuple[str, str]) -> bool:
        key, url = item
        raw = fetch_image(url)
        if not raw:
            return False
        jpg = make_thumb(raw)
        if not jpg:
            return False
        try:
            (tdir / f"{key}.jpg").write_bytes(jpg)
            return True
        except OSError:
            return False

    with ThreadPoolExecutor(max_workers=THUMB_WORKERS) as ex:
        for res in ex.map(work, todo):
            if res:
                ok += 1
    log(f"  {label}: {ok}/{len(todo)}개 저장")


def prune_thumbs(out_dir: Path, keep: set) -> None:
    tdir = out_dir / "thumbs"
    if not tdir.exists():
        return
    removed = 0
    for f in tdir.glob("*.jpg"):
        if f.stem not in keep:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        log(f"  썸네일 정리: {removed}개 삭제")


# ---------------------------------------------------------------------------
# data.json 페이로드
# ---------------------------------------------------------------------------
def prev_label_from_snapshot(snapshot: Optional[Dict[str, Any]]) -> str:
    if not snapshot:
        return "전일 최종(기준 없음)"
    s = str(snapshot.get("captured_at") or "")
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})", s)
    if not m:
        return "전일 최종"
    return f"전일 최종({m.group(2)}/{m.group(3)} {int(m.group(4)):02d}:{m.group(5)})"


def compute_specials(
    rows: List[Dict[str, Any]],
    prev_goods: Dict[str, Dict[str, Any]],
    sale_map: Dict[str, Dict[str, Any]],
    error_ids: set,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """전일 최종 스냅샷과 비교해 신규 / 추가 가격 인하 / 내려감을 계산한다."""
    new_rows: List[Dict[str, Any]] = []
    drop_rows: List[Dict[str, Any]] = []
    gone_rows: List[Dict[str, Any]] = []

    if not prev_goods:
        return new_rows, drop_rows, gone_rows

    cur_ids = set()
    for r in rows:
        gid = str(r["id"])
        cur_ids.add(gid)
        pg = prev_goods.get(gid)
        if pg and to_int(pg.get("price")) > int(r["price"]):
            oldp = to_int(pg.get("price"))
            r["drop"] = oldp - int(r["price"])
            r["oldPrice"] = oldp
            r["oldSaleRate"] = int(pg.get("saleRate") or 0)
            r["isNew"] = False
            drop_rows.append(r)
        elif pg is None:
            r["drop"] = 0
            r["isNew"] = True
            new_rows.append(r)
        else:
            r["drop"] = 0
            r["isNew"] = False

    for gid, pg in prev_goods.items():
        if gid in cur_ids or gid in error_ids:
            continue
        prev_price = to_int(pg.get("price"))
        rec: Dict[str, Any] = {
            "itemNo": gid,
            "base": pg.get("base", ""),
            "code": pg.get("code", ""),
            "gender": pg.get("gender", ""),
            "cat1": pg.get("cat1", ""),
            "cat2": pg.get("cat2", ""),
            "cat": pg.get("cat", ""),
            "normalPrice": to_int(pg.get("normalPrice")),
            "price": prev_price,
            "saleRate": int(pg.get("saleRate") or 0),
            "thumb": "",
            "ext": pg.get("img", ""),
            "url": pg.get("url", ""),
            "prev_price": prev_price,
            "current_price": None,
            "current_sale_rate": None,
            "gone_reason": "sold_out",
            "reason": "품절·세일 종료",
        }
        cur = sale_map.get(gid)
        if cur is not None:
            cur_price = to_int(cur.get("sellprice"))
            cur_rate = int(round(sale_rate(to_int(cur.get("orgSellprice")), cur_price)))
            if cur_price > 0 and cur_rate < MIN_SALE_RATE:
                rec["gone_reason"] = "sale_ended"
                rec["current_price"] = cur_price
                rec["current_sale_rate"] = cur_rate
                rec["reason"] = "40% 미만"
            else:
                rec["gone_reason"] = "sold_out"
                rec["reason"] = cur.get("_gone_reason") or "보유 사이즈 품절"
        gone_rows.append(rec)

    new_rows.sort(key=lambda r: (-int(r.get("saleRate") or 0), r["price"], r["base"]))
    drop_rows.sort(key=lambda r: (-r["drop"], -int(r.get("saleRate") or 0), r["price"], r["base"]))
    gone_rows.sort(key=lambda g: (-int(g.get("saleRate") or 0), g["price"], g["base"]))
    return new_rows, drop_rows, gone_rows


def make_snapshot(rows: List[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
    now = now.astimezone(KST)
    stamp = f"{now:%Y-%m-%d %H:%M}"
    goods: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        goods[str(r["id"])] = {
            "itemNo": str(r["id"]),
            "base": r["base"],
            "code": r.get("code", ""),
            "gender": r.get("gender", ""),
            "cat1": r.get("cat1", ""),
            "cat2": r.get("cat2", ""),
            "cat": r.get("cat", ""),
            "normalPrice": r["normalPrice"],
            "price": r["price"],
            "saleRate": r["saleRate"],
            "couponPrice": int(r.get("couponPrice") if r.get("couponPrice") is not None else r["price"]),
            "effectiveRate": int(r.get("effectiveRate") if r.get("effectiveRate") is not None else r["saleRate"]),
            "couponApplied": bool(r.get("couponApplied")),
            "sizes": r.get("sizes") or [],
            "img": r.get("ext", ""),
            "url": r.get("url", ""),
        }
    return {
        "captured_at": f"{stamp} (Asia/Seoul)",
        "confirmed_at": f"{stamp} 실행 시 최종 스냅샷으로 확정",
        "source": f"scrape.py 자동 수집 ({stamp}, 재고 보유 {len(goods)}개 상품)",
        "note": "다음 11:10·19:00 실행은 이 스냅샷을 전일 최종 기준으로 사용한다. 19:00 최종 실행(--finalize-day)에서만 갱신된다.",
        "count": len(goods),
        "goods": goods,
    }


# ---------------------------------------------------------------------------
# 특이사항 '추가됨' 시각 (specials_updated_at)
# ---------------------------------------------------------------------------
SPECIAL_ADDED_CATS = ("new", "drops", "ups", "rises", "coupons")


def specials_added_keys(specials: Optional[Dict[str, Any]]) -> set:
    keys = set()
    if not isinstance(specials, dict):
        return keys
    for cat in SPECIAL_ADDED_CATS:
        items = specials.get(cat)
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            ident = None
            for f in ("code", "id", "itemNo", "asin", "no", "goodsNo", "name"):
                if it.get(f) not in (None, ""):
                    ident = str(it.get(f))
                    break
            if ident is not None:
                keys.add(f"{cat}:{ident}")
    return keys


def specials_updated_at_for(
    specials: Dict[str, Any],
    old_data: Optional[Dict[str, Any]],
    prev_label_now: str,
    now: datetime,
) -> str:
    cur = specials_added_keys(specials)
    if not cur:
        return ""
    old = old_data if isinstance(old_data, dict) else {}
    same_cycle = str(old.get("prev_label") or "") == str(prev_label_now or "")
    old_keys = specials_added_keys(old.get("specials")) if same_cycle else set()
    prev_stamp = str(old.get("specials_updated_at") or "").strip() if same_cycle else ""
    stamp = now.astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
    if cur - old_keys:
        return stamp
    return prev_stamp or stamp


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="스파오 40%↑ PWA용 data.json 생성")
    ap.add_argument("--finalize-day", action="store_true",
                    help="19:00 KST 최종 실행용: prev_day_snapshot.json을 이번 수집본으로 갱신")
    ap.add_argument("--out-dir", default=str(OUT_DIR), help="출력 폴더")
    ap.add_argument("--workers", type=int, default=STOCK_WORKERS, help="옵션 확인 동시 요청 수")
    ap.add_argument("--no-ext", action="store_true", help="이랜드몰·지마켓 비교 생략(디버그)")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / ".cache"
    data_path = out_dir / "data.json"
    prev_path = out_dir / "prev_day_snapshot.json"

    now = datetime.now(KST)
    log(f"[{now:%Y-%m-%d %H:%M:%S} KST] 스파오 남성·공용 40%↑ 수집 시작 (finalize={args.finalize_day})")

    prev_snapshot: Optional[Dict[str, Any]] = None
    if prev_path.exists():
        try:
            prev_snapshot = json.loads(prev_path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            log(f"prev_day_snapshot.json 읽기 실패: {e}", file=sys.stderr)
    prev_goods: Dict[str, Dict[str, Any]] = (prev_snapshot or {}).get("goods") or {}

    old_data: Optional[Dict[str, Any]] = None
    if data_path.exists():
        try:
            old_data = json.loads(data_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old_data = None
    old_sizes: Dict[str, List[str]] = {}
    if old_data:
        for r in old_data.get("products") or []:
            if isinstance(r, dict) and r.get("id") is not None:
                old_sizes[str(r["id"])] = list(r.get("sizes") or [])

    # 1) 스파오 공홈 세일 목록 (남성·공용)
    log("1) 스파오 공홈 세일 목록 수집 (dispLctgNo=2605000008)")
    sale_rows = fetch_sale_rows()
    log(f"   세일 목록 {len(sale_rows)}개")
    if len(sale_rows) < 50:
        log("세일 목록이 너무 적어 중단합니다.", file=sys.stderr)
        return 1
    sale_map: Dict[str, Dict[str, Any]] = {str(x.get("itemNo")): x for x in sale_rows if x.get("itemNo")}

    # 2) 40%↑ 남성·공용 후보
    cands: List[Dict[str, Any]] = []
    n_kids = n_women = n_low = 0
    for x in sale_rows:
        item_no = str(x.get("itemNo") or "")
        name = clean(x.get("itemName"))
        if not item_no or not name:
            continue
        if is_kids(x):
            n_kids += 1
            continue
        flags = [str(f) for f in (x.get("itemFlags") or [])]
        if "우먼" in flags:
            n_women += 1
            continue
        org = to_int(x.get("orgSellprice"))
        price = to_int(x.get("sellprice"))
        rate = sale_rate(org, price)
        if rate < MIN_SALE_RATE:
            n_low += 1
            continue
        final_raw = to_int(x.get("finalDcPrice"))
        coupon = final_raw if (final_raw > 0 and final_raw < price) else 0
        img_path = str(x.get("representImagePath") or "").lstrip("/")
        sell_start = clean(x.get("sellStartTs"))
        m_dt = re.match(r"(\d{4}-\d{1,2}-\d{1,2})[ T](\d{1,2}:\d{2})", sell_start)
        sale_date = f"{m_dt.group(1)} {m_dt.group(2)}" if m_dt else ""
        cands.append({
            "id": item_no,
            "itemNo": item_no,
            "lowerVendNo": str(x.get("lowerVendNo") or ""),
            "rawName": name,
            "base": base_name(name),
            "code": extract_code(name),
            "flags": flags,
            "normalPrice": org,
            "price": price,
            "saleRate": int(round(rate)),
            "couponPrice": coupon or price,
            "couponApplied": bool(coupon),
            "couponSave": max(0, price - coupon) if coupon else 0,
            "effectiveRate": int(round(sale_rate(org, coupon or price))) if coupon else int(round(rate)),
            "saving": max(0, org - price),
            "img": (IMG_BASE + img_path) if img_path else "",
            "url": ITEM_PAGE.format(item_no=item_no, lower_vend_no=str(x.get("lowerVendNo") or "")),
            "sale_date": sale_date,
            "sold_out_flag": (
                str(x.get("saleStatus") or "").upper() == "SOLD_OUT"
                or str(x.get("soldOutYn") or "N").upper() == "Y"
                or str(x.get("itemSellPossYn") or "Y").upper() == "N"
            ),
        })
    log(f"   40%↑ 후보 {len(cands)}개 (제외: 키즈 {n_kids} · 여성 {n_women} · 40% 미만 {n_low})")
    if len(cands) < 5:
        log("40%↑ 후보가 너무 적어 중단합니다.", file=sys.stderr)
        return 1

    # 3) 상품 페이지 JSON-LD → 카테고리·성별
    log("2) 상품 메타(카테고리·성별) 확인")

    def meta_work(c: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, str]]]:
        return c["id"], fetch_item_meta(c["itemNo"], c["lowerVendNo"])

    meta_map: Dict[str, Optional[Dict[str, str]]] = {}
    with ThreadPoolExecutor(max_workers=META_WORKERS) as ex:
        for iid, meta in ex.map(meta_work, cands):
            meta_map[iid] = meta
    n_meta_fail = sum(1 for v in meta_map.values() if v is None)
    for c in cands:
        meta = meta_map.get(c["id"]) or {}
        c["cat1"] = meta.get("cat1", "")
        c["cat2"] = meta.get("cat2", "")
        c["cat"] = category_bucket(c["cat1"], c["cat2"], c["base"])
        c["gender"] = gender_code(c["flags"], meta.get("ld_gender", ""), c["base"])
    # 여성으로 확인된 상품은 제외 (남성·공용만)
    n_w2 = 0
    kept_cands = []
    for c in cands:
        if c["gender"] == "WOMEN":
            n_w2 += 1
            continue
        kept_cands.append(c)
    cands = kept_cands
    log(f"   메타 확인 완료: 실패 {n_meta_fail} · 여성 제외 {n_w2} → 후보 {len(cands)}개")

    # 4) 옵션 재고 확인
    log("3) 옵션 재고 확인")

    def opt_work(c: Dict[str, Any]) -> Tuple[str, Optional[Tuple[List[str], List[Dict[str, Any]]]]]:
        return c["id"], collect_option_sizes(c["itemNo"], c["lowerVendNo"])

    opt_map: Dict[str, Optional[Tuple[List[str], List[Dict[str, Any]]]]] = {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for iid, res in ex.map(opt_work, cands):
            opt_map[iid] = res

    error_ids = set()
    fallback = 0
    rows: List[Dict[str, Any]] = []
    for c in cands:
        res = opt_map.get(c["id"])
        if res is None:
            og = old_sizes.get(c["id"])
            if og:
                sizes, colors = og, []
                fallback += 1
            else:
                error_ids.add(c["id"])
                continue
        else:
            sizes, colors = res
        c["sizes"] = sizes
        c["colors"] = colors
        if not target_match(c["cat"], sizes):
            # 왜 빠졌는지(내려감 사유용)
            sale_map[c["id"]]["_gone_reason"] = "품절" if not sizes else "보유 사이즈 품절"
            continue
        rows.append(c)
    log(f"   타깃 사이즈 재고 있음 {len(rows)}개 · 재고 확인 실패 {len(error_ids)}개 (직전 데이터 보완 {fallback}개)")
    if len(rows) < 5:
        log(f"재고 보유 상품이 너무 적어 중단합니다 ({len(rows)}개).", file=sys.stderr)
        return 1

    # 5) 이랜드몰 · 지마켓 비교 (실패해도 스파오 목록은 계속)
    ext_info: Dict[str, Any] = {}
    eland = None
    gmarket = None
    if args.no_ext:
        log("4) 외부몰 비교 생략 (--no-ext)")
    else:
        log("4) 이랜드몰 · 지마켓 공식 미니샵 가격 비교")
        try:
            eland = fetch_elandmall(cache_dir)
            log(f"   이랜드몰 상품 {eland['items']}개 · 품번 {len(eland['codes'])}개")
        except Exception as e:  # noqa: BLE001
            log(f"   이랜드몰 수집 실패(건너뜀): {e}", file=sys.stderr)
            eland = None
        try:
            gmarket = fetch_gmarket(cache_dir)
            log(f"   지마켓 상품 {gmarket['items']}개 · 품번 {len(gmarket['codes'])}개")
        except Exception as e:  # noqa: BLE001
            log(f"   지마켓 수집 실패(건너뜀): {e}", file=sys.stderr)
            gmarket = None
    em, ec, gm, gc = attach_external(rows, eland, gmarket)
    ext_cheaper_rows = sum(1 for r in rows if r.get("ext_prices"))
    log(f"   품번 매칭: 이랜드몰 {em}개(더 쌈 {ec}) · 지마켓 {gm}개(더 쌈 {gc}) · 외부몰 더 싼 카드 {ext_cheaper_rows}개")
    ext_info = {
        "checked_at": f"{now:%Y-%m-%d %H:%M} KST",
        "note": "같은 품번(SP…) 상품만 비교 · 이랜드몰 최종할인가 / 지마켓 판매가가 스파오 공홈 가격보다 싼 경우만 표시합니다.",
        "channels": [
            {"key": "elandmall", "name": "이랜드몰", "ok": eland is not None,
             "items": (eland or {}).get("items", 0), "codes": len((eland or {}).get("codes") or {}),
             "matched": em, "cheaper": ec},
            {"key": "gmarket", "name": "지마켓", "ok": gmarket is not None,
             "items": (gmarket or {}).get("items", 0), "codes": len((gmarket or {}).get("codes") or {}),
             "matched": gm, "cheaper": gc},
        ],
    }

    # 6) 정렬 (할인 시작 최근순 → 할인율 → 가격)
    def row_sort_key(r: Dict[str, Any]) -> Tuple[Any, ...]:
        d = r.get("sale_date") or ""
        return (0 if d else 1,
                "" if not d else _inv_date(d),
                -int(r.get("saleRate") or 0), int(r["price"]), r["id"])

    def _inv_date(d: str) -> str:
        # 내림차순 정렬용: 문자열 비교 뒤집기
        return "".join(chr(0x10FFFF - ord(ch)) for ch in d)

    rows.sort(key=row_sort_key)

    # 7) 특이사항
    new_rows, drop_rows, gone_rows = compute_specials(rows, prev_goods, sale_map, error_ids)
    if gone_rows:
        se = sum(1 for g in gone_rows if g.get("gone_reason") == "sale_ended")
        so = sum(1 for g in gone_rows if g.get("gone_reason") == "sold_out")
        log(f"   내려감 사유: 할인 종료·40% 미만 {se} · 품절 {so}")

    # 8) 썸네일
    log("5) 썸네일 확인")
    ensure_thumbs([(r["id"], r.get("img") or "") for r in rows], out_dir, "썸네일")
    for r in rows:
        p = out_dir / "thumbs" / f"{r['id']}.jpg"
        if not p.exists():
            r["thumb"] = ""
        else:
            r["thumb"] = f"thumbs/{r['id']}.jpg"
    for g in gone_rows:
        p = out_dir / "thumbs" / f"{g['itemNo']}.jpg"
        if p.exists() and p.stat().st_size > 400:
            g["thumb"] = f"thumbs/{g['itemNo']}.jpg"
        else:
            g["thumb"] = ""
    gone_todo = [(g["itemNo"], g.get("ext") or "") for g in gone_rows if not g.get("thumb")]
    if gone_todo:
        ensure_thumbs(gone_todo, out_dir, "내려간 상품 썸네일")
        for g in gone_rows:
            if not g.get("thumb") and (out_dir / "thumbs" / f"{g['itemNo']}.jpg").exists():
                g["thumb"] = f"thumbs/{g['itemNo']}.jpg"

    # 9) 저장
    clean_rows: List[Dict[str, Any]] = []
    for r in rows:
        rec = {
            "id": r["id"],
            "itemNo": r["itemNo"],
            "base": r["base"],
            "code": r["code"],
            "gender": r["gender"],
            "genderLabel": GENDER_KR.get(r["gender"], r["gender"]),
            "cat1": r["cat1"],
            "cat2": r["cat2"],
            "cat": r["cat"],
            "normalPrice": r["normalPrice"],
            "price": r["price"],
            "saleRate": r["saleRate"],
            "couponPrice": r["couponPrice"],
            "couponApplied": r["couponApplied"],
            "couponSave": r["couponSave"],
            "effectiveRate": r["effectiveRate"],
            "saving": r["saving"],
            "thumb": r.get("thumb", ""),
            "ext": r.get("img", ""),
            "url": r["url"],
            "sizes": r.get("sizes") or [],
            "colors": r.get("colors") or [],
            "sale_date": r.get("sale_date") or "",
            "isNew": bool(r.get("isNew")),
            "drop": int(r.get("drop") or 0),
            "oldPrice": r.get("oldPrice"),
            "oldSaleRate": r.get("oldSaleRate"),
            "search": " ".join([
                r["base"], r["code"], r["cat1"], r["cat2"], GENDER_KR.get(r["gender"], ""),
                " ".join(c.get("name", "") for c in (r.get("colors") or [])),
            ]).lower(),
        }
        if r.get("ext_prices"):
            rec["ext_prices"] = r["ext_prices"]
        clean_rows.append(rec)

    def slim_special(r: Dict[str, Any]) -> Dict[str, Any]:
        out = {
            "id": r["id"], "itemNo": r["itemNo"], "base": r["base"], "code": r["code"],
            "gender": r["gender"], "genderLabel": GENDER_KR.get(r["gender"], r["gender"]),
            "cat1": r["cat1"], "cat2": r["cat2"], "cat": r["cat"],
            "normalPrice": r["normalPrice"], "price": r["price"], "saleRate": r["saleRate"],
            "couponPrice": r["couponPrice"], "couponApplied": r["couponApplied"],
            "couponSave": r["couponSave"], "effectiveRate": r["effectiveRate"],
            "saving": r["saving"], "thumb": r.get("thumb", ""), "ext": r.get("img", ""),
            "url": r["url"], "sizes": r.get("sizes") or [],
            "sale_date": r.get("sale_date") or "",
            "search": r.get("search") or "",
        }
        if r.get("oldPrice") is not None:
            out["oldPrice"] = r["oldPrice"]
            out["oldSaleRate"] = r.get("oldSaleRate")
        if r.get("ext_prices"):
            out["ext_prices"] = r["ext_prices"]
        return out

    sp_new = [slim_special(r) for r in new_rows]
    sp_drops = [slim_special(r) for r in drop_rows]
    sp_gone = sorted(gone_rows, key=lambda g: (g.get("base") or ""))

    counts = {
        "rows": len(clean_rows),
        "ge40": len(clean_rows),
        "ge50": sum(1 for r in clean_rows if r["saleRate"] >= 50),
        "ge60": sum(1 for r in clean_rows if r["saleRate"] >= 60),
        "men": sum(1 for r in clean_rows if r["gender"] == "MEN"),
        "unisex": sum(1 for r in clean_rows if r["gender"] == "UNISEX"),
        "couponApplied": sum(1 for r in clean_rows if r.get("couponApplied")),
        "couponNotApplied": sum(1 for r in clean_rows if not r.get("couponApplied")),
        "cats": {c: sum(1 for r in clean_rows if r["cat"] == c) for c in CATS},
        "extElandMatched": em, "extElandCheaper": ec,
        "extGmarketMatched": gm, "extGmarketCheaper": gc,
        "extCheaperRows": ext_cheaper_rows,
        "new": len(sp_new), "drops": len(sp_drops), "gone": len(sp_gone),
        "goneSaleEnded": sum(1 for g in sp_gone if g.get("gone_reason") == "sale_ended"),
        "goneSoldOut": sum(1 for g in sp_gone if g.get("gone_reason") == "sold_out"),
        "candidates": len(cands),
        "stockErrors": len(error_ids),
        "fallback": fallback,
    }
    prev_label = prev_label_from_snapshot(prev_snapshot)
    payload = {
        "schema": 2,
        "generated_at": f"{now:%Y-%m-%d %H:%M} KST",
        "generated_at_iso": now.isoformat(timespec="seconds"),
        "date": f"{now:%Y-%m-%d}",
        "weekday": "월화수목금토일"[now.weekday()],
        "slot": "11:10" if now.hour < 16 else "19:00",
        "finalized": bool(args.finalize_day),
        "prev_captured_at": (prev_snapshot or {}).get("captured_at", ""),
        "prev_label": prev_label,
        "prev_count": len(prev_goods),
        "specials_updated_at": specials_updated_at_for(
            {"new": sp_new, "drops": sp_drops, "gone": sp_gone}, old_data, prev_label, now),
        "external": ext_info,
        "counts": counts,
        "specials": {"new": sp_new, "drops": sp_drops, "gone": sp_gone},
        "products": clean_rows,
    }
    data_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(
        "data.json 저장: "
        f"카드 {counts['rows']}개 (50%↑ {counts['ge50']} · 60%↑ {counts['ge60']}) · "
        f"남성 {counts['men']} · 공용 {counts['unisex']} · 카테고리 {counts['cats']} · "
        f"외부몰 더 쌈 {counts['extCheaperRows']} (이랜드몰 {ec} · 지마켓 {gc}) | "
        f"특이사항 신규 {counts['new']} · 인하 {counts['drops']} · 내려감 {counts['gone']}"
    )

    if args.finalize_day:
        snap = make_snapshot(clean_rows, now)
        prev_path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"prev_day_snapshot.json 갱신: {snap['captured_at']} ({snap['count']}개 상품)")
    else:
        log(f"비최종 실행: prev_day_snapshot.json 유지 ({(prev_snapshot or {}).get('captured_at', '없음')})")

    if len(clean_rows) >= 30:
        keep = {r["id"] for r in clean_rows} | {g["itemNo"] for g in sp_gone}
        prune_thumbs(out_dir, keep)

    log("완료.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
