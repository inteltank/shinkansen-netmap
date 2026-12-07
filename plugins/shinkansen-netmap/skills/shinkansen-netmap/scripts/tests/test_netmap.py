"""合成データだけで通るテスト。実行: python3 -m unittest discover -s scripts/tests（この skill のディレクトリで）"""
import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from netmap_lib.common import ActionError, epoch, load_thresholds, read_tsv  # noqa: E402
from netmap_lib.model import Trip, build_model, km_levels, load_logs, minutes, outage_runs, ping_runs  # noqa: E402
from netmap_lib.plan import timeline, windows  # noqa: E402
from netmap_lib.prepare import simplify_ring  # noqa: E402

DATE = "2026-01-05"
ST_KM = {"東京": 0.0, "名古屋": 300.0, "京都": 400.0}


def write(d, name, head, rows):
    with open(os.path.join(d, name), "w") as f:
        f.write(head + "\n" + "".join("\t".join(map(str, r)) + "\n" for r in rows))


class TestReading(unittest.TestCase):
    def test_tab_written_as_text(self):
        # zsh の print -r が区切りの \t を文字のまま書いた行も、本物のタブとして読む
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.tsv")
            open(p, "w").write("a\\tb\tc\n1\\t2\t3\n")
            self.assertEqual(read_tsv(p), [{"a": "1", "b": "2", "c": "3"}])


    def test_drop_half_written_last_row(self):
        # 計測中に読むと末尾の行が書きかけの事がある。その行だけ落とし、前の行は読む
        with tempfile.TemporaryDirectory() as d:
            write(d, "http.tsv", "epoch\texit\thttp\tdns_s\tconnect_s\ttls_s\tttfb_s\ttotal_s\tspeedtest", [(1, 0, 204, 0, 0, 0, 0, 0.3, 0)])
            open(os.path.join(d, "http.tsv"), "a").write("2\t0\t204\n")
            self.assertEqual(len(load_logs([d])["probes"]), 1)

    def test_reject_html_in_thresholds(self):
        # 段階名にも数値の欄にも、ページで HTML として働く値を入れられない
        for edit in (lambda th: th["meeting"]["levels"].__setitem__(0, "<img src=x>"),
                     lambda th: th.__setitem__("window_min", "<img src=x>")):
            th = load_thresholds()
            edit(th)
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "th.json")
                with open(p, "w") as f:
                    json.dump(th, f)
                with self.assertRaises(ActionError):
                    load_thresholds(p)


class TestBasemap(unittest.TestCase):
    def test_closed_ring_keeps_shape(self):
        # 閉じた輪郭をそのまま Douglas-Peucker にかけると、始点と終点が同じ点なので全点が消える
        ring = [(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)]
        self.assertGreaterEqual(len(simplify_ring(ring, 0.01)), 4)


class TestModel(unittest.TestCase):
    def setUp(self):
        self.th = load_thresholds()
        self.trip = Trip({"id": "a", "label": "テスト号", "date": DATE,
                          "stops": [{"name": "東京", "dep": "10:00"}, {"name": "名古屋", "arr": "11:00"}]}, ST_KM, "s", None)

    def test_reject_times_out_of_order(self):
        # 到着が発車より前に読める時刻表（日付をまたぐ便など）は、黙って扱わずに断る
        with self.assertRaises(ActionError):
            Trip({"id": "b", "label": "逆転号", "date": DATE,
                  "stops": [{"name": "東京", "dep": "23:50"}, {"name": "名古屋", "arr": "00:30"}]}, ST_KM, "s", None)

    def test_reject_zero_running_time(self):
        with self.assertRaises(ActionError):
            Trip({"id": "z", "label": "零号", "date": DATE,
                  "stops": [{"name": "東京", "arr": "09:59", "dep": "10:00"}, {"name": "名古屋", "arr": "10:00", "dep": "10:01"}]}, ST_KM, "s", None)

    def test_excluded_trip_logs_stay_out(self):
        # 判定から外した便のフォルダのログは、時刻が重なっても他の便の判定に混ざらない。全便を外しても組み立てられる
        route = {"km": [0.0, 300.0], "stations": [{"name": n, "km": k} for n, k in ST_KM.items() if k <= 300]}
        with tempfile.TemporaryDirectory() as root:
            dirs = []
            for name, rtt, exclude in (("a", 80, None), ("b", "", "制限の疑い")):
                d = os.path.join(root, name)
                os.makedirs(d)
                start = epoch(DATE, "10:00")
                write(d, "ping.tsv", "epoch\trtt_ms", [(start + i, rtt) for i in range(3600)])
                write(d, "http.tsv", "epoch\texit\thttp\tdns_s\tconnect_s\ttls_s\tttfb_s\ttotal_s\tspeedtest",
                      [(start + i, 0, 204, 0, 0, 0, 0, 0.3, 0) for i in range(0, 3600, 5)])
                tt = {"trips": [{"id": "t", "label": name, "date": DATE, "exclude": exclude,
                                 "stops": [{"name": "東京", "dep": "10:00"}, {"name": "名古屋", "arr": "11:00"}]}]}
                json.dump(tt, open(os.path.join(d, "timetable.json"), "w"), ensure_ascii=False)
                dirs.append(d)
            m = build_model(dirs, route, self.th)
            self.assertEqual(m["n_trips"], 1)
            self.assertNotIn(0, {x["lv"] for x in m["meet_km"]})   # 全部ロスの便 b は、a の判定に入らない
            for d in dirs:
                tt = json.load(open(os.path.join(d, "timetable.json")))
                tt["trips"][0]["exclude"] = "外す"
                json.dump(tt, open(os.path.join(d, "timetable.json"), "w"), ensure_ascii=False)
            m = build_model(dirs, route, self.th)
            self.assertEqual((m["n_trips"], m["meet_km"], len(m["trips"])), (0, [], 2))
            # 計測の無い便は、外していなくても根拠の便に数えない
            os.makedirs(os.path.join(root, "c"))
            json.dump({"trips": [{"id": "t", "label": "c", "date": DATE,
                                  "stops": [{"name": "東京", "dep": "12:00"}, {"name": "名古屋", "arr": "13:00"}]}]},
                      open(os.path.join(root, "c", "timetable.json"), "w"), ensure_ascii=False)
            self.assertEqual(build_model(dirs + [os.path.join(root, "c")], route, self.th)["n_trips"], 0)

    def test_ping_loss_across_minute_boundary(self):
        t0 = epoch(DATE, "10:00:58")
        pings = [{"t": t0 + i, "rtt": None if 0 < i < 4 else 50.0} for i in range(6)]
        self.assertEqual([r[2] for r in ping_runs(pings)], [3])

    def test_levels(self):
        with tempfile.TemporaryDirectory() as d:
            start = epoch(DATE, "10:00")
            # 10:00〜10:30 は良好、10:30〜11:00 は 5 秒ごとに 1 回ずつ途切れる
            write(d, "ping.tsv", "epoch\trtt_ms", [(start + i, "" if i >= 1800 and i % 5 == 0 else 80) for i in range(3600)])
            write(d, "http.tsv", "epoch\texit\thttp\tdns_s\tconnect_s\ttls_s\tttfb_s\ttotal_s\tspeedtest",
                  [(start + i, 0, 204, 0, 0, 0, 0, 0.3, 0) for i in range(0, 3600, 5)])
            write(d, "speed.tsv", "dir\tstart_epoch\tend_epoch\texit\thttp\tbytes\ttotal_s\tBps",
                  [r for i in range(0, 3600, 60) for r in (("dl", start + i, start + i + 5, 0, 200, 1000000, 4, 0),
                                                           ("ul", start + i + 5, start + i + 9, 0, 200, 262144, 4.2, 0))])
            L = load_logs([d])
            mins = minutes(self.trip, L, self.th, outage_runs(L["probes"], 15), ping_runs(L["pings"]))
            first, last = [m["lv"] for m in mins[:25]], [m["lv"] for m in mins[35:]]
            self.assertEqual(set(first), {2})        # 下り 2Mbps・上り 0.5Mbps は音声会議まで。ビデオの上り 1.0Mbps に届かない
            self.assertEqual(set(last), {1})         # ロス 20% で音声会議の条件を割る
            km = km_levels(mins, 300, self.th["smooth_km"])
            self.assertEqual(km[100], 2)
            self.assertEqual(km[150], 1)              # 前後 2km の最悪値で、境目は低い方に寄る


    def test_hole_in_ping_record_is_not_confirmed(self):
        # 1 分の中で ping の記録が 20 秒空いた分は、途切れが無かったと言えないので音声会議以上にしない
        with tempfile.TemporaryDirectory() as d:
            start = epoch(DATE, "10:00")
            write(d, "ping.tsv", "epoch\trtt_ms", [(start + i, 80) for i in range(3600) if not 600 <= i < 620])
            write(d, "http.tsv", "epoch\texit\thttp\tdns_s\tconnect_s\ttls_s\tttfb_s\ttotal_s\tspeedtest",
                  [(start + i, 0, 204, 0, 0, 0, 0, 0.3, 0) for i in range(0, 3600, 5)])
            write(d, "speed.tsv", "dir\tstart_epoch\tend_epoch\texit\thttp\tbytes\ttotal_s\tBps",
                  [r for i in range(0, 3600, 60) for r in (("dl", start + i, start + i + 5, 0, 200, 1000000, 4, 0),
                                                           ("ul", start + i + 5, start + i + 9, 0, 200, 262144, 4.2, 0),
                                                           ("dl", start + i + 9, start + i + 10, 0, 429, 50, 1, 0),
                                                           ("dl", start + i + 10, start + i + 25, 28, "000", 100000, 15, 0))])
            L = load_logs([d])
            self.assertEqual({s_["dir"] for s_ in L["speeds"]}, {"dl", "ul"})
            self.assertEqual(len(L["speeds"]), 180)            # 429 の回は数えず、タイムアウト（000）の回は遅い観測として数える
            mins = minutes(self.trip, L, self.th, outage_runs(L["probes"], 15), ping_runs(L["pings"]))
            self.assertEqual(mins[10]["lv"], 1)
            self.assertEqual(mins[9]["lv"], 2)

    def test_leading_hole_in_minute(self):
        # 分の先頭で ping が 3 秒欠けた分は、途切れが無かったと言えないので音声会議以上にしない
        start = epoch(DATE, "10:00")
        pings = [{"t": start + i, "rtt": 80.0} for i in range(3600) if not (60 <= i < 63)]
        L = {"probes": [], "pings": pings, "speeds": [{"dir": d, "t0": start + i, "t1": start + i + 5, "complete": True, "mbps": 5.0}
                                                       for i in range(0, 3600, 30) for d in ("dl", "ul")], "sims": [], "works": []}
        mins = minutes(self.trip, L, self.th, [], ping_runs(pings))
        self.assertEqual((mins[0]["lv"], mins[1]["lv"]), (3, 1))   # 上り下り 5Mbps でもビデオ会議にしない

    def test_trip_name_must_be_one_folder(self):
        from netmap_lib.common import trip_dir
        for bad in ("../x", "./trip", "/abs", ""):
            with self.assertRaises(ActionError):
                trip_dir(bad)


class TestPlan(unittest.TestCase):
    def model(self):
        meet_km = [{"k": k, "lv": 2 if k < 200 else 1, "n": 2} for k in range(401)]
        return {"meet_km": meet_km, "profile": {"run": {"東京-名古屋": 100.0, "名古屋-京都": 30.0}, "dwell": {"名古屋": 2.0}}}

    def stations(self, with_passing=False):
        names = ["東京", "名古屋", "京都"] if not with_passing else ["東京", "静岡", "名古屋", "京都"]
        km = {"静岡": 180.0, **ST_KM}
        return [{"name": n, "km": km[n]} for n in names]

    def test_windows_cut_and_level(self):
        mins, scale = timeline(self.model(), self.stations(), "東京", "京都", 600, 732)
        self.assertAlmostEqual(scale, 1.0)
        w = windows(mins, 2, 15)
        self.assertEqual(len(w), 1)
        self.assertEqual((w[0]["from"], w[0]["s"]), ("東京", 600))
        self.assertLess(w[0]["e"], 600 + 70)    # 200km より先は軽い Web・チャットまでなので枠が切れる

    def test_bound_for_tokyo(self):
        # 降車駅が駅の並びの先頭（東京）でも経路を作れる
        mins, scale = timeline(self.model(), self.stations(), "京都", "東京", 600, 732)
        self.assertAlmostEqual(scale, 1.0)
        self.assertEqual((mins[0]["sec"], mins[-1]["sec"]), ("京都〜名古屋", "名古屋〜東京"))

    def test_dwell_minutes_have_no_level(self):
        # 停車中は判定していないのでデータ無しになり、枠は停車をまたいでつながらない
        mins, _ = timeline(self.model(), self.stations(), "東京", "京都", 600, 732)
        self.assertTrue(all(x["lv"] is None for x in mins if x["stop"]))

    def test_window_ends_at_arrival(self):
        # 10:00 発・10:14:30 着の 14 分半の乗車に、15 分の枠を出さない
        model = {"meet_km": [{"k": k, "lv": 3, "n": 2} for k in range(401)], "profile": {"run": {"東京-名古屋": 14.5}, "dwell": {}}}
        mins, _ = timeline(model, self.stations(), "東京", "名古屋", 600, 614.5)
        self.assertEqual(mins[-1]["end"], 614.5)
        self.assertEqual(windows(mins, 3, 15), [])

    def test_short_dwell_cuts_window(self):
        # 1 分に満たない停車でも、停車と重なる分はデータ無しになり、枠は停車をまたいでつながらない
        model = {"meet_km": [{"k": k, "lv": 3, "n": 2} for k in range(401)],
                 "profile": {"run": {"東京-名古屋": 10.25, "名古屋-京都": 10.25}, "dwell": {"名古屋": 0.5}}}
        mins, _ = timeline(model, self.stations(), "東京", "京都", 600, 621)
        self.assertTrue(any(x["stop"] == "名古屋" and x["lv"] is None for x in mins))
        self.assertEqual(windows(mins, 3, 15), [])

    def test_passing_station_gets_no_dwell(self):
        # 観測した便が止まっていない駅（静岡）では時間を配らない
        a, _ = timeline(self.model(), self.stations(), "東京", "京都", 600, 732)
        b, _ = timeline(self.model(), self.stations(True), "東京", "京都", 600, 732)
        self.assertEqual([x["lv"] for x in a], [x["lv"] for x in b])


if __name__ == "__main__":
    unittest.main()
