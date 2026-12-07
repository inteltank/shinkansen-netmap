"""地図のページ（単一の HTML）を組み立てる。Artifact は外部の CSS・画像を読めないので、Leaflet の CSS と陸地をページに埋め込む。
例外は Google Fonts の CSS で、Artifact が読み込みを許しているので外から読む"""
import json, os
from datetime import datetime

from .common import CACHE, JST, SKILL_DIR, ActionError
from .prepare import SOURCES


def build_page(model, th, out_path, title=None):
    route_p, base_p = os.path.join(CACHE, "route.json"), os.path.join(CACHE, "basemap.json")
    css_p = os.path.join(CACHE, os.path.basename(SOURCES["leaflet_css"]["url"]))
    if not (os.path.exists(route_p) and os.path.exists(base_p) and os.path.exists(css_p)):
        raise ActionError("地図のページを組み立てる", "線路・陸地・Leaflet の CSS がそろっていない",
                          ["netmap prepare で取得してから、もう一度 netmap build する"])
    route, base = json.load(open(route_p)), json.load(open(base_p))
    data = {
        "generated": datetime.now(JST).strftime("%Y-%m-%d %H:%M"),
        "title": title,
        "route": {k: route[k] for k in ("coords", "km", "stations", "note")},
        "basemap": base["rings"],
        "credits": [SOURCES[k]["credit"] for k in ("n02", "land", "leaflet_css")] + model["timetable_sources"],
        "th": th,
        **model,
    }
    html = open(os.path.join(SKILL_DIR, "template.html"), encoding="utf-8").read()
    css = open(css_p, encoding="utf-8").read()
    # 埋め込む JSON の中の < を全て、JSON の文字の書き方（バックスラッシュと u003c）に置き換える。データの文字列が script を閉じたり、<!-- で HTML の解釈を変えたりしないため
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = html.replace("/*__LEAFLET_CSS__*/", f"/* {SOURCES['leaflet_css']['credit']} */\n" + css)
    html = html.replace("/*__DATA__*/null", payload)
    open(out_path, "w", encoding="utf-8").write(html)
    return route
