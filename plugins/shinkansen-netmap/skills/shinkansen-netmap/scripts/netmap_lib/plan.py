"""列車と時刻に、km ごとの会議の段階を当てはめて会議の枠を出す。
template.html の JS の timeline / windows と同じ計算。片方を変えたらもう片方も変え、tests/test_plan.py で同じ結果になる事を確かめる"""
import math

from .common import ActionError


def to_min(s):
    h, m = map(int, s.split(":"))
    return h * 60 + m


def hm(m):
    return f"{int(m // 60) % 24:02d}:{int(round(m % 60)):02d}"


def timeline(model, stations, frm, to, dep, arr):
    names = [s["name"] for s in stations]
    km = {s["name"]: s["km"] for s in stations}
    if frm not in names or to not in names or frm == to:
        raise ActionError("会議の枠を出す", f"乗車駅「{frm}」か降車駅「{to}」が線路の駅に無いか、同じ駅", [f"駅は {', '.join(names)} から選ぶ"])
    if arr <= dep:
        raise ActionError("会議の枠を出す", "到着が発車より前になっている", ["発車と到着の時刻を入れ直す。日付をまたぐ便は扱えない"])
    i, j = names.index(frm), names.index(to)
    step = 1 if j > i else -1
    # 途中の駅は、観測した便が止まった駅だけを停車駅として扱う。止まらない駅（例: のぞみの多くが通過する新山口）で時間を配らないため
    # 切り出しの names[i:j-1:-1] は j が先頭（東京）の時に空になるので、range で終点を含めて取り出す
    path = [names[k] for k in range(i, j + step, step)]
    path = [path[0]] + [s for s in path[1:-1] if s in model["profile"]["dwell"]] + [path[-1]]
    legs = []
    for n, (a, b) in enumerate(zip(path, path[1:])):
        key = "-".join(sorted([a, b], key=lambda x: km[x]))
        legs.append({"a": a, "b": b, "run": model["profile"]["run"].get(key, abs(km[b] - km[a]) / 3.8),
                     "dwell": model["profile"]["dwell"].get(b, 1) if n < len(path) - 2 else 0})
    plan = sum(l["run"] + l["dwell"] for l in legs)
    scale = (arr - dep) / plan
    mk = {m["k"]: m for m in model["meet_km"]}
    mins, t = [], dep
    for l in legs:
        r, w, t0 = l["run"] * scale, l["dwell"] * scale, t
        m = math.ceil(t0)
        while m < t0 + r:
            mins.append({"m": m, "km": km[l["a"]] + (km[l["b"]] - km[l["a"]]) * (m + .5 - t0) / r, "sec": f"{l['a']}〜{l['b']}", "stop": None})
            m += 1
        t += r
        m = math.ceil(t)
        while m < t + w:
            mins.append({"m": m, "km": km[l["b"]], "sec": f"{l['b']} 停車中", "stop": l["b"]})
            m += 1
        t += w
    for x in mins:
        e = mk.get(int(math.floor(x["km"])))   # meet_km の k は [k, k+1) の区間なので切り捨てで引く
        x["lv"], x["n"] = (e["lv"], e["n"]) if e else (None, 0)
    return mins, scale


def windows(mins, level, length):
    head = lambda x: x["stop"] or x["sec"].split("〜")[0]
    tail = lambda x: x["stop"] or x["sec"].split("〜")[1]
    out, s = [], None

    def flush(end):
        nonlocal s
        if s is not None and end - s >= length:
            ms = [x for x in mins if s <= x["m"] < end]
            out.append({"s": s, "e": end, "from": head(ms[0]), "to": tail(ms[-1]), "min_n": min(x["n"] for x in ms), "L": level})
        s = None

    for x in mins:
        if x["lv"] is not None and x["lv"] >= level:
            s = x["m"] if s is None else s
        else:
            flush(x["m"])
    if mins:
        flush(mins[-1]["m"] + 1)
    return out


def plan(model, stations, levels, frm, dep_s, to, arr_s, length):
    mins, scale = timeline(model, stations, frm, to, to_min(dep_s), to_min(arr_s))
    video = windows(mins, 3, length)
    audio = [w for w in windows(mins, 2, length) if not any(v["s"] <= w["s"] and v["e"] >= w["e"] for v in video)]
    ws = sorted(video + audio, key=lambda w: w["s"])
    count = {lv: sum(x["lv"] == lv for x in mins) for lv in (3, 2, 1, 0, None)}
    return {"mins": mins, "windows": ws, "scale": scale, "count": count, "levels": levels}
