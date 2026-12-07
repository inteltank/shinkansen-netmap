"""地図の材料をそろえる: 線路（国土数値情報 N02）、陸地（Natural Earth）、Leaflet の CSS。
取得したファイルと、そこから作った route.json・basemap.json は CACHE に置く。出典は SOURCES だけが正本"""
import heapq, json, os, subprocess, zipfile

from .common import CACHE, CURL, ActionError, hav_km, out

SOURCES = {
    "n02": {"url": "https://nlftp.mlit.go.jp/ksj/gml/data/N02/N02-25/N02-25_GML.zip",
            "credit": "国土数値情報（鉄道データ）N02-25 国土交通省 CC BY 4.0 を加工"},
    "land": {"url": "https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/land-10m.json",
             "credit": "Natural Earth 1:10m land（world-atlas 2.0.2）public domain"},
    "leaflet_css": {"url": "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.css",
                    "credit": "Leaflet 1.9.4 © Volodymyr Agafonkin, CloudMade, Leaflet contributors（BSD 2-Clause）"},
}
LINES = ("東海道新幹線", "山陽新幹線")
# 線路を東京から順にたどる時の経由駅。のぞみの停車駅を東京から西へ並べる
STOPS = ["東京", "品川", "新横浜", "名古屋", "京都", "新大阪", "新神戸", "岡山", "福山", "広島", "新山口", "小倉", "博多"]
BBOX = (128.5, 31.5, 142.5, 38.0)   # 西, 南, 東, 北
TOL = 0.004                          # 陸地の輪郭の間引きの許容誤差（度）。約 400m


def fetch(key, check):
    """続きから取り、check を通らなければ丸ごと取り直す。jsDelivr は途中からの再開に応じない事がある"""
    os.makedirs(CACHE, exist_ok=True)
    src = SOURCES[key]
    dst = os.path.join(CACHE, os.path.basename(src["url"]))
    if os.path.exists(dst) and check(dst):
        return dst
    for attempt in range(6):
        # -f で HTTP のエラーを失敗として扱う。CDN のエラーページを材料として取り込まないため
        args = CURL + ["-f", "-L", "-m", "300", "-o", dst, src["url"]]
        if attempt % 2 == 0 and os.path.exists(dst):
            args[len(CURL):len(CURL)] = ["-C", "-"]
        ok = subprocess.run(args).returncode == 0
        if ok and os.path.exists(dst) and check(dst):
            return dst
        if os.path.exists(dst) and attempt % 2 == 1:
            os.remove(dst)
    raise ActionError(f"{key} を取得する", f"{src['url']} を取り切れなかった（回線が途切れている事が多い）",
                      ["回線の安定した所で netmap prepare をやり直す。途中まで取れた分は続きから使う",
                       "地図がそろうまでは、netmap status の数字（ping のロス・最後の記録）だけを伝える"])


def _zip_ok(p):
    try:
        return zipfile.ZipFile(p).testzip() is None
    except Exception:
        return False


def _json_ok(p):
    try:
        json.load(open(p))
        return True
    except Exception:
        return False


def _key(c):
    # N02 の線分の端点は隣と同じ座標を持つ。浮動小数の誤差を丸めて同じ点とみなす
    return (round(c[0], 6), round(c[1], 6))


def build_route(zip_path):
    z = zipfile.ZipFile(zip_path)
    name = lambda s: next(n for n in z.namelist() if "UTF-8" in n and n.endswith(s))
    sec = json.loads(z.read(name("RailroadSection.geojson")))
    sta = json.loads(z.read(name("Station.geojson")))
    adj = {}
    for f in sec["features"]:
        if f["properties"].get("N02_003") not in LINES:
            continue
        g = f["geometry"]
        for cs in (g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]):
            for a, b in zip(cs, cs[1:]):
                ka, kb = _key(a), _key(b)
                if ka != kb:
                    d = hav_km(ka, kb)
                    adj.setdefault(ka, {})[kb] = d
                    adj.setdefault(kb, {})[ka] = d
    nodes = list(adj)
    pts = {}
    for f in sta["features"]:
        p = f["properties"]
        if p.get("N02_003") in LINES and p.get("N02_005") in STOPS:
            cs = f["geometry"]["coordinates"]
            pts.setdefault(p["N02_005"], cs[len(cs) // 2])
    stops = [s for s in STOPS if s in pts]
    node = {s: min(nodes, key=lambda n: hav_km(n, pts[s])) for s in stops}

    def shortest(src, dst):
        dist, prev, pq = {src: 0.0}, {}, [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if u == dst:
                break
            if d > dist[u]:
                continue
            for v, w in adj[u].items():
                if d + w < dist.get(v, 1e18):
                    dist[v], prev[v] = d + w, u
                    heapq.heappush(pq, (d + w, v))
        if dst not in dist:
            raise ActionError("線路を 1 本につなぐ", "N02 の線分が途中で途切れている", ["N02 の別の年度版で試す"])
        path = [dst]
        while path[-1] != src:
            path.append(prev[path[-1]])
        return path[::-1]

    # 線分を座標で繋いだグラフにして停車駅の順に最短経路をたどる。座標を並べるだけでは向きの不揃いや分岐を扱えない
    line = [node[stops[0]]]
    for a, b in zip(stops, stops[1:]):
        line += shortest(node[a], node[b])[1:]
    km = [0.0]
    for a, b in zip(line, line[1:]):
        km.append(km[-1] + hav_km(a, b))
    idx = {n: i for i, n in enumerate(line)}
    return {"credit": SOURCES["n02"]["credit"], "note": "km は線路の形に沿った推定距離で、営業キロではない",
            "coords": [[round(n[1], 6), round(n[0], 6)] for n in line], "km": [round(k, 4) for k in km],
            "stations": [{"name": s, "km": round(km[idx[node[s]]], 3), "lat": node[s][1], "lon": node[s][0]} for s in stops]}


def dp(pts, tol):
    """Douglas-Peucker。閉じた輪郭は始点と終点が同じなので、呼ぶ側で半分に割ってから渡す"""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        s, e = stack.pop()
        (x1, y1), (x2, y2) = pts[s], pts[e]
        dx, dy = x2 - x1, y2 - y1
        L = (dx * dx + dy * dy) ** 0.5 or 1e-12
        best, bi = 0, None
        for i in range(s + 1, e):
            x, y = pts[i]
            d = abs(dy * x - dx * y + x2 * y1 - y2 * x1) / L
            if d > best:
                best, bi = d, i
        if bi is not None and best > tol:
            keep[bi] = True
            stack += [(s, bi), (bi, e)]
    return [p for p, k in zip(pts, keep) if k]


def simplify_ring(r, tol=TOL):
    h = len(r) // 2
    return dp(r[:h + 1], tol)[:-1] + dp(r[h:], tol)


def build_basemap(path):
    topo = json.load(open(path))
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            pts.append((x * sx + tx, y * sy + ty))
        arcs.append(pts)
    rings = []
    for g in topo["objects"]["land"]["geometries"]:
        for poly in (g["arcs"] if g["type"] == "MultiPolygon" else [g["arcs"]]):
            r = []
            for i in poly[0]:
                a = arcs[i] if i >= 0 else arcs[~i][::-1]
                r += a if not r else a[1:]
            xs, ys = [p[0] for p in r], [p[1] for p in r]
            if max(xs) < BBOX[0] or min(xs) > BBOX[2] or max(ys) < BBOX[1] or min(ys) > BBOX[3]:
                continue
            if max(xs) - min(xs) > 25:   # ユーラシア大陸の輪郭が朝鮮半島の端で範囲にかかるので除く
                continue
            s = simplify_ring(r)
            if len(s) >= 4:
                rings.append([[round(y, 4), round(x, 4)] for x, y in s])
    return {"credit": SOURCES["land"]["credit"], "rings": rings}


def _css_ok(p):
    try:
        return ".leaflet-pane" in open(p, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return False


def _write(path, obj):
    """一時ファイルに書いてから置き換える。書く途中で止まった壊れた JSON をキャッシュに残さないため"""
    tmp = path + ".tmp"
    json.dump(obj, open(tmp, "w"), ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def prepare():
    route_p, base_p = os.path.join(CACHE, "route.json"), os.path.join(CACHE, "basemap.json")
    if not _json_ok(route_p):
        _write(route_p, build_route(fetch("n02", _zip_ok)))
    route = json.load(open(route_p))
    if not _json_ok(base_p):
        _write(base_p, build_basemap(fetch("land", _json_ok)))
    fetch("leaflet_css", _css_ok)
    out(f"地図の材料をそろえた: {CACHE}")
    out(f"  線路 {len(route['coords'])} 点・全長 {route['km'][-1]:.1f} km・駅 {', '.join(s['name'] for s in route['stations'])}")
