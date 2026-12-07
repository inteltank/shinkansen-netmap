"""列車と時刻に、km ごとの会議の段階を当てはめて会議の枠を出す。
template.html の JS の timeline / windows と同じ計算。片方を変えたらもう片方も変え、tests/test_netmap.py の TestPlan と、
同じ列車をページの会議の段に入れた時の分の内訳で、同じ結果になる事を確かめる"""
import math, re

from .common import ActionError


def to_min(s):
    """HH:MM か HH:MM:SS を、0 時からの分にする"""
    if not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", s or ""):
        raise ActionError("会議の枠を出す", f"時刻「{s}」を読めない", ["時刻は HH:MM か HH:MM:SS で書く（例: 08:30）"])
    p = [int(x) for x in s.split(":")]
    return p[0] * 60 + p[1] + (p[2] / 60 if len(p) > 2 else 0)


def hm(m):
    m = int(math.floor(m + 1e-9))
    return f"{m // 60 % 24:02d}:{m % 60:02d}"


def timeline(model, stations, frm, to, dep, arr):
    names = [s["name"] for s in stations]
    km = {s["name"]: s["km"] for s in stations}
    if frm not in names or to not in names or frm == to:
        raise ActionError("会議の枠を出す", f"乗車駅「{frm}」か降車駅「{to}」が線路の駅に無いか、同じ駅", [f"駅は {', '.join(names)} から選ぶ"])
    if arr <= dep:
        raise ActionError("会議の枠を出す", "到着が発車より前になっている", ["発車と到着の時刻を入れ直す。日付をまたぐ便は扱えない"])
    i, j = names.index(frm), names.index(to)
    step = 1 if j > i else -1
    # 切り出しの names[i:j-1:-1] は j が先頭（東京）の時に空になるので、range で終点を含めて取り出す
    path = [names[k] for k in range(i, j + step, step)]
    # 途中の駅は、観測した便が止まった駅だけを停車駅として扱う。止まらない駅（例: のぞみの多くが通過する新山口）で時間を配らないため
    path = [path[0]] + [s for s in path[1:-1] if s in model["profile"]["dwell"]] + [path[-1]]
    legs = []
    for n, (a, b) in enumerate(zip(path, path[1:])):
        key = "-".join(sorted([a, b], key=lambda x: km[x]))
        legs.append({"a": a, "b": b, "run": model["profile"]["run"].get(key, abs(km[b] - km[a]) / 3.8),
                     "dwell": model["profile"]["dwell"].get(b, 1) if n < len(path) - 2 else 0})
    # 足す順序と丸めを JS とそろえる。浮動小数の誤差で、停車の境目の分が Python と JS で 1 分ずれないため
    total = 0
    for l in legs:
        total = total + l["run"] + l["dwell"]
    scale = (arr - dep) / total
    q = lambda x: math.floor(x * 1e6 + 0.5) / 1e6   # JS の Math.round と同じく、中間の値を大きい側へ丸める
    # 走る区間と停車の区間を、時刻で並べる
    runs, dwells, t = [], [], dep
    for l in legs:
        r, w = l["run"] * scale, l["dwell"] * scale
        runs.append((q(t), q(t + r), km[l["a"]], km[l["b"]], f"{l['a']}〜{l['b']}"))
        t += r
        if w > 0:
            dwells.append((q(t), q(t + w), l["b"]))
            t += w

    def at(x):
        for a0, a1, k0, k1, sec in runs:
            if a0 <= x <= a1:
                return k0 + (k1 - k0) * (x - a0) / (a1 - a0), sec
        return (runs[-1][3], runs[-1][4]) if x > runs[-1][1] else (runs[0][2], runs[0][4])

    mk = {m["k"]: m for m in model["meet_km"]}
    mins = []
    for m in range(math.ceil(dep), math.ceil(arr)):
        lo, hi = m, min(m + 1, arr)   # 最後の分は到着で終わる。乗車時間より長い枠を出さないため
        stop = next((s for s0, s1, s in dwells if s0 < hi and s1 > lo), None)
        if stop:
            # 停車と少しでも重なる分は、判定していない（minutes が停車中の分を除く）のでデータ無し。停車の不通をはさんで枠をつなげないため
            mins.append({"m": m, "end": hi, "km": km[stop], "sec": f"{stop} 停車中", "stop": stop, "lv": None, "n": 0})
            continue
        (k_lo, sec), (k_hi, _) = at(lo), at(hi)
        # その 1 分に走る範囲の km（[k, k+1) の区間）の最も悪い段階をとる。1 つでも観測の無い km があればデータ無し
        es = [mk.get(k) for k in range(int(math.floor(min(k_lo, k_hi))), int(math.floor(max(k_lo, k_hi))) + 1)]
        ok = all(es)
        mins.append({"m": m, "end": hi, "km": at((lo + hi) / 2)[0], "sec": sec, "stop": None,
                     "lv": min(e["lv"] for e in es) if ok else None, "n": min(e["n"] for e in es) if ok else 0})
    return mins, scale


def windows(mins, level, length):
    head = lambda x: x["stop"] or x["sec"].split("〜")[0]
    tail = lambda x: x["stop"] or x["sec"].split("〜")[1]
    out, run = [], []

    def flush():
        if run and run[-1]["end"] - run[0]["m"] >= length:
            out.append({"s": run[0]["m"], "e": run[-1]["end"], "from": head(run[0]), "to": tail(run[-1]),
                        "min_n": min(x["n"] for x in run), "L": level})
        run.clear()

    for x in mins:
        if x["lv"] is not None and x["lv"] >= level:
            run.append(x)
        else:
            flush()
    flush()
    return out


def plan(model, stations, levels, frm, dep_s, to, arr_s, length):
    mins, scale = timeline(model, stations, frm, to, to_min(dep_s), to_min(arr_s))
    video = windows(mins, 3, length)
    audio = [w for w in windows(mins, 2, length) if not any(v["s"] <= w["s"] and v["e"] >= w["e"] for v in video)]
    ws = sorted(video + audio, key=lambda w: w["s"])
    count = {lv: sum(x["lv"] == lv for x in mins) for lv in (3, 2, 1, 0, None)}
    return {"mins": mins, "windows": ws, "scale": scale, "count": count, "levels": levels}
