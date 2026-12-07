"""ログと時刻表から、便ごとの 1 分の判定・km ごとの会議の段階・会議の枠の材料を作る。

位置の推定: 停車中は駅に固定し、走行中は「前の駅の発車 → 次の駅の到着」を距離で線形に按分する。
時刻表は分単位なので、30 秒ずれると時速 300km で 2.5km ずれる。前後 smooth_km の最悪値をとって補う。
"""
import json, os, statistics

from .common import ActionError, epoch, hhmmss, med, read_tsv

DL_BYTES, UL_BYTES = 1_000_000, 262_144


# ---- 読み込み -------------------------------------------------------------

def _http(r):
    ok = r["exit"] == "0" and r["http"] == "204"
    kind = "ok" if ok else "timeout" if r["exit"] == "28" else f"curl_{r['exit']}" if r["exit"] != "0" else "http_" + r["http"]
    return {"t": float(r["epoch"]), "ok": ok, "total": float(r["total_s"]) if ok else None, "kind": kind}


def _speed(r):
    # サーバーが 200 以外を返した回（429 など）は回線の速さを表さないので、速度の計測として数えない。
    # 応答が来なかった回（000、タイムアウト等）は回線が遅かった観測なので、受け取れた量 ÷ 時間で数える
    if r["http"] not in ("200", "000"):
        return None
    b, tt = float(r["bytes"] or 0), float(r["total_s"] or 0)
    need = DL_BYTES if r["dir"] == "dl" else UL_BYTES
    return {"dir": r["dir"], "t0": float(r["start_epoch"]), "t1": float(r["end_epoch"]),
            "complete": r["exit"] == "0" and r["http"] == "200" and b >= need, "mbps": b * 8 / tt / 1e6 if tt > 0 else 0}


def _llm(r):
    up_s = float(r["up_s"])
    return {"t": float(r["start_epoch"]), "up_ok": r["up_ok"] == "1", "up_s": up_s, "st_ok": r["st_ok"] == "1",
            "gap": float(r["max_gap_s"]), "ok": r["up_ok"] == "1" and r["st_ok"] == "1" and up_s <= 30,
            "err": r.get("st_err") or r.get("up_err") or ""}


PARSE = {
    "probes": ("http.tsv", _http),
    "speeds": ("speed.tsv", _speed),
    "pings": ("ping.tsv", lambda r: {"t": float(r["epoch"]), "rtt": float(r["rtt_ms"]) if r["rtt_ms"] else None}),
    "svcs": ("svc.tsv", lambda r: {"t": float(r["epoch"]), "svc": r["svc"], "ok": r["exit"] == "0", "total": float(r["total_s"] or 0)}),
    "works": ("work.tsv", lambda r: {"t": float(r["epoch"]), "svc": r["svc"], "ok": r["exit"] == "0" and r["http"].startswith("2"),
                                     "total": float(r["total_s"] or 0)}),
    "sims": ("llm.tsv", _llm),
}


def load_logs(dirs):
    """便のフォルダのログを読む。列の数が合わない行は read_tsv が落とし、値の変換に失敗した行は飛ばして skipped に数える"""
    L = {k: [] for k in PARSE}
    L["skipped"] = 0
    for d in dirs:
        for k, (name, fn) in PARSE.items():
            for r in read_tsv(os.path.join(d, name)):
                try:
                    x = fn(r)
                    if x is not None:
                        L[k].append(x)
                except (KeyError, ValueError, TypeError, AttributeError):
                    L["skipped"] += 1
    for k in PARSE:
        L[k].sort(key=lambda x: x.get("t", x.get("t0")))
    return L


def load_trips(dirs, st_km):
    trips, sources, networks = [], [], []
    for d in dirs:
        p = os.path.join(d, "timetable.json")
        if not os.path.exists(p):
            raise ActionError("時刻表から位置を推定する", f"{d} に timetable.json が無い",
                              ["乗った列車の停車駅の着発時刻を公式の時刻表で調べて timetable.json に書く（形式は netmap build --help）",
                               "時刻表がそろうまで会議の枠は出さず、netmap status の数字だけを伝える"])
        tt = json.load(open(p, encoding="utf-8"))
        if not isinstance(tt, dict) or not isinstance(tt.get("trips", []), list):
            raise ActionError("時刻表から位置を推定する", f"{p} の形が違う", ["形式は netmap build --help のとおりにする（最上位はオブジェクトで、trips は配列）"])
        meta_p = os.path.join(d, "meta.json")
        net = json.load(open(meta_p, encoding="utf-8")).get("network") if os.path.exists(meta_p) else None
        for spec in tt.get("trips", []):
            missing = [s["name"] for s in spec.get("stops", []) if s["name"] not in st_km]
            if missing:
                raise ActionError("時刻表から位置を推定する", f"{spec['label']} の駅 {missing} が線路の駅に無い",
                                  ["駅名を線路の駅（netmap prepare の出力）に合わせる"])
            trips.append(Trip(spec, st_km, os.path.basename(d.rstrip("/")), net, d))
        sources.append(tt.get("source", ""))
        networks.append(net)
    if not trips:
        raise ActionError("時刻表から位置を推定する", "timetable.json に列車が 1 本も無い",
                          ["乗った列車を timetable.json の trips に書く（形式は netmap build --help）"])
    return trips, sources, networks


class Trip:
    def __init__(self, spec, st_km, session, network, folder=None):
        self.id = f"{session}:{spec['id']}"
        self.folder = folder
        self.label, self.car, self.date, self.network = spec["label"], spec.get("car", ""), spec["date"], network
        # exclude に理由を書いた便は、地図と表には出すが、会議の段階と所要の比の材料には使わない。回線の条件が違う記録を混ぜないため
        self.exclude = spec.get("exclude")
        self.stops = []
        for s in spec["stops"]:
            arr, dep = s.get("actual_arr") or s.get("arr"), s.get("actual_dep") or s.get("dep")
            ta = epoch(spec["date"], arr) if arr else None
            td = epoch(spec["date"], dep) if dep else None
            self.stops.append({"name": s["name"], "km": st_km[s["name"]], "arr": ta if ta is not None else td,
                               "dep": td if td is not None else ta, "arr_s": arr, "dep_s": dep})
        times = [x for s in self.stops for x in (s["arr"], s["dep"])]
        # 停車中は着と発が同じでもよいが、駅と駅の間の走行時間は正でなければならない
        bad = (len(self.stops) < 2 or None in times or any(b < a for a, b in zip(times, times[1:]))
               or any(b["arr"] <= a["dep"] for a, b in zip(self.stops, self.stops[1:])))
        if bad:
            raise ActionError("時刻表から位置を推定する", f"{self.label} の停車駅が 2 つ未満か、着発の時刻が順に並んでいない",
                              ["停車駅を 2 つ以上、時刻の早い順に書く", "日付をまたぐ便は扱えないので、日付の変わる前の駅で列車を分ける"])
        self.t0, self.t1 = self.stops[0]["dep"], self.stops[-1]["arr"]

    def locate(self, t):
        """(km, 区間の番号, 停車中の駅名 or None)。乗車時間の外は None"""
        if t < self.t0 or t > self.t1:
            return None
        for i, s in enumerate(self.stops):
            if s["arr"] <= t <= s["dep"]:
                return s["km"], (max(i - 1, 0) if i == len(self.stops) - 1 else i), s["name"]
            nxt = self.stops[i + 1] if i + 1 < len(self.stops) else None
            if nxt and s["dep"] < t < nxt["arr"]:
                return s["km"] + (nxt["km"] - s["km"]) * (t - s["dep"]) / (nxt["arr"] - s["dep"]), i, None
        return None


# ---- 判定 -----------------------------------------------------------------

def outage_runs(probes, gap_s):
    """5 秒の疎通の連続した不通。間隔が gap_s を超えたら欠測として切る"""
    runs, cur, prev = [], None, None
    for p in probes:
        if cur and (p["ok"] or (prev is not None and p["t"] - prev > gap_s)):
            runs.append(cur)
            cur = None
        if not p["ok"]:
            cur = cur or {"t0": p["t"], "t1": p["t"], "n": 0}
            cur["t1"], cur["n"] = p["t"], cur["n"] + 1
        prev = p["t"]
    return runs + ([cur] if cur else [])


def ping_runs(pings):
    """1 秒の ping の連続ロス。分に区切る前に全体で数え、分の境目をまたぐ途切れを見落とさない"""
    runs, s0, n, last = [], None, 0, None
    prev = None
    for p in pings:
        # 記録が 2.5 秒以上空いた所では切る。欠測をはさんだ別々のロスを 1 つの途切れにつながないため
        if s0 is not None and prev is not None and p["t"] - prev >= 2.5:
            runs.append((s0, last, n))
            s0, n = None, 0
        prev = p["t"]
        if p["rtt"] is None:
            s0, n, last = (p["t"] if s0 is None else s0), n + 1, p["t"]
        elif s0 is not None:
            runs.append((s0, last, n))
            s0, n = None, 0
    return runs + ([(s0, last, n)] if s0 is not None else [])


def minutes(trip, L, th, oruns, pruns):
    """走行中の 1 分ごとの判定。作業（サービスごと）と会議（段階）を両方決める"""
    rules = {int(k): v for k, v in th["meeting"]["rules"].items()}
    out = []
    t = trip.t0
    while t < trip.t1:
        w0, w1 = t, min(t + 60, trip.t1)
        t = w1
        a, b = trip.locate(w0 + 0.01), trip.locate(w1 - 0.01)
        if not a or not b or (a[2] and b[2]):
            continue   # 停車中の分は数えない
        pr = [p for p in L["probes"] if w0 <= p["t"] < w1]
        ps = [p for p in L["pings"] if w0 <= p["t"] < w1]
        if not pr and len(ps) < 30:
            continue   # 計測していない分（欠測）は判定しない
        outage = max([r["t1"] - r["t0"] + 5 for r in oruns if r["t1"] >= w0 and r["t0"] < w1] or [0])
        # 速度はこの分と重なった計測だけを使う。前後の良い値で悪い分を消さないため（取り切れなかった回も含む）
        near = [s for s in L["speeds"] if s["t1"] >= w0 and s["t0"] < w1]
        dl = med([s["mbps"] for s in near if s["dir"] == "dl"])
        ul = med([s["mbps"] for s in near if s["dir"] == "ul"])

        work = {}
        for k, n in th["work"].items():
            if outage >= n["outage_s"]:
                work[k] = "ng"
            elif (n["ul"] and ul is None) or (n["dl"] and dl is None):
                work[k] = "unknown"
            else:
                work[k] = "ng" if (n["ul"] and ul < n["ul"]) or (n["dl"] and dl < n["dl"]) else "ok"

        if len(ps) >= 30:
            coarse = False
            gap = max([n for r0, r1, n in pruns if r1 >= w0 and r0 < w1] or [0])
            rtts = [p["rtt"] for p in ps if p["rtt"] is not None]
            loss = 1 - len(rtts) / len(ps)
            rtt = med(rtts)
            # 1 分の中で ping の記録が空いた最も長い秒数。記録の無い時間はロスではないが、途切れが無かったとも言えない
            # 分の境目は観測ではないので、先頭は境目からの秒数、間と末尾は記録と記録の間の秒数から 1 を引いた数を欠けとする
            ts = [p["t"] for p in ps]
            hole = max([ts[0] - w0, w1 - ts[-1] - 1] + [b - a - 1 for a, b in zip(ts, ts[1:])])
            # 揺らぎは続けて届いた ping の遅延の差の平均。会議の音声パケットの揺らぎとは別物なので、判定には使わず表示だけにする
            jit = round(statistics.mean(abs(x - y) for x, y in zip(rtts, rtts[1:])), 1) if len(rtts) > 2 else None
        else:
            # 1 秒の ping が無い時間は 5 秒の疎通で代える。1 回の失敗は 3 秒以上の途切れとみなす
            coarse, gap, hole = True, outage, 0
            loss = sum(not p["ok"] for p in pr) / len(pr)
            rtt = jit = None
        vals = {"ul": ul, "dl": dl, "rtt_ms": rtt, "loss": loss}

        def check(c):
            # 段階ごとの途切れの基準で、ロスの連続と記録の欠けの両方を見る。満たせない段階は下の段階へ下げる
            if gap >= c["gap_s"] or hole >= c["gap_s"]:
                return False
            res = True
            for k in ("ul", "dl", "rtt_ms", "loss"):
                if c[k] is None:
                    continue
                v = vals[k]
                if v is None:
                    if k == "rtt_ms" and coarse:
                        continue
                    res = None
                elif (k in ("ul", "dl") and v < c[k]) or (k in ("rtt_ms", "loss") and v >= c[k]):
                    return False
            return res

        # 上から順に確かめ、確かめられた最も高い段階をとる。上の段階が帯域の計測が無くて判定できなくても、下の段階は残す
        lv, unknown = 0, False
        for level in sorted(rules, reverse=True):
            r = check(rules[level])
            if r is True:
                lv = level
                break
            unknown = unknown or r is None
        if lv == 0 and unknown:
            lv = None
        capped = False
        if lv is not None and lv >= 2 and coarse:
            # 5 秒の疎通しか無い分は、「3 秒以上の途切れが無かった」と確かめられない。音声会議以上は未確認として、確かめられた段階まで下げる
            lv, capped = 1, True
        sim = [s for s in L["sims"] if w0 <= s["t"] < w1]
        real = {}
        for k in ("cosense", "slack", "artifact"):
            ws = [w for w in L["works"] if w["svc"] == k and w0 <= w["t"] < w1]
            if ws:
                real[k] = all(w["ok"] and w["total"] <= 30 for w in ws)
        out.append({"t": hhmmss(w0), "k0": round(min(a[0], b[0]), 2), "k1": round(max(a[0], b[0]), 2),
                    "n": len(pr), "fail": sum(not p["ok"] for p in pr), "outage": round(outage),
                    "dl": dl, "ul": ul, "v": work, "sim": None if not sim else all(s["ok"] for s in sim), "real": real,
                    "lv": lv, "coarse": coarse, "capped": capped, "gap": gap, "loss": round(loss, 3), "rtt": rtt, "jit": jit})
    return out


def km_levels(mins, total_km, smooth):
    """1 分の会議の段階を走った km の範囲に割り当て、前後 smooth km の最悪値をとる"""
    raw = {}
    for m in mins:
        if m["lv"] is not None:
            for k in range(int(m["k0"]), int(m["k1"]) + 1):
                raw[k] = min(raw.get(k, 9), m["lv"])
    return {k: min(raw[j] for j in range(k - smooth, k + smooth + 1) if j in raw)
            for k in range(int(total_km) + 1) if k in raw}


def summarize(trip, L, th, mins, oruns):
    P = [dict(p, loc=trip.locate(p["t"])) for p in L["probes"]]
    P = [p for p in P if p["loc"]]
    moving = [p for p in P if not p["loc"][2]]
    S = [dict(s, loc=trip.locate((s["t0"] + s["t1"]) / 2)) for s in L["speeds"]]
    S = [s for s in S if s["loc"]]
    bins = {}
    for p in moving:
        b = bins.setdefault(int(p["loc"][0]), {"k": int(p["loc"][0]), "n": 0, "fail": 0, "slow": 0, "lat": []})
        b["n"] += 1
        b["fail"] += not p["ok"]
        b["slow"] += bool(p["ok"] and p["total"] > th["slow_s"])
        if p["ok"]:
            b["lat"].append(p["total"])
    # 乗車時間の端をまたぐ不通は、端で切って残す。発車前から続く不通を「最長の不通」から落とさないため
    # 不通は最後の失敗から次の計測までの 5 秒を含めた [t0, t1+5) とし、乗車時間との重なりの長さを数える
    clipped = [dict(r, t0=max(r["t0"], trip.t0), t1=min(r["t1"] + 5, trip.t1)) for r in oruns if r["t1"] + 5 > trip.t0 and r["t0"] < trip.t1]
    runs = sorted(({"from": hhmmss(r["t0"]), "to": hhmmss(r["t1"]), "dur_s": round(r["t1"] - r["t0"]),
                    "km0": round(min(trip.locate(r["t0"])[0], trip.locate(r["t1"])[0]), 1),
                    "km1": round(max(trip.locate(r["t0"])[0], trip.locate(r["t1"])[0]), 1), "n": r["n"]}
                   for r in clipped), key=lambda r: -r["dur_s"])
    segs = []
    for i, (a, b) in enumerate(zip(trip.stops, trip.stops[1:])):
        ps = [p for p in moving if p["loc"][1] == i]
        dl = [s["mbps"] for s in S if s["loc"][1] == i and not s["loc"][2] and s["dir"] == "dl"]
        lo, hi = sorted((a["km"], b["km"]))
        segs.append({"from": a["name"], "to": b["name"], "km": round(hi - lo, 1), "n": len(ps), "fail": sum(not p["ok"] for p in ps),
                     "dl_med": med(dl), "dl_n": len(dl), "longest_s": max([r["dur_s"] for r in runs if lo <= r["km0"] <= hi] or [0])})
    n = len(mins)
    share = {k: {s: sum(m["v"][k] == s for m in mins) for s in ("ok", "ng", "unknown")} for k in th["work"]}
    sims = [s for s in L["sims"] if trip.t0 <= s["t"] <= trip.t1]
    both = [m for m in mins if m["sim"] is not None and m["v"]["llm"] != "unknown"]
    real = {}
    for k in ("cosense", "slack", "artifact"):
        pairs = [(m["v"][k] == "ok", m["real"][k]) for m in mins if k in m["real"] and m["v"][k] in ("ok", "ng")]
        real[k] = {"n": len(pairs), "agree": sum(a == b for a, b in pairs), "real_ok": sum(b for _, b in pairs)}
    svc = {}
    for k in sorted({s["svc"] for s in L["svcs"]}):
        xs = [s for s in L["svcs"] if s["svc"] == k and trip.t0 <= s["t"] <= trip.t1]
        if xs:
            svc[k] = {"n": len(xs), "fail": sum(not s["ok"] for s in xs)}
    # 観測できた時間は、記録と記録の間が probe_gap_s 以内の所だけを足す。途中の長い欠測を観測に数えないため
    covered = sum(min(b["t"] - a["t"], th["probe_gap_s"]) for a, b in zip(P, P[1:]) if b["t"] - a["t"] <= th["probe_gap_s"])
    return {
        "id": trip.id, "label": trip.label, "car": trip.car, "date": trip.date, "network": trip.network, "exclude": trip.exclude,
        "stops": [{"name": s["name"], "km": s["km"], "arr": s["arr_s"], "dep": s["dep_s"]} for s in trip.stops],
        "window": [hhmmss(trip.t0), hhmmss(trip.t1)],
        "observed": [hhmmss(P[0]["t"]), hhmmss(P[-1]["t"])] if P else None,
        "coverage": round(min(1.0, covered / (trip.t1 - trip.t0)), 3) if P else 0,
        "probes": {"n": len(moving), "fail": sum(not p["ok"] for p in moving),
                   "slow": sum(bool(p["ok"] and p["total"] > th["slow_s"]) for p in moving),
                   "kinds": {k: sum(p["kind"] == k for p in moving) for k in sorted({p["kind"] for p in moving})},
                   "dwell_n": len(P) - len(moving), "dwell_fail": sum(not p["ok"] for p in P if p["loc"][2])},
        "speed": {"dl_med": med([s["mbps"] for s in S if s["dir"] == "dl"]), "ul_med": med([s["mbps"] for s in S if s["dir"] == "ul"]),
                  "dl_n": sum(s["dir"] == "dl" for s in S), "incomplete": sum(not s["complete"] for s in S)},
        "bins": [{"k": b["k"], "n": b["n"], "fail": b["fail"], "slow": b["slow"], "med": med(b["lat"])} for b in sorted(bins.values(), key=lambda b: b["k"])],
        "speed_pts": [{"d": s["dir"], "km": round(s["loc"][0], 2), "m": round(s["mbps"], 3), "c": s["complete"], "t": hhmmss(s["t0"])} for s in S],
        "runs": runs[:8], "segs": segs, "mins": mins,
        "work": {"minutes": n, "share": share, "real": real, "svc": svc,
                 "steps": [{"s": s, "ok": sum(m["outage"] < s for m in mins)} for s in (10, 30, 60, 120)],
                 "sim": {"n": len(sims), "ok": sum(s["ok"] for s in sims), "up_med": med([s["up_s"] for s in sims if s["up_ok"]]),
                         "from": hhmmss(sims[0]["t"]) if sims else None},
                 "check": {"n": len(both), "agree": sum((m["v"]["llm"] == "ok") == m["sim"] for m in both)}},
        "meet_count": {str(l): sum(m["lv"] == l for m in mins) for l in (None, 0, 1, 2, 3)},
    }


def build_model(dirs, route, th):
    st_km = {s["name"]: s["km"] for s in route["stations"]}
    trips, sources, _ = load_trips(dirs, st_km)
    # 便ごとに、その便のフォルダのログだけで判定する。時刻の重なるフォルダを重ねた時に、別の便（判定から外した便も）のログを混ぜないため
    logs = {d: load_logs([d]) for d in dirs}
    out = []
    for tr in trips:
        L = logs[tr.folder]
        oruns, pruns = outage_runs(L["probes"], th["probe_gap_s"]), ping_runs(L["pings"])
        mins = minutes(tr, L, th, oruns, pruns)
        out.append(summarize(tr, L, th, mins, oruns))
    total = route["km"][-1]
    # 全ての便を外しても、地図と表は作る。会議の段階は根拠の無い「データ無し」になる
    # 根拠に使う便は、計測があり、判定から外していない便だけ。計測していない便を「N 便の観測」に数えないため
    observed = {t["id"] for t in out if t["probes"]["n"] + t["probes"]["dwell_n"] > 0 or t["mins"]}   # ping だけで判定できた便も含める
    used = [tr for tr in trips if not tr.exclude and tr.id in observed]
    per = {t["id"]: km_levels(t["mins"], total, th["smooth_km"]) for t in out if t["id"] in {tr.id for tr in used}}
    # 便ごとの段階を合わせる。観測のある全ての便で満たした段階（最も低い段階）をとり、何便で観測したかを残す
    meet_km = []
    for k in range(int(total) + 1):
        have = {i: per[i][k] for i in per if k in per[i]}
        if have:
            meet_km.append({"k": k, "lv": min(have.values()), "n": len(have), "by": have})
    run, dwell = {}, {}
    for tr in used:
        for a, b in zip(tr.stops, tr.stops[1:]):
            key = "-".join(sorted([a["name"], b["name"]], key=lambda n: st_km[n]))
            run.setdefault(key, []).append((b["arr"] - a["dep"]) / 60)
        for s in tr.stops[1:-1]:
            dwell.setdefault(s["name"], []).append((s["dep"] - s["arr"]) / 60)
    return {
        "trips": out, "meet_km": meet_km, "n_trips": len(used),
        "profile": {"run": {k: round(statistics.mean(v), 2) for k, v in run.items()},
                    "dwell": {k: round(max(1.0, statistics.mean(v)), 2) for k, v in dwell.items()}},
        # networks と dates は会議の判定の根拠（判定に使った便）。all_* はページの見出しに出す全ての便
        "networks": sorted({t.network for t in used if t.network}), "all_networks": sorted({t.network for t in trips if t.network}),
        "dates": sorted({t.date for t in used}), "all_dates": sorted({t.date for t in trips}),
        "timetable_sources": sorted({s for s in sources if s}),
        "ping_from": min((hhmmss(L["pings"][0]["t"]) for L in logs.values() if L["pings"]), default=None),
        "skipped_rows": sum(L["skipped"] for L in logs.values()),
    }
