#!/usr/bin/env python3
"""
청약 레이더 수집기
- 출처: 한국부동산원 '청약홈 분양정보 조회 서비스' (공공데이터포털 15098547)
  APT 분양 / 무순위·잔여세대 / 임의공급 공고 + 주택형별 분양가
- 결과:
  data/cheongyak.json         페이지(cheongyak.html)가 읽는 정리본
  data/cheongyak_digest.json  카카오톡 '나에게 보내기'용 200자 요약
  data/cheongyak_fields.json  API가 실제로 돌려준 항목 이름(점검용)
- 실행: DATA_GO_KR_KEY=<일반 인증키(Decoding)> python tools/cheongyak_collect.py
"""
import datetime as dt
import json
import os
import re
import sys
import time

import requests

# ───────────────────────── 설정 (여기만 고치면 됨) ─────────────────────────
REGIONS = ["서울", "경기", "인천"]      # 모을 시도 (청약홈 공급지역명 기준)
DAYS_BACK = 365                         # 모집공고일 기준 몇 일 전까지 보관할지 (분양가 통계용)
PAGE_URL = os.environ.get(
    "PAGE_URL", "https://cswani0512-ai.github.io/sangga-map/cheongyak.html"
)
DIGEST_MAX = 200                        # 카카오톡 나에게 보내기 1건 최대 글자 수
# ───────────────────────────────────────────────────────────────────────

KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if "%" in KEY:  # Encoding 키를 넣어도 동작하도록 Decoding 형태로 되돌림
    from urllib.parse import unquote
    KEY = unquote(KEY)
BASE = os.environ.get(
    "APPLYHOME_BASE", "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1"
).rstrip("/")
OUT_DIR = os.environ.get("OUT_DIR", "data")
KST = dt.timezone(dt.timedelta(hours=9))
TODAY = os.environ.get("TODAY_OVERRIDE") or dt.datetime.now(KST).strftime("%Y-%m-%d")

KINDS = {
    "APT": {
        "label": "APT",
        "detail": ["getAPTLttotPblancDetail"],
        "model": ["getAPTLttotPblancMdl"],
    },
    "REMNDR": {
        "label": "무순위·잔여",
        "detail": ["getRemndrLttotPblancDetail"],
        "model": ["getRemndrLttotPblancMdl"],
    },
    "OPT": {
        "label": "임의공급",
        "detail": ["getOPTLttotPblancDetail", "getOptLttotPblancDetail"],
        "model": ["getOPTLttotPblancMdl", "getOptLttotPblancMdl"],
    },
}

APT_SCHED = [
    ("spsply", "특별공급", "SPSPLY_RCEPT_BGNDE", "SPSPLY_RCEPT_ENDDE"),
    ("r1_local", "1순위 해당지역", "GNRL_RNK1_CRSPAREA_RCPTDE", "GNRL_RNK1_CRSPAREA_ENDDE"),
    ("r1_gg", "1순위 기타경기", "GNRL_RNK1_ETC_GG_RCPTDE", "GNRL_RNK1_ETC_GG_ENDDE"),
    ("r1_etc", "1순위 기타지역", "GNRL_RNK1_ETC_AREA_RCPTDE", "GNRL_RNK1_ETC_AREA_ENDDE"),
    ("r2_local", "2순위 해당지역", "GNRL_RNK2_CRSPAREA_RCPTDE", "GNRL_RNK2_CRSPAREA_ENDDE"),
    ("r2_gg", "2순위 기타경기", "GNRL_RNK2_ETC_GG_RCPTDE", "GNRL_RNK2_ETC_GG_ENDDE"),
    ("r2_etc", "2순위 기타지역", "GNRL_RNK2_ETC_AREA_RCPTDE", "GNRL_RNK2_ETC_AREA_ENDDE"),
]
ETC_SCHED = [
    ("spsply", "특별공급", "SPSPLY_RCEPT_BGNDE", "SPSPLY_RCEPT_ENDDE"),
    ("general", "일반공급", "GNRL_RCEPT_BGNDE", "GNRL_RCEPT_ENDDE"),
]
TAIL_SCHED = [
    ("winner", "당첨자 발표", "PRZWNER_PRESNATN_DE", None),
    ("contract", "계약", "CNTRCT_CNCLS_BGNDE", "CNTRCT_CNCLS_ENDDE"),
]

# 주택형별 특별공급 세대수 항목 → 표시 이름 (모르는 *_HSHLDCO 항목도 그대로 담음)
SP_FIELDS = {
    "MNYCH_HSHLDCO": "다자녀",
    "NWWDS_HSHLDCO": "신혼부부",
    "LFE_FRST_HSHLDCO": "생애최초",
    "OLD_PARNTS_SUPORT_HSHLDCO": "노부모",
    "INSTT_RECOMEND_HSHLDCO": "기관추천",
    "NWBB_HSHLDCO": "신생아",
    "YGMN_HSHLDCO": "청년",
    "TRANSR_INSTT_ENFSN_HSHLDCO": "이전기관",
    "ETC_HSHLDCO": "기타",
}
NOT_SP = {"SUPLY_HSHLDCO", "SPSPLY_HSHLDCO", "TOT_SUPLY_HSHLDCO"}

SIDO_PREFIX = [
    ("서울", "서울"), ("경기", "경기"), ("인천", "인천"), ("부산", "부산"), ("대구", "대구"),
    ("광주", "광주"), ("대전", "대전"), ("울산", "울산"), ("세종", "세종"), ("강원", "강원"),
    ("충청북", "충북"), ("충북", "충북"), ("충청남", "충남"), ("충남", "충남"),
    ("전라북", "전북"), ("전북", "전북"), ("전라남", "전남"), ("전남", "전남"),
    ("경상북", "경북"), ("경북", "경북"), ("경상남", "경남"), ("경남", "경남"), ("제주", "제주"),
]

SESSION = requests.Session()
FIELDS_SEEN = {}


class ApiError(Exception):
    pass


# ───────────────────────── API 호출 ─────────────────────────
def call(op, params):
    url = f"{BASE}/{op}"
    query = {"page": 1, "perPage": 500, "serviceKey": KEY}
    query.update(params)
    last = ""
    for attempt in range(4):
        try:
            r = SESSION.get(url, params=query, timeout=40)
        except requests.RequestException as e:
            last = f"연결 실패: {e}"
            time.sleep(2 + attempt * 3)
            continue
        if r.status_code == 200:
            try:
                data = r.json()
            except ValueError:
                raise ApiError(f"{op}: JSON이 아닌 응답 — {r.text[:200]}")
            rows = data.get("data") or []
            if rows:
                seen = FIELDS_SEEN.setdefault(op, {"keys": set(), "sample": rows[0]})
                for row in rows:
                    seen["keys"].update(row.keys())
            return data
        last = f"HTTP {r.status_code} — {r.text[:200]}"
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 + attempt * 3)
            continue
        break
    raise ApiError(f"{op}: {last}")


def call_any(ops, params):
    """오퍼레이션 이름 후보를 차례로 시도"""
    err = None
    for op in ops:
        try:
            return op, call(op, params)
        except ApiError as e:
            err = e
    raise err


def fetch_all(op, params, max_pages=80):
    rows, page = [], 1
    while page <= max_pages:
        data = call(op, dict(params, page=page))
        got = data.get("data") or []
        rows.extend(got)
        total = int(data.get("matchCount") or data.get("totalCount") or 0)
        if not got or len(rows) >= total:
            break
        page += 1
        time.sleep(0.1)
    return rows


# ───────────────────────── 정리 도우미 ─────────────────────────
def g(row, *keys, default=None):
    for k in keys:
        v = row.get(k)
        if v is None:
            continue
        if isinstance(v, str):
            v = v.strip()
            if not v:
                continue
        return v
    return default


def to_date(v):
    if not v:
        return None
    s = re.sub(r"[^0-9]", "", str(v))[:8]
    if len(s) == 8 and s[:2] in ("19", "20"):
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return None


def to_num(v):
    if v is None:
        return None
    s = re.sub(r"[^0-9.\-]", "", str(v))
    if s in ("", "-", ".", "-."):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def yn(v):
    return str(v or "").strip().upper() in ("Y", "1", "TRUE", "예")


def sido_of(row, addr):
    nm = g(row, "SUBSCRPT_AREA_CODE_NM") or ""
    for src in (nm, addr or ""):
        for pre, short in SIDO_PREFIX:
            if src.startswith(pre):
                return short
    return nm or None


def sigungu_of(addr):
    t = (addr or "").split()
    if len(t) < 2:
        return None
    a = t[1]
    if a.endswith("시") and len(t) > 2 and t[2].endswith("구"):
        return f"{a} {t[2]}"
    if a.endswith(("구", "군", "시")):
        return a
    return None


def excl_from_type(ty):
    m = re.match(r"\s*0*(\d+(?:\.\d+)?)", str(ty or ""))
    return float(m.group(1)) if m else None


def build_sched(row, kind):
    spec = APT_SCHED if kind == "APT" else ETC_SCHED
    out = []
    for k, label, b, e in spec + TAIL_SCHED:
        start = to_date(g(row, b))
        if not start:
            continue
        end = to_date(g(row, e)) if e else None
        out.append({"k": k, "label": label, "from": start, "to": end or start})
    # 세부 일정이 없고 전체 접수기간만 있는 경우
    if not any(s["k"] not in ("winner", "contract") for s in out):
        start = to_date(g(row, "RCEPT_BGNDE", "SUBSCRPT_RCEPT_BGNDE"))
        if start:
            end = to_date(g(row, "RCEPT_ENDDE", "SUBSCRPT_RCEPT_ENDDE")) or start
            out.insert(0, {"k": "rcept", "label": "청약 접수", "from": start, "to": end})
    return out


def norm_notice(row, kind):
    hm = str(g(row, "HOUSE_MANAGE_NO", default=""))
    pb = str(g(row, "PBLANC_NO", default=hm))
    addr = g(row, "HSSPLY_ADRES", default="")
    secd_nm = g(row, "HOUSE_SECD_NM", default="")
    dtl_nm = g(row, "HOUSE_DTL_SECD_NM", default="")
    if kind == "APT":
        kind_nm = f"APT {dtl_nm}".strip() if dtl_nm else (secd_nm or "APT")
    elif kind == "REMNDR":
        kind_nm = secd_nm or "무순위·잔여세대"
    else:
        kind_nm = secd_nm or "임의공급"
    return {
        "id": f"{kind}-{hm}-{pb}",
        "kind": kind,
        "kind_nm": kind_nm,
        "hm": hm,
        "pb": pb,
        "name": g(row, "HOUSE_NM", default="(이름 없음)"),
        "addr": addr,
        "sido": sido_of(row, addr),
        "sigungu": sigungu_of(addr),
        "dtl": dtl_nm or None,                    # 민영 / 국민
        "rent": g(row, "RENT_SECD_NM"),           # 분양주택 / 분양전환 가능임대 …
        "total_units": to_num(g(row, "TOT_SUPLY_HSHLDCO")),
        "announce": to_date(g(row, "RCRIT_PBLANC_DE")),
        "move_in": g(row, "MVN_PREARNGE_YM"),
        "builder": g(row, "CNSTRCT_ENTRPS_NM"),
        "developer": g(row, "BSNS_MBY_NM"),
        "tel": g(row, "MDHS_TELNO"),
        "url": g(row, "PBLANC_URL"),
        "homepage": g(row, "HMPG_ADRES"),
        "flags": {
            "speculative": yn(g(row, "SPECLT_RDN_EARTH_AT")),   # 투기과열지구
            "adjusted": yn(g(row, "MDAT_TRGET_AREA_SECD")),     # 조정대상지역
            "price_cap": yn(g(row, "PARCPRC_ULS_AT")),          # 분양가상한제
            "redevelop": yn(g(row, "IMPRMN_BSNS_AT")),          # 정비사업
            "public_land": yn(g(row, "PUBLIC_HOUSE_EARTH_AT")), # 공공주택지구
            "large_site": yn(g(row, "LRSCL_BLDLND_AT")),        # 대규모 택지개발지구
            "metro_public": yn(g(row, "NPLN_PRVOPR_PUBLIC_HOUSE_AT")),
        },
        "sched": build_sched(row, kind),
        "models": [],
    }


def norm_model(row):
    ty = g(row, "HOUSE_TY", "TP", default="")
    excl = to_num(g(row, "EXCLUSE_AR")) or excl_from_type(ty)
    sp = {}
    for k, v in row.items():
        if not k.endswith("_HSHLDCO") or k in NOT_SP:
            continue
        n = to_num(v)
        if n:
            sp[SP_FIELDS.get(k, k)] = n
    general = to_num(g(row, "SUPLY_HSHLDCO"))
    special = to_num(g(row, "SPSPLY_HSHLDCO"))
    if special is None and sp:
        special = sum(sp.values())
    return {
        "no": g(row, "MODEL_NO"),
        "ty": str(ty),
        "excl": round(excl, 2) if excl else None,
        "supply_area": to_num(g(row, "SUPLY_AR")),
        "general": general,
        "special": special,
        "sp": sp,
        "price": to_num(g(row, "LTTOT_TOP_AMOUNT", "SUPLY_AMOUNT")),  # 만원 (분양 최고금액)
    }


# ───────────────────────── 수집 ─────────────────────────
def detect_date_cond(ops):
    """모집공고일 형식(YYYY-MM-DD / YYYYMMDD)을 보고 기간 조건을 만든다"""
    op, data = call_any(ops, {"perPage": 1})
    rows = data.get("data") or []
    raw = str(rows[0].get("RCRIT_PBLANC_DE", "")) if rows else ""
    since = (dt.date.fromisoformat(TODAY) - dt.timedelta(days=DAYS_BACK)).isoformat()
    if re.fullmatch(r"\d{8}", raw):
        since = since.replace("-", "")
    return op, since


def collect_kind(kind, conf, prev_models):
    op, since = detect_date_cond(conf["detail"])
    rows = []
    try:
        rows = fetch_all(op, {"cond[RCRIT_PBLANC_DE::GTE]": since})
    except ApiError as e:
        print(f"  기간 조건 조회 실패 → 전체 조회로 재시도 ({e})")
    if not rows:
        rows = fetch_all(op, {})
    since_iso = to_date(since)
    notices = []
    for row in rows:
        n = norm_notice(row, kind)
        if n["sido"] not in REGIONS:
            continue
        if n["announce"] and n["announce"] < since_iso:
            continue
        notices.append(n)
    print(f"  {conf['label']}: 공고 {len(rows)}건 중 {'·'.join(REGIONS)} {len(notices)}건")

    model_op = None
    fetched = 0
    for n in notices:
        cached = prev_models.get(n["id"])
        if cached:
            n["models"] = cached
            continue
        try:
            if model_op:
                data = call(model_op, {"cond[HOUSE_MANAGE_NO::EQ]": n["hm"], "perPage": 200})
            else:
                model_op, data = call_any(conf["model"], {"cond[HOUSE_MANAGE_NO::EQ]": n["hm"], "perPage": 200})
        except ApiError as e:
            print(f"  주택형 조회 실패 {n['name']}: {e}")
            continue
        models = [
            norm_model(r) for r in (data.get("data") or [])
            if str(r.get("PBLANC_NO", n["pb"])) == n["pb"]
        ]
        models.sort(key=lambda m: (m["excl"] or 0, m["ty"]))
        n["models"] = models
        fetched += 1
        time.sleep(0.05)
    print(f"  {conf['label']}: 주택형 새로 조회 {fetched}건")
    return notices


# ───────────────────────── 카톡 요약 ─────────────────────────
SHORT = {
    "spsply": "특공", "r1_local": "1순위", "r1_gg": "1순위", "r1_etc": "1순위",
    "r2_local": "2순위", "r2_gg": "2순위", "r2_etc": "2순위", "rcept": "접수",
}
WEEKDAY = "월화수목금토일"


def short_name(name, n=10):
    name = re.sub(r"\s+", "", name or "")
    return name if len(name) <= n else name[: n - 1] + "…"


def place(n):
    sg = (n.get("sigungu") or "").split()
    return sg[-1] if sg else (n.get("sido") or "")


def recept_label(n, s):
    if s["k"] == "general":
        return "무순위" if n["kind"] == "REMNDR" else "임의공급"
    return SHORT.get(s["k"], s["label"])


def active_on(n, day):
    labels = []
    for s in n["sched"]:
        if s["k"] in ("winner", "contract"):
            continue
        if s["from"] <= day <= s["to"]:
            lab = recept_label(n, s)
            if lab not in labels:
                labels.append(lab)
    return labels


def item(n, labels=None):
    lab = "·".join(labels) if labels else ""
    return f"{short_name(n['name'])}({place(n)}){(' ' + lab) if lab else ''}"


def build_digest(notices, prev_exists):
    today = dt.date.fromisoformat(TODAY)
    tomorrow = (today + dt.timedelta(days=1)).isoformat()
    t = today.isoformat()

    today_items = [item(n, active_on(n, t)) for n in notices if active_on(n, t)]
    tmr_items = [item(n, active_on(n, tomorrow)) for n in notices if active_on(n, tomorrow)]
    new_items = [item(n, [n["kind_nm"].replace("APT ", "")]) for n in notices
                 if prev_exists and n.get("first_seen") == t]
    win_items = [item(n) for n in notices
                 if any(s["k"] == "winner" and s["from"] == t for s in n["sched"])]
    week_line = None
    if today.weekday() == 0:
        days = [(today + dt.timedelta(days=i)).isoformat() for i in range(7)]
        cnt = sum(1 for n in notices if any(active_on(n, d) for d in days))
        if cnt:
            week_line = f"이번 주 접수 {cnt}곳"

    sections = [("오늘 접수", today_items), ("내일 접수", tmr_items),
                ("신규 공고", new_items), ("오늘 발표", win_items)]
    has_news = any(items for _, items in sections) or bool(week_line)
    head = f"[청약 {today.month}/{today.day}({WEEKDAY[today.weekday()]})]"

    def render(limit, drop_url=False, drop=0):
        lines = [head]
        secs = sections[: len(sections) - drop] if drop else sections
        for title, items in secs:
            if not items:
                continue
            shown = items[:limit]
            more = len(items) - len(shown)
            lines.append(f"{title}: " + ", ".join(shown) + (f" 외{more}" if more else ""))
        if week_line and not drop:
            lines.append(week_line)
        if not drop_url:
            lines.append(PAGE_URL.replace("https://", ""))
        return "\n".join(lines)

    text = None
    for drop in range(0, len(sections)):
        for drop_url in (False, True):
            for limit in (3, 2, 1):
                cand = render(limit, drop_url, drop)
                if len(cand) <= DIGEST_MAX:
                    text = cand
                    break
            if text:
                break
        if text:
            break
    if text is None:
        text = render(1, True, len(sections) - 1)[:DIGEST_MAX]
    return {
        "date": t,
        "generated_at": dt.datetime.now(KST).isoformat(timespec="seconds"),
        "has_news": has_news,
        "text": text if has_news else "",
        "length": len(text) if has_news else 0,
    }


# ───────────────────────── 메인 ─────────────────────────
def load_prev(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def main():
    if not KEY:
        sys.exit("DATA_GO_KR_KEY(공공데이터포털 일반 인증키 Decoding)가 없습니다. "
                 "저장소 Settings → Secrets and variables → Actions에 등록하세요.")
    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, "cheongyak.json")
    prev = load_prev(out_path)
    prev_by_id = {n["id"]: n for n in (prev or {}).get("notices", [])}
    prev_models = {i: n["models"] for i, n in prev_by_id.items() if n.get("models")}

    notices, status = [], {}
    for kind, conf in KINDS.items():
        print(f"[{conf['label']}] 수집")
        try:
            got = collect_kind(kind, conf, prev_models)
            status[kind] = {"ok": True, "count": len(got)}
            notices.extend(got)
        except ApiError as e:
            print(f"  실패: {e}")
            kept = [n for n in prev_by_id.values() if n["kind"] == kind]
            status[kind] = {"ok": False, "error": str(e)[:300], "kept_previous": len(kept)}
            notices.extend(kept)

    if not any(s["ok"] for s in status.values()):
        msg = " / ".join(f"{k}: {s.get('error')}" for k, s in status.items())
        sys.exit(f"모든 API 호출 실패 — 키 승인(활용신청) 상태를 확인하세요.\n{msg}")

    for n in notices:
        old = prev_by_id.get(n["id"])
        if old and old.get("first_seen"):
            n["first_seen"] = old["first_seen"]
        elif prev:
            n["first_seen"] = TODAY
        else:
            n["first_seen"] = n.get("announce") or TODAY

    notices.sort(key=lambda n: (n.get("announce") or "", n["id"]), reverse=True)
    result = {
        "generated_at": dt.datetime.now(KST).isoformat(timespec="seconds"),
        "today": TODAY,
        "regions": REGIONS,
        "days_back": DAYS_BACK,
        "status": status,
        "source": "한국부동산원 청약홈 분양정보 조회 서비스(공공데이터포털)",
        "notices": notices,
    }
    write_json(out_path, result)

    digest = build_digest(notices, prev is not None)
    write_json(os.path.join(OUT_DIR, "cheongyak_digest.json"), digest)

    fields = {op: {"keys": sorted(v["keys"]), "sample": v["sample"]} for op, v in FIELDS_SEEN.items()}
    write_json(os.path.join(OUT_DIR, "cheongyak_fields.json"), fields)

    print(f"완료: 공고 {len(notices)}건 저장, 요약 {digest['length']}자")
    if digest["has_news"]:
        print("─ 카톡 요약 ─\n" + digest["text"])


if __name__ == "__main__":
    main()
